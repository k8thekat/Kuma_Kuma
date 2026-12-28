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

import logging
from typing import TYPE_CHECKING, Optional

import aiohttp

if TYPE_CHECKING:
    from configparser import ConfigParser

    from ._types import DanbooruMatch, DanbooruPost

__all__ = (
    "DANBOORU_URL",
    "MATCH_SCORE",
    "Danbooru",
    "artist_names",
    "load_danbooru",
)

LOGGER: logging.Logger = logging.getLogger(__name__)

DANBOORU_URL = "https://danbooru.donmai.us"
# Over 220 of our Reddit posts an unrelated picture scored 67 or less and a real match 80 or more.
MATCH_SCORE: float = 80.0


class Danbooru:
    """Find an image on Danbooru by picture.

    .. code-block:: python

        danbooru = load_danbooru(settings=settings, session=self.bot.session)
        res = await danbooru.find_source(url=img_url)
        if res is not None:
            original = res["post"].get("file_url")

    - A match carries the original file, the artist and where the uploader found the image.
    - Danbooru bans AI art. A match also tells us a person made the image, unless the post is tagged `ai-generated`.
    - Danbooru allows one search a second, with a burst of 20.

    Parameters
    ----------
    session : :class:`aiohttp.ClientSession`
        The session our requests go through.
    username : :class:`str`
        The Danbooru account, `username` under `[DANBOORU]` in `.local.ini`.
    api_key : :class:`str`
        The account's API key, `api_key` under `[DANBOORU]` in `.local.ini`.
        - The key needs the `iqdb_queries:show` permission.
    match : :class:`float`, optional
        The lowest score we take as the same image, by default :data:`MATCH_SCORE`.

    """

    session: aiohttp.ClientSession
    headers: dict[str, str]
    match: float

    def __init__(self, *, session: aiohttp.ClientSession, username: str, api_key: str, match: float = MATCH_SCORE) -> None:
        self.session = session
        # Danbooru wants a client to name itself, and takes our login as basic auth.
        self.headers = {
            "Authorization": aiohttp.encode_basic_auth(login=username, password=api_key),
            "User-Agent": "Kuma Kuma (Discord bot)",
        }
        self.match = match

    async def find_source(self, *, url: str) -> Optional[DanbooruMatch]:
        """Search Danbooru for the image at a URL.

        .. note::
            Danbooru downloads the image from `url` itself, so it has to be a direct link to the file.

        Parameters
        ----------
        url : :class:`str`
            The direct URL of the image to look for.

        Returns
        -------
        :class:`Optional[DanbooruMatch]`
            The closest post when its score is :attr:`match` or more. None when Danbooru has no such post
            or the search failed.

        """
        params: dict[str, str | int] = {"url": url, "limit": 3}
        try:
            async with self.session.get(
                url=f"{DANBOORU_URL}/iqdb_queries.json",
                params=params,
                headers=self.headers,
                timeout=aiohttp.ClientTimeout(total=60),
            ) as res:
                if not 200 <= res.status < 300:
                    LOGGER.warning(
                        "<%s.%s> | Danbooru refused the search. | Status Code: %s | URL: %s",
                        __class__.__name__,
                        "find_source",
                        res.status,
                        url,
                    )
                    return None
                data: list[DanbooruMatch] = await res.json()
        except (aiohttp.ClientError, TimeoutError) as e:
            LOGGER.warning("<%s.%s> | Request failed. | URL: %s | Error: %s", __class__.__name__, "find_source", url, repr(e))
            return None

        closest: Optional[DanbooruMatch] = None
        for entry in data:
            if closest is None or entry["score"] > closest["score"]:
                closest = entry

        if closest is None or closest["score"] < self.match:
            return None
        return closest


def artist_names(*, post: DanbooruPost) -> list[str]:
    """The artists of a post as names we can show.

    Danbooru joins several artists with a space, and the words of a single name with an underscore.

    Parameters
    ----------
    post : :class:`DanbooruPost`
        The post, eg. the `post` of a :class:`DanbooruMatch`.

    Returns
    -------
    :class:`list[str]`
        A name per artist, eg. `kurenaiz_(kuayrenaiz)` reads `kurenaiz (kuayrenaiz)`. Empty when Danbooru lists no artist.

    """
    return [name.replace("_", " ") for name in post["tag_string_artist"].split()]


def load_danbooru(*, settings: ConfigParser, session: aiohttp.ClientSession) -> Optional[Danbooru]:
    """Build :class:`Danbooru` from the `[DANBOORU]` section of `.local.ini`.

    Parameters
    ----------
    settings : :class:`ConfigParser`
        The parsed `.local.ini`.
    session : :class:`aiohttp.ClientSession`
        The session the searches go through.

    Returns
    -------
    :class:`Optional[Danbooru]`
        None when `.local.ini` has no `username` and `api_key` under `[DANBOORU]`.

    """
    if not settings.has_option(section="DANBOORU", option="username") or not settings.has_option(section="DANBOORU", option="api_key"):
        LOGGER.info("<%s.%s> | Skipping Danbooru, we have no login for it.", __name__, "load_danbooru")
        return None

    return Danbooru(
        session=session,
        username=settings.get(section="DANBOORU", option="username"),
        api_key=settings.get(section="DANBOORU", option="api_key"),
    )
