"""Human friendly time parsing and timezone lookup, ported from RoboDanny.

Sources:
- https://github.com/Rapptz/RoboDanny/blob/rewrite/cogs/utils/time.py
- https://github.com/Rapptz/RoboDanny/blob/rewrite/cogs/reminder.py (the timezone lookup)
Copyright (c) 2015 Rapptz

This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0. If a copy of the MPL was not
distributed with this file, You can obtain one at http://mozilla.org/MPL/2.0/. A copy ships beside this file as
`utils/LICENSE_RoboDanny.txt`.

Changes from the original:
- The user's timezone comes from our `Reminder` cog, looked up by name.
- The timezone lookup lives here as functions, out of the cog, along with our own `convert_timezones`.
- Dropped the slash command transformers and the standalone converters, we only use the prefix command.
- Typed and documented to match Kuma Kuma.
"""

from __future__ import annotations

import datetime
import re
from typing import TYPE_CHECKING, Any, NamedTuple, Optional, Union, cast

import aiohttp
import discord
import parsedatetime as pdt
import pytz
from dateutil.relativedelta import relativedelta
from dateutil.zoneinfo import get_zonefile_instance
from discord import app_commands
from discord.ext import commands
from lxml import etree  # type: ignore[attr-defined]  # lxml ships no type stubs

from . import fuzzy
from .formats import format_dt, human_join, plural

if TYPE_CHECKING:
    from extensions.reminder import Reminder
    from kuma_kuma import Kuma_Kuma

    from .context import KumaContext

__all__ = (
    "FriendlyTimeResult",
    "FutureTime",
    "HumanTime",
    "ShortTime",
    "Time",
    "TimeZone",
    "UserFriendlyTime",
    "convert_timezones",
    "find_timezone",
    "format_relative",
    "get_tzinfo",
    "human_timedelta",
    "parse_bcp47_timezones",
)

# Monkey patch mins and secs into the units.
units: dict[str, list[str]] = pdt.pdtLocales["en_US"].units
if "mins" not in units["minutes"]:
    units["minutes"].append("mins")
if "secs" not in units["seconds"]:
    units["seconds"].append("secs")


# region --- Timezones ---
valid_timezones: set[str] = set(get_zonefile_instance().zones)

# CLDR identifiers for the most common timezones, for the default autocomplete drop down.
# Limited to 25 choices.
DEFAULT_POPULAR_TIMEZONE_IDS = (
    # America
    "usnyc",  # America/New_York
    "uslax",  # America/Los_Angeles
    "uschi",  # America/Chicago
    "usden",  # America/Denver
    # India
    "inccu",  # Asia/Kolkata
    # Europe
    "trist",  # Europe/Istanbul
    "rumow",  # Europe/Moscow
    "gblon",  # Europe/London
    "frpar",  # Europe/Paris
    "esmad",  # Europe/Madrid
    "deber",  # Europe/Berlin
    "grath",  # Europe/Athens
    "uaiev",  # Europe/Kyiv
    "itrom",  # Europe/Rome
    "nlams",  # Europe/Amsterdam
    "plwaw",  # Europe/Warsaw
    # Canada
    "cator",  # America/Toronto
    # Australia
    "aubne",  # Australia/Brisbane
    "ausyd",  # Australia/Sydney
    # Brazil
    "brsao",  # America/Sao_Paulo
    # Japan
    "jptyo",  # Asia/Tokyo
    # China
    "cnsha",  # Asia/Shanghai
)

# User friendly timezone names, some manual and most from the CLDR database once `parse_bcp47_timezones` runs.
_timezone_aliases: dict[str, str] = {
    "Eastern Time": "America/New_York",
    "Central Time": "America/Chicago",
    "Mountain Time": "America/Denver",
    "Pacific Time": "America/Los_Angeles",
    # (Unfortunately) special case American timezone abbreviations
    "EST": "America/New_York",
    "CST": "America/Chicago",
    "MST": "America/Denver",
    "PST": "America/Los_Angeles",
    "EDT": "America/New_York",
    "CDT": "America/Chicago",
    "MDT": "America/Denver",
    "PDT": "America/Los_Angeles",
}


class CLDRDataEntry(NamedTuple):
    description: str
    aliases: list[str]
    deprecated: bool
    preferred: Optional[str]


class TimeZone(NamedTuple):
    """A timezone match, the name we show and its IANA key."""

    label: str
    key: str


async def parse_bcp47_timezones() -> list[app_commands.Choice[str]]:
    """Builds the popular timezone choices from the CLDR BCP47 timezone table.

    Also fills in :data:`_timezone_aliases`, mapping a human description ("Eastern Time") onto the
    IANA name it resolves to, following CLDR's `preferred` entries where one is given.

    Returns
    -------
    :class:`list[app_commands.Choice[str]]`
        One choice per entry in :data:`DEFAULT_POPULAR_TIMEZONE_IDS`, empty when the request fails.

    Raises
    ------
    aiohttp.ClientError
        The CLDR table could not be fetched.

    """
    default_timezones: list[app_commands.Choice[str]] = []
    # The session is the context manager too, so an early return still closes it.
    async with (
        aiohttp.ClientSession() as session,
        session.get("https://raw.githubusercontent.com/unicode-org/cldr/main/common/bcp47/timezone.xml") as response,
    ):
        if response.status != 200:
            return default_timezones

        parser = etree.XMLParser(ns_clean=True, recover=True, encoding="utf-8")
        tree = etree.fromstring(await response.read(), parser=parser)

    # Build a temporary dictionary to resolve "preferred" mappings.
    entries: dict[str, CLDRDataEntry] = {
        node.attrib["name"]: CLDRDataEntry(
            description=node.attrib["description"],
            aliases=node.get("alias", "Etc/Unknown").split(" "),
            deprecated=node.get("deprecated", "false") == "true",
            preferred=node.get("preferred"),
        )
        for node in tree.iter("type")
        # Filter the Etc/ entries (except UTC).
        if not node.attrib["name"].startswith(("utcw", "utce", "unk")) and not node.attrib["description"].startswith("POSIX")
    }

    for entry in entries.values():
        # These use the first entry in the alias list as the "canonical" name to use when mapping the
        # timezone to the IANA database.
        # The CLDR database is not particularly correct when it comes to these, but neither is the IANA database.
        # It turns out the notion of a "canonical" name is a bit of a mess. This works fine for users where
        # this is only used for display purposes, but it's not ideal.
        if entry.preferred is not None:
            preferred: Optional[CLDRDataEntry] = entries.get(entry.preferred)
            if preferred is not None:
                _timezone_aliases[entry.description] = preferred.aliases[0]
        else:
            _timezone_aliases[entry.description] = entry.aliases[0]

    for key in DEFAULT_POPULAR_TIMEZONE_IDS:
        popular: Optional[CLDRDataEntry] = entries.get(key)
        if popular is not None:
            default_timezones.append(app_commands.Choice(name=popular.description, value=popular.aliases[0]))

    return default_timezones


def find_timezone(query: str) -> Optional[TimeZone]:
    """Find the closest timezone to what the command author typed.

    Parameters
    ----------
    query : :class:`str`
        An IANA name (`America/Los_Angeles`), a CLDR name (`Pacific Time`) or an abbreviation (`PST`).

    Returns
    -------
    :class:`Optional[TimeZone]`
        The best match, or None when nothing matched.

    """
    # The aliases go first since they handle the short codes slightly better.
    if query in _timezone_aliases:
        return TimeZone(label=query, key=_timezone_aliases[query])

    if query in valid_timezones:
        return TimeZone(label=query, key=query)

    # A `/` means they typed a raw IANA name, otherwise it's one of the CLDR names.
    if "/" in query:
        matches: list[str] = fuzzy.finder(query, valid_timezones)
        return None if len(matches) == 0 else TimeZone(label=matches[0], key=matches[0])

    matches = fuzzy.finder(query, _timezone_aliases.keys())
    return None if len(matches) == 0 else TimeZone(label=matches[0], key=_timezone_aliases[matches[0]])


async def convert_timezones(tz: str) -> datetime.datetime:
    """Returns the current time in the named timezone.

    Parameters
    ----------
    tz : :class:`str`
        An IANA timezone name, eg. `America/New_York`.

    Returns
    -------
    :class:`datetime.datetime`
        Now, as an aware datetime in that zone.

    """
    return datetime.datetime.astimezone(discord.utils.utcnow(), tz=pytz.timezone(tz))


async def get_tzinfo(bot: Kuma_Kuma, user_id: int) -> datetime.tzinfo:
    """The timezone a user set with the `timezone set` command.

    Parameters
    ----------
    bot : :class:`Kuma_Kuma`
        The bot, used to find the `Reminder` cog.
    user_id : :class:`int`
        The Discord user ID.

    Returns
    -------
    :class:`datetime.tzinfo`
        The user's timezone, or UTC when they never set one or the `Reminder` cog isn't loaded.

    """
    cog = bot.get_cog("Reminder")
    if cog is None:
        return datetime.UTC
    return await cast("Reminder", cog).get_tzinfo(user_id)


# endregion


# region --- Time parsing ---
class ShortTime:
    """A short offset such as `2d`, `1h30m` or `10w`, or a Discord timestamp `<t:...>`.

    Raises
    ------
    commands.BadArgument
        The argument is not a short offset or a Discord timestamp.

    """

    compiled: re.Pattern[str] = re.compile(
        """
           (?:(?P<years>[0-9])(?:years?|y))?                      # e.g. 2y
           (?:(?P<months>[0-9]{1,2})(?:months?|mon?))?            # e.g. 2months
           (?:(?P<weeks>[0-9]{1,4})(?:weeks?|w))?                 # e.g. 10w
           (?:(?P<days>[0-9]{1,5})(?:days?|d))?                   # e.g. 14d
           (?:(?P<hours>[0-9]{1,5})(?:hours?|hr?s?))?             # e.g. 12h
           (?:(?P<minutes>[0-9]{1,5})(?:minutes?|m(?:ins?)?))?    # e.g. 10m
           (?:(?P<seconds>[0-9]{1,5})(?:seconds?|s(?:ecs?)?))?    # e.g. 15s
        """,
        re.VERBOSE,
    )

    discord_fmt: re.Pattern[str] = re.compile(r"<t:(?P<ts>[0-9]+)(?:\:?[RFfDdTt])?>")

    dt: datetime.datetime

    def __init__(
        self,
        argument: str,
        *,
        now: Optional[datetime.datetime] = None,
        tzinfo: datetime.tzinfo = datetime.UTC,
    ) -> None:
        match: Optional[re.Match[str]] = self.compiled.fullmatch(argument)
        if match is None or not match.group(0):
            match = self.discord_fmt.fullmatch(argument)
            if match is None:
                msg = "invalid time provided"
                raise commands.BadArgument(msg)

            self.dt = datetime.datetime.fromtimestamp(int(match.group("ts")), tz=datetime.UTC)
            if tzinfo is not datetime.UTC:
                self.dt = self.dt.astimezone(tzinfo)
            return

        data: dict[str, int] = {key: int(value) for key, value in match.groupdict(default=0).items()}
        now = now or datetime.datetime.now(datetime.UTC)
        self.dt = now + relativedelta(**data)  # pyright: ignore[reportArgumentType]
        if tzinfo is not datetime.UTC:
            self.dt = self.dt.astimezone(tzinfo)


class HumanTime:
    """Natural language time such as `tomorrow`, `next thursday at 3pm` or `3 days`.

    .. note::
        Pass `now` already converted to `tzinfo`. parsedatetime reads the clock off `now` and we label the result
        with `tzinfo`. A UTC `now` for a user in another timezone lands hours off.

    Raises
    ------
    commands.BadArgument
        parsedatetime found no date or time in the argument.

    """

    calendar: pdt.Calendar = pdt.Calendar(version=pdt.VERSION_CONTEXT_STYLE)

    def __init__(
        self,
        argument: str,
        *,
        now: Optional[datetime.datetime] = None,
        tzinfo: datetime.tzinfo = datetime.UTC,
    ) -> None:
        now = now or datetime.datetime.now(tzinfo)
        dt, result = self.calendar.parseDT(argument, sourceTime=now, tzinfo=None)
        # `VERSION_CONTEXT_STYLE` makes parseDT hand back a pdtContext, the stubs only know the older int flag.
        status: pdt.pdtContext = cast("pdt.pdtContext", result)
        if not status.hasDateOrTime:
            msg = 'invalid time provided, try e.g. "tomorrow" or "3 days"'
            raise commands.BadArgument(msg)

        if not status.hasTime:
            # Replace it with the current time.
            dt = dt.replace(hour=now.hour, minute=now.minute, second=now.second, microsecond=now.microsecond)

        self.dt: datetime.datetime = dt.replace(tzinfo=tzinfo)
        if now.tzinfo is None:
            now = now.replace(tzinfo=datetime.UTC)
        self._past: bool = self.dt < now


class Time(HumanTime):
    """Tries :class:`ShortTime` first, then falls back to :class:`HumanTime`."""

    def __init__(
        self,
        argument: str,
        *,
        now: Optional[datetime.datetime] = None,
        tzinfo: datetime.tzinfo = datetime.UTC,
    ) -> None:
        try:
            short: ShortTime = ShortTime(argument, now=now, tzinfo=tzinfo)
        except commands.BadArgument:
            super().__init__(argument, now=now, tzinfo=tzinfo)
        else:
            self.dt = short.dt
            self._past = False


class FutureTime(Time):
    """A :class:`Time` that refuses anything in the past.

    Raises
    ------
    commands.BadArgument
        The time could not be parsed, or it is in the past.

    """

    def __init__(
        self,
        argument: str,
        *,
        now: Optional[datetime.datetime] = None,
        tzinfo: datetime.tzinfo = datetime.UTC,
    ) -> None:
        super().__init__(argument, now=now, tzinfo=tzinfo)

        if self._past:
            msg = "this time is in the past"
            raise commands.BadArgument(msg)


class FriendlyTimeResult:
    """What :class:`UserFriendlyTime` hands back, the time and the text left over around it."""

    dt: datetime.datetime
    arg: str

    __slots__ = ("arg", "dt")

    def __init__(self, dt: datetime.datetime) -> None:
        self.dt = dt
        self.arg = ""

    async def ensure_constraints(self, ctx: KumaContext, uft: UserFriendlyTime, now: datetime.datetime, remaining: str) -> None:
        """Checks the time is in the future and runs the leftover text through the converter.

        Raises
        ------
        commands.BadArgument
            The time is in the past, or there is no text after it and no default.

        """
        if self.dt < now:
            msg = "This time is in the past."
            raise commands.BadArgument(msg)

        if not remaining:
            if uft.default is None:
                msg = "Missing argument after the time."
                raise commands.BadArgument(msg)
            remaining = uft.default

        if uft.converter is not None:
            self.arg = await uft.converter.convert(ctx, remaining)
        else:
            self.arg = remaining


class UserFriendlyTime(commands.Converter):
    """Splits a time and its text out of one argument, that way quotes aren't absolutely necessary.

    Parameters
    ----------
    converter : :class:`Optional[Union[type[commands.Converter], commands.Converter]]`, optional
        Runs on the text left over after the time, by default None.
    default : :class:`Any`, optional
        The text to use when nothing is left over, by default None which makes the text required.

    """

    def __init__(
        self,
        converter: Optional[Union[type[commands.Converter], commands.Converter]] = None,
        *,
        default: Any = None,
    ) -> None:
        if isinstance(converter, type) and issubclass(converter, commands.Converter):
            converter = converter()

        if converter is not None and not isinstance(converter, commands.Converter):
            msg = "commands.Converter subclass necessary."
            raise TypeError(msg)

        self.converter: Optional[commands.Converter] = converter
        self.default: Any = default

    async def convert(self, ctx: KumaContext, argument: str) -> FriendlyTimeResult:
        """Parse the time out of the start or end of `argument`.

        Raises
        ------
        commands.BadArgument
            No time was found, it sits in the middle of the text, or it is in the past.

        """
        calendar: pdt.Calendar = HumanTime.calendar
        regex: re.Pattern[str] = ShortTime.compiled
        now: datetime.datetime = ctx.message.created_at
        tzinfo: datetime.tzinfo = await get_tzinfo(ctx.bot, ctx.author.id)

        match: Optional[re.Match[str]] = regex.match(argument)
        if match is not None and match.group(0):
            data: dict[str, int] = {key: int(value) for key, value in match.groupdict(default=0).items()}
            remaining: str = argument[match.end() :].strip()
            dt: datetime.datetime = now + relativedelta(**data)  # pyright: ignore[reportArgumentType]
            result: FriendlyTimeResult = FriendlyTimeResult(dt.astimezone(tzinfo))
            await result.ensure_constraints(ctx, self, now, remaining)
            return result

        match = ShortTime.discord_fmt.match(argument)
        if match is not None:
            result = FriendlyTimeResult(datetime.datetime.fromtimestamp(int(match.group("ts")), tz=datetime.UTC).astimezone(tzinfo))
            remaining = argument[match.end() :].strip()
            await result.ensure_constraints(ctx, self, now, remaining)
            return result

        # Apparently nlp does not like "from now",
        # it likes "from x" in other cases though so let me handle the 'now' case.
        if argument.endswith("from now"):
            argument = argument[:-8].strip()

        # Starts with "me to", "me in", or "me at ".
        if argument[0:6] in ("me to ", "me in ", "me at "):
            argument = argument[6:]

        # Have to adjust the timezone so pdt knows how to handle things like "tomorrow at 6pm" in an aware way.
        now = now.astimezone(tzinfo)
        elements = calendar.nlp(argument, sourceTime=now)
        if elements is None or len(elements) == 0:
            msg = 'Invalid time provided, try e.g. "tomorrow" or "3 days".'
            raise commands.BadArgument(msg)

        # Handle the following cases:
        # "date time" foo
        # date time foo
        # foo date time

        # First the first two cases:
        dt, status, begin, end, _dt_string = elements[0]

        if not status.hasDateOrTime:
            msg = 'Invalid time provided, try e.g. "tomorrow" or "3 days".'
            raise commands.BadArgument(msg)

        if begin not in (0, 1) and end != len(argument):
            msg = (
                "Time is either in an inappropriate location, which must be either at the end or beginning of your input, "
                "or I just flat out did not understand what you meant. Sorry."
            )
            raise commands.BadArgument(msg)

        dt = dt.replace(tzinfo=tzinfo)
        if not status.hasTime:
            # Replace it with the current time.
            dt = dt.replace(hour=now.hour, minute=now.minute, second=now.second, microsecond=now.microsecond)

        # If it's in the past, and it has a time but no date, assume it's for the next occurrence of that time.
        if status.hasTime and not status.hasDate and dt < now:
            dt += datetime.timedelta(days=1)

        # If midnight is provided, just default to next day.
        if status.accuracy == pdt.pdtContext.ACU_HALFDAY:
            dt += datetime.timedelta(days=1)

        result = FriendlyTimeResult(dt)
        remaining = ""

        if begin in (0, 1):
            if begin == 1:
                # Check if it's quoted.
                if argument[0] != '"':
                    msg = "Expected quote before time input..."
                    raise commands.BadArgument(msg)

                if not (end < len(argument) and argument[end] == '"'):
                    msg = "If the time is quoted, you must unquote it."
                    raise commands.BadArgument(msg)

                remaining = argument[end + 1 :].lstrip(" ,.!")
            else:
                remaining = argument[end:].lstrip(" ,.!")
        elif len(argument) == end:
            remaining = argument[:begin].strip()

        await result.ensure_constraints(ctx, self, now, remaining)
        return result


def human_timedelta(
    dt: datetime.datetime,
    *,
    source: Optional[datetime.datetime] = None,
    accuracy: Optional[int] = 3,
    brief: bool = False,
    suffix: bool = True,
) -> str:
    """Turns the gap between two datetimes into words, eg. `2 hours and 5 minutes`.

    Parameters
    ----------
    dt : :class:`datetime.datetime`
        The datetime to describe.
    source : :class:`Optional[datetime.datetime]`, optional
        What to measure from, by default None which means now.
    accuracy : :class:`Optional[int]`, optional
        How many units to keep, by default 3. None keeps them all.
    brief : :class:`bool`, optional
        Use `2h 5m` instead of `2 hours and 5 minutes`, by default False.
    suffix : :class:`bool`, optional
        Add ` ago` when `dt` is in the past, by default True.

    Returns
    -------
    :class:`str`
        The gap in words, or `now` when there is no gap.

    """
    now: datetime.datetime = source or datetime.datetime.now(datetime.UTC)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.UTC)

    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.UTC)

    # Microsecond free zone.
    now = now.replace(microsecond=0)
    dt = dt.replace(microsecond=0)

    # Make sure they're both in the timezone.
    now = now.astimezone(datetime.UTC)
    dt = dt.astimezone(datetime.UTC)

    # This implementation uses relativedelta instead of the much more obvious
    # divmod approach with seconds because the seconds approach is not entirely
    # accurate once you go over 1 week in terms of accuracy since you have to
    # hardcode a month as 30 or 31 days.
    # A query like "11 months" can be interpreted as "!1 months and 6 days".
    if dt > now:
        delta: relativedelta = relativedelta(dt, now)
        output_suffix: str = ""
    else:
        delta = relativedelta(now, dt)
        output_suffix = " ago" if suffix else ""

    attrs: list[tuple[str, str]] = [
        ("year", "y"),
        ("month", "mo"),
        ("day", "d"),
        ("hour", "h"),
        ("minute", "m"),
        ("second", "s"),
    ]

    output: list[str] = []
    for attr, brief_attr in attrs:
        amount: int = getattr(delta, attr + "s")
        if not amount:
            continue

        if attr == "day":
            weeks: int = delta.weeks
            if weeks:
                amount -= weeks * 7
                if not brief:
                    output.append(format(plural(weeks), "week"))
                else:
                    output.append(f"{weeks}w")

        if amount <= 0:
            continue

        if brief:
            output.append(f"{amount}{brief_attr}")
        else:
            output.append(format(plural(amount), attr))

    if accuracy is not None:
        output = output[:accuracy]

    if len(output) == 0:
        return "now"
    if not brief:
        return human_join(output, final="and") + output_suffix
    return " ".join(output) + output_suffix


def format_relative(dt: datetime.datetime) -> str:
    """A Discord relative timestamp, eg. `in 2 hours`."""
    return format_dt(dt, "R")


# endregion
