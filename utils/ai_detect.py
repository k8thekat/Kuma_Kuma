"""Copyright (C) 2021-2026 Katelynn Cadwallader.

This file is part of Kuma Kuma.

Kuma Kuma is free software; you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation; either version 3, or (at your option)
any later version.

Kuma Kuma is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY
or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU General Public
License for more details.

You should have received a copy of the GNU General Public License
along with Kuma Kuma; see the file COPYING.  If not, write to the Free
Software Foundation, 51 Franklin Street - Fifth Floor, Boston, MA
02110-1301, USA.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
from time import monotonic, perf_counter
from typing import TYPE_CHECKING, ClassVar, Optional

import aiohttp
from PIL import Image

# The Claude detector needs the `anthropic` package.
# Without it we still have Hive and Sightengine.
try:
    import anthropic as _anthropic
except ImportError:
    _anthropic = None

if TYPE_CHECKING:
    from configparser import ConfigParser

    from anthropic import AsyncAnthropic
    from anthropic.types import Message
    from anthropic.types.beta import BetaMessage

    from ._types import DetectorVerdict, HiveErrorResponse, HiveResponse, SightengineResponse

__all__ = (
    "AI_SCORE",
    "CLAUDE_MODELS",
    "ClaudeDetector",
    "Detector",
    "DetectorChain",
    "HiveDetector",
    "MetadataDetector",
    "SightengineDetector",
    "load_chain",
    "load_detectors",
    "second_opinion",
)

LOGGER: logging.Logger = logging.getLogger(__name__)

# A score over this is an AI image.
AI_SCORE: float = 0.5
HIVE_URL = "https://api.thehive.ai/api/v3/hive/ai-generated-and-deepfake-content-detection"
SIGHTENGINE_URL = "https://api.sightengine.com/1.0/check.json"

# The model level names we take in `.local.ini`, and the model each one is today.
CLAUDE_MODELS: dict[str, str] = {
    "haiku": "claude-haiku-5-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
    "fable": "claude-fable-5-2",
}
# USD per million tokens as (input, output), read 2026-12-03. Only used for the estimate on a verdict.
CLAUDE_PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-fable-5-2": (8.00, 40.00),
}
CLAUDE_SYSTEM = (
    "You judge whether an image was made with an AI image generator or by a person. "
    "Most of the images are anime style illustrations posted to Reddit. "
    "Judge from the picture alone, and look closely at hands, hair ends, text, jewellery, patterns and backgrounds. "
    "A photograph, a game screenshot or a 3D render counts as made by a person unless it shows generator artefacts."
)
CLAUDE_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["ai", "human"]},
        "p_ai": {"type": "integer", "description": "Your probability from 0 to 100 that the image is AI generated."},
        "reason": {"type": "string", "description": "What you saw, in under 15 words."},
    },
    "required": ["verdict", "p_ai", "reason"],
    "additionalProperties": False,
}


class Detector:
    """A service that scores how likely an image is AI generated.

    - :meth:`check` is the one call a cog makes. It never raises for a failed request.
    - A subclass overrides :meth:`score` with the request to its service.
    - A subclass calls :meth:`pause` when its service says the account is out of quota.

    Attributes
    ----------
    name : :class:`str`
        The service name, used in `.local.ini` and on a :class:`DetectorVerdict`.
    session : :class:`aiohttp.ClientSession`
        The session our requests go through.
    paused_until : :class:`float`
        A :func:`time.monotonic` time, :meth:`check` gives no answer before it.

    """

    name: ClassVar[str] = "detector"
    session: aiohttp.ClientSession
    paused_until: float

    def __init__(self, *, session: aiohttp.ClientSession) -> None:
        self.session = session
        self.paused_until = 0.0

    async def check(self, *, url: str, image: Optional[bytes] = None) -> DetectorVerdict:
        """Ask the service about an image.

        Parameters
        ----------
        url : :class:`str`
            The direct URL of the image.
        image : :class:`Optional[bytes]`, optional
            The downloaded image file, by default None.

        Returns
        -------
        :class:`DetectorVerdict`
            The `score` is None when the service gave no answer, and `reason` says why.

        """
        if monotonic() < self.paused_until:
            return self.verdict(reason="Paused, the service was out of quota.")

        start: float = perf_counter()
        try:
            res: DetectorVerdict = await self.score(url=url, image=image)
        except (aiohttp.ClientError, TimeoutError) as e:
            # `type(self)` on purpose, the detectors share this method and we want to know which one failed.
            LOGGER.warning("<%s.%s> | Request failed. | URL: %s | Error: %s", type(self).__name__, "check", url, repr(e))
            res = self.verdict(reason=f"Request failed: {e!r}")
        except (KeyError, IndexError, ValueError) as e:
            LOGGER.warning(
                "<%s.%s> | The answer was not in the shape we expect. | URL: %s | Error: %s", type(self).__name__, "check", url, repr(e)
            )
            res = self.verdict(reason=f"Unexpected answer: {e!r}")

        res["seconds"] = round(number=perf_counter() - start, ndigits=2)
        return res

    def pause(self, *, seconds: float) -> None:
        """Stop asking the service for a while, eg. after it says the quota is spent."""
        self.paused_until = monotonic() + seconds
        LOGGER.warning("<%s.%s> | Pausing the detector. | Seconds: %s", type(self).__name__, "pause", seconds)

    async def score(self, *, url: str, image: Optional[bytes] = None) -> DetectorVerdict:
        """Make the request to the service. Each detector overrides this."""
        raise NotImplementedError

    def verdict(self, *, score: Optional[float] = None, reason: str = "", cost: float = 0.0) -> DetectorVerdict:
        """Build a :class:`DetectorVerdict` for this detector, :meth:`check` fills in the seconds."""
        return {"service": self.name, "score": score, "reason": reason, "seconds": 0.0, "cost": cost}


class ClaudeDetector(Detector):
    """Ask a Claude model to judge the image by eye.

    - The image is shrunk to 1568 px and sent as a JPEG, the same as our blind test.
    - A refusal or an API error gives no answer. The next detector gets asked.

    Parameters
    ----------
    session : :class:`aiohttp.ClientSession`
        The session used to download the image when we only have its URL.
    client : :class:`AsyncAnthropic`
        The Anthropic client to call.
    model : :class:`str`, optional
        A model level from :data:`CLAUDE_MODELS` or a full model ID, by default "sonnet".
    effort : :class:`str`, optional
        How hard the model thinks, `low` to `max`, by default "medium".
    fallbacks : :class:`bool`, optional
        If `True`, a refused request is tried again on Anthropic's fallback model, by default True.
        - Ignored for Haiku, which has no fallback.

    """

    name: ClassVar[str] = "claude"
    client: AsyncAnthropic
    model: str
    effort: str
    fallbacks: bool

    def __init__(
        self,
        *,
        session: aiohttp.ClientSession,
        client: AsyncAnthropic,
        model: str = "sonnet",
        effort: str = "medium",
        fallbacks: bool = True,
    ) -> None:
        super().__init__(session=session)
        self.client = client
        self.model = CLAUDE_MODELS.get(model, model)
        self.effort = effort
        self.fallbacks = fallbacks

    @staticmethod
    def shrink(image: bytes) -> str:
        """Shrink an image to 1568 px on its long side and return it as a base64 JPEG."""
        picture: Image.Image = Image.open(io.BytesIO(image))
        # An animated file gives us its first frame.
        picture.seek(0)
        picture = picture.convert(mode="RGB")
        picture.thumbnail(size=(1568, 1568), resample=Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        picture.save(buffer, format="JPEG", quality=92)
        return base64.standard_b64encode(buffer.getvalue()).decode("utf-8")

    async def score(self, *, url: str, image: Optional[bytes] = None) -> DetectorVerdict:
        assert _anthropic  # noqa: S101 # `load_detectors` only builds us when the package imported.
        if image is None:
            async with self.session.get(url=url, timeout=aiohttp.ClientTimeout(total=60)) as req:
                if not 200 <= req.status < 300:
                    return self.verdict(reason=f"Failed to download the image. Status Code: {req.status}")
                image = await req.read()

        try:
            # Pillow blocks. We resize off the event loop.
            encoded: str = await asyncio.to_thread(self.shrink, image)
        except (OSError, ValueError) as e:
            return self.verdict(reason=f"Failed to read the image: {e!r}")

        content: list[dict[str, object]] = [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": encoded}},
            {"type": "text", "text": "Was this image made with an AI image generator or by a person?"},
        ]
        try:
            message: Message | BetaMessage
            if self.fallbacks is True and self.model != CLAUDE_MODELS["haiku"]:
                message = await self.client.beta.messages.create(
                    model=self.model,
                    max_tokens=16000,
                    system=CLAUDE_SYSTEM,
                    betas=["server-side-fallback-2026-07-01"],
                    fallbacks="default",
                    output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": CLAUDE_SCHEMA}},  # pyright: ignore[reportArgumentType]
                    messages=[{"role": "user", "content": content}],  # pyright: ignore[reportArgumentType]
                )
            else:
                message = await self.client.messages.create(
                    model=self.model,
                    max_tokens=16000,
                    system=CLAUDE_SYSTEM,
                    output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": CLAUDE_SCHEMA}},  # pyright: ignore[reportArgumentType]
                    messages=[{"role": "user", "content": content}],  # pyright: ignore[reportArgumentType]
                )
        except (_anthropic.AuthenticationError, _anthropic.PermissionDeniedError) as e:
            # A bad key fails each call. We stop asking for the day.
            self.pause(seconds=86400)
            return self.verdict(reason=f"Anthropic refused our key: {e.message}")
        except _anthropic.RateLimitError as e:
            self.pause(seconds=float(e.response.headers.get("retry-after", "60")))
            return self.verdict(reason=f"Anthropic rate limit: {e.message}")
        except _anthropic.APIStatusError as e:
            LOGGER.warning(
                "<%s.%s> | Anthropic returned an error. | Status Code: %s | Error: %s",
                __class__.__name__,
                "score",
                e.status_code,
                e.message,
            )
            return self.verdict(reason=f"Anthropic error {e.status_code}: {e.message}")
        except _anthropic.APIConnectionError as e:
            return self.verdict(reason=f"Request failed: {e!r}")

        # A fallback model bills at its own price.
        prices: tuple[float, float] = CLAUDE_PRICES.get(message.model, CLAUDE_PRICES.get(self.model, (0.0, 0.0)))
        cost: float = (message.usage.input_tokens * prices[0] + message.usage.output_tokens * prices[1]) / 1_000_000
        if message.stop_reason == "refusal":
            category: Optional[str] = message.stop_details.category if message.stop_details else None
            return self.verdict(reason=f"Claude declined the image. Category: {category}", cost=cost)

        text: str = ""
        for block in message.content:
            if block.type == "text":
                text = block.text

        try:
            answer: dict[str, object] = json.loads(text)
            chance = float(answer["p_ai"])  # pyright: ignore[reportArgumentType]
        except (ValueError, KeyError, TypeError):
            return self.verdict(reason=f"Claude gave no usable answer. Stop Reason: {message.stop_reason}", cost=cost)
        res: DetectorVerdict = self.verdict(score=chance / 100, reason=str(answer.get("reason", "")), cost=cost)
        res["service"] = message.model
        return res


class HiveDetector(Detector):
    """Hive's AI-generated content detection, V3.

    - Hive fetches the image by its URL. A downloaded file is not sent.
    - Each answered call is billed, a refused one is free.

    Parameters
    ----------
    session : :class:`aiohttp.ClientSession`
        The session our requests go through.
    key : :class:`str`
        The Hive API key, `key` under `[HiveAI]` in `.local.ini`.

    """

    name: ClassVar[str] = "hive"
    # USD per image, from Hive's pricing page 2026-11-25.
    price: ClassVar[float] = 0.006
    key: str

    def __init__(self, *, session: aiohttp.ClientSession, key: str) -> None:
        super().__init__(session=session)
        self.key = key

    async def score(self, *, url: str, image: Optional[bytes] = None) -> DetectorVerdict:  # noqa: ARG002 # Hive fetches the URL itself.
        headers: dict[str, str] = {"Authorization": f"Bearer {self.key}"}
        body: dict[str, list[dict[str, str]]] = {"input": [{"media_url": url}]}
        async with self.session.post(url=HIVE_URL, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=60)) as res:
            if not 200 <= res.status < 300:
                error: HiveErrorResponse = await res.json(content_type=None)
                # 400 is a file Hive could not read. Anything else is about our account.
                if res.status != 400:
                    self.pause(seconds=3600)
                LOGGER.warning(
                    "<%s.%s> | Hive refused the request. | Status Code: %s | URL: %s", __class__.__name__, "score", res.status, url
                )
                return self.verdict(reason=f"Hive error {res.status}: {error.get('message', '')}")

            data: HiveResponse = await res.json()

        for entry in data["output"][0]["classes"]:
            if entry["class"] == "ai_generated":
                return self.verdict(score=entry["value"], cost=self.price)
        return self.verdict(reason="Hive's answer had no `ai_generated` class.", cost=self.price)


class MetadataDetector(Detector):
    """Read the marks an AI image generator leaves in the image file.

    - The file is read here and no service is asked. A check is free.
    - A mark scores the image 1.0. A file without a mark gets no answer, most sites strip the marks on upload.
    - We know the PNG text of Stable Diffusion, ComfyUI, NovelAI and InvokeAI, and the Stable Diffusion
      comment in a JPEG or WebP.
    - We know the IPTC "made by a generator" source type, which Content Credentials carry too.

    Parameters
    ----------
    session : :class:`aiohttp.ClientSession`
        The session the other detectors use. This detector makes no requests.

    """

    name: ClassVar[str] = "metadata"

    @staticmethod
    def read(image: bytes) -> Optional[str]:
        """Look through an image file for a generator's mark and say what we found, None when the file has no mark."""
        picture: Image.Image = Image.open(io.BytesIO(image))
        # Only a PNG has `text`. Pillow decodes the file to reach the text saved after the pixels.
        text: dict[str, str] = getattr(picture, "text", {})
        if "Steps:" in text.get("parameters", ""):
            return "The file holds Stable Diffusion settings."
        # ComfyUI saves its node graph as JSON.
        if text.get("prompt", "").lstrip().startswith("{") or text.get("workflow", "").lstrip().startswith("{"):
            return "The file holds a ComfyUI workflow."
        if text.get("Software") == "NovelAI":
            return "The file is signed by NovelAI."
        if "invokeai_metadata" in text or "sd-metadata" in text:
            return "The file holds InvokeAI settings."

        # A JPEG or WebP from Stable Diffusion keeps the settings in the EXIF user comment, as UTF-16.
        comment: object = picture.getexif().get_ifd(0x8769).get(0x9286)
        if isinstance(comment, bytes) and b"Steps:" in comment.replace(b"\x00", b""):
            return "The file holds Stable Diffusion settings."
        # The IPTC source type is spelled out in XMP and in Content Credentials.
        if b"trainedAlgorithmicMedia" in image:
            return "The tool that saved the file marked it as AI generated."
        return None

    async def score(self, *, url: str, image: Optional[bytes] = None) -> DetectorVerdict:  # noqa: ARG002 # We only read the file.
        if image is None:
            return self.verdict(reason="We need the downloaded file.")

        try:
            # Pillow blocks. We read the file off the event loop.
            found: Optional[str] = await asyncio.to_thread(self.read, image)
        except (OSError, ValueError) as e:
            return self.verdict(reason=f"Failed to read the image: {e!r}")

        if found is None:
            return self.verdict(reason="The file has no generator marks.")
        return self.verdict(score=1.0, reason=found)


class SightengineDetector(Detector):
    """Sightengine's `genai` model.

    - Sightengine fetches the image by its URL. A downloaded file is not sent.
    - A check is 5 operations. The free plan has 2,000 operations a month and 500 a day.
    - It cannot fetch imgur links.

    Parameters
    ----------
    session : :class:`aiohttp.ClientSession`
        The session our requests go through.
    api_user : :class:`str`
        The Sightengine user, `api_user` under `[SightEngine]` in `.local.ini`.
    api_secret : :class:`str`
        The Sightengine secret, `api_key` under `[SightEngine]` in `.local.ini`.

    """

    name: ClassVar[str] = "sightengine"
    api_user: str
    api_secret: str

    def __init__(self, *, session: aiohttp.ClientSession, api_user: str, api_secret: str) -> None:
        super().__init__(session=session)
        self.api_user = api_user
        self.api_secret = api_secret

    async def score(self, *, url: str, image: Optional[bytes] = None) -> DetectorVerdict:  # noqa: ARG002 # Sightengine fetches the URL itself.
        params: dict[str, str] = {"models": "genai", "api_user": self.api_user, "api_secret": self.api_secret, "url": url}
        async with self.session.get(url=SIGHTENGINE_URL, params=params, timeout=aiohttp.ClientTimeout(total=60)) as res:
            # A failure comes back as JSON too, with a 400.
            data: SightengineResponse = await res.json(content_type=None)

        error = data.get("error")
        if error is not None:
            # The free plan's operations come back the next day.
            if error["type"] == "usage_limit":
                self.pause(seconds=3600)
            LOGGER.warning(
                "<%s.%s> | Sightengine refused the request. | Type: %s | URL: %s", __class__.__name__, "score", error["type"], url
            )
            return self.verdict(reason=f"Sightengine {error['type']}: {error['message']}")

        result = data.get("type")
        if result is None:
            return self.verdict(reason="Sightengine's answer had no `type`.")
        return self.verdict(score=result["ai_generated"])


class DetectorChain:
    """The detectors asked about one image, the cheap screen first.

    - The `screen` looks at each image first. Only an image the screen calls AI goes on to the `detectors`.
    - Without a `screen` all images go to the `detectors`.
    - An image is only called AI when one of the `detectors` says so.

    Parameters
    ----------
    detectors : :class:`list[Detector]`
        The detectors that give the final answer, asked first to last until one gives a score.
    screen : :class:`Optional[Detector]`, optional
        A cheap detector that sees each image first, by default None.

    """

    detectors: list[Detector]
    screen: Optional[Detector]

    def __init__(self, *, detectors: list[Detector], screen: Optional[Detector] = None) -> None:
        self.detectors = detectors
        self.screen = screen

    async def check(self, *, url: str, image: Optional[bytes] = None) -> Optional[DetectorVerdict]:
        """Ask the chain about an image.

        Parameters
        ----------
        url : :class:`str`
            The direct URL of the image.
        image : :class:`Optional[bytes]`, optional
            The downloaded image file, by default None.

        Returns
        -------
        :class:`Optional[DetectorVerdict]`
            The verdict to act on, its `cost` is what the screen and the detector cost together.
            - A `score` over :data:`AI_SCORE` means a detector called the image AI.
            - A `score` of None means nobody could say. That includes an image the screen called AI
              with no detector left to confirm it.

        """
        first: Optional[DetectorVerdict] = None
        if self.screen is not None:
            first = await self.screen.check(url=url, image=image)
            # The screen says a person made it, we stop here.
            if first["score"] is not None and first["score"] <= AI_SCORE:
                return first

        res: Optional[DetectorVerdict] = await second_opinion(self.detectors, url=url, image=image)
        if first is None:
            return res
        if res is None:
            first["score"] = None
            first["reason"] = "The screen called it AI and we have no detector to confirm it."
            return first

        res["cost"] += first["cost"]
        res["seconds"] += first["seconds"]
        return res


def _claude_client(settings: ConfigParser) -> Optional[AsyncAnthropic]:
    if _anthropic is None:
        return None

    client: AsyncAnthropic = _anthropic.AsyncAnthropic(
        api_key=settings.get(section="ANTHROPIC", option="api_key", fallback=None),
    )
    # The client builds without a key and fails on its first request. We check for the key here.
    if client.api_key is None and client.auth_token is None and client.credentials is None:
        LOGGER.info("<%s.%s> | Skipping Claude, we have no Anthropic key.", __name__, "_claude_client")
        return None
    return client


def load_chain(*, settings: ConfigParser, session: aiohttp.ClientSession) -> Optional[DetectorChain]:
    """Build the :class:`DetectorChain` `.local.ini` asks for.

    On top of what :func:`load_detectors` reads, the optional `[AI_DETECT]` section takes:
    - `enabled`: `false` turns AI detection off, by default `true`.
    - `screen`: the Claude model level that sees each image first, by default `haiku`. `none` for no screen.

    Parameters
    ----------
    settings : :class:`ConfigParser`
        The parsed `.local.ini`.
    session : :class:`aiohttp.ClientSession`
        The session the detectors make their requests through.

    Returns
    -------
    :class:`Optional[DetectorChain]`
        None when AI detection is turned off or `.local.ini` has no key for any detector.

    """
    if settings.getboolean(section="AI_DETECT", option="enabled", fallback=True) is False:
        return None

    detectors: list[Detector] = load_detectors(settings=settings, session=session)
    if not detectors:
        return None

    screen: Optional[Detector] = None
    level: str = settings.get(section="AI_DETECT", option="screen", fallback="haiku").strip().lower()
    if level and level != "none":
        client: Optional[AsyncAnthropic] = _claude_client(settings=settings)
        if client is not None:
            screen = ClaudeDetector(session=session, client=client, model=level)
    return DetectorChain(detectors=detectors, screen=screen)


def load_detectors(*, settings: ConfigParser, session: aiohttp.ClientSession) -> list[Detector]:
    """Build the detectors `.local.ini` has keys for, in the order we ask them.

    The optional `[AI_DETECT]` section sets it up:
    - `order`: the detectors to ask, first to last, by default `sightengine, hive, claude`.
    - `claude_model`: a model level from :data:`CLAUDE_MODELS` or a full model ID, by default `sonnet`.
    - `claude_effort`: `low` to `max`, by default `medium`.

    The keys are `key` under `[HiveAI]`, `api_user` and `api_key` under `[SightEngine]`, and `api_key`
    under `[ANTHROPIC]`. Without `[ANTHROPIC]` the Anthropic client looks for `ANTHROPIC_API_KEY` itself.

    Parameters
    ----------
    settings : :class:`ConfigParser`
        The parsed `.local.ini`.
    session : :class:`aiohttp.ClientSession`
        The session the detectors make their requests through.

    Returns
    -------
    :class:`list[Detector]`
        The detectors we have keys for. A detector with no key is left out.

    """
    order: str = settings.get(section="AI_DETECT", option="order", fallback="sightengine, hive, claude")
    detectors: list[Detector] = []
    for entry in order.split(","):
        name: str = entry.strip().lower()
        if name == "hive" and settings.has_option(section="HiveAI", option="key"):
            detectors.append(HiveDetector(session=session, key=settings.get(section="HiveAI", option="key")))

        elif name == "sightengine" and settings.has_option(section="SightEngine", option="api_key"):
            detectors.append(
                SightengineDetector(
                    session=session,
                    api_user=settings.get(section="SightEngine", option="api_user"),
                    api_secret=settings.get(section="SightEngine", option="api_key"),
                ),
            )

        elif name == "claude":
            client: Optional[AsyncAnthropic] = _claude_client(settings=settings)
            if client is None:
                continue

            detectors.append(
                ClaudeDetector(
                    session=session,
                    client=client,
                    model=settings.get(section="AI_DETECT", option="claude_model", fallback="sonnet"),
                    effort=settings.get(section="AI_DETECT", option="claude_effort", fallback="medium"),
                ),
            )

        else:
            LOGGER.info("<%s.%s> | Skipping a detector we have no key or package for. | Detector: %s", __name__, "load_detectors", name)
    return detectors


async def second_opinion(detectors: list[Detector], *, url: str, image: Optional[bytes] = None) -> Optional[DetectorVerdict]:
    """Ask each detector in order until one of them gives a score.

    Parameters
    ----------
    detectors : :class:`list[Detector]`
        The detectors to ask, first to last, eg. from :func:`load_detectors`.
    url : :class:`str`
        The direct URL of the image.
    image : :class:`Optional[bytes]`, optional
        The downloaded image file, by default None.

    Returns
    -------
    :class:`Optional[DetectorVerdict]`
        The first verdict with a score. If no detector gave a score, the last verdict, or None for an empty list.

    """
    res: Optional[DetectorVerdict] = None
    for detector in detectors:
        res = await detector.check(url=url, image=image)
        if res["score"] is not None:
            return res
    return res
