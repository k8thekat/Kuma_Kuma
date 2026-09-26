"""Copyright (C) 2021-2025 Katelynn Cadwallader.

This file is part of Kuma Kuma Bear, a Discord Bot.

Kuma Kuma Bear is free software; you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation; either version 3, or (at your option)
any later version.

Kuma Kuma Bear is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY
or FITNESS FOR A PARTICULAR PURPOSE.  See the GNU General Public
License for more details.

You should have received a copy of the GNU General Public License
along with Kuma Kuma Bear; see the file COPYING.  If not, write to the Free
Software Foundation, 51 Franklin Street - Fifth Floor, Boston, MA
02110-1301, USA.
"""

from __future__ import annotations

import datetime
import logging
import traceback as tb_module
from hashlib import sha256
from io import BytesIO
from typing import TYPE_CHECKING, Any, ClassVar, Optional, Union

import discord

from .cog import KumaEmojiTable
from .ui import KumaContainer, KumaLayoutView

if TYPE_CHECKING:
    from asqlite import Pool

__all__ = ("ErrorReporter",)

LOGGER: logging.Logger = logging.getLogger(__name__)

ERRORS_SETUP_SQL = """
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY,
    hash TEXT UNIQUE NOT NULL,
    traceback TEXT NOT NULL,
    error_type TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    first_seen TIMESTAMP NOT NULL,
    last_seen TIMESTAMP NOT NULL
)
"""

OCCURRENCES_SETUP_SQL = """
CREATE TABLE IF NOT EXISTS error_occurrences (
    id INTEGER PRIMARY KEY,
    error_id INTEGER NOT NULL REFERENCES errors(id) ON DELETE CASCADE,
    timestamp TIMESTAMP NOT NULL,
    command_name TEXT NOT NULL,
    command_type TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    user_name TEXT NOT NULL,
    guild_id INTEGER,
    guild_name TEXT,
    channel_id INTEGER,
    channel_name TEXT
)
"""


class ErrorReportContainer(KumaContainer):
    """The CV2 container we DM the owner when a command raises.

    :meth:`ErrorReporter.report` wraps it in a :class:`KumaLayoutView`. That view has no cog and
    nothing interactive on it, so :meth:`~KumaLayoutView.interaction_check` never gets hit.

    """

    def __init__(
        self,
        *,
        command_name: str,
        command_type: str,
        user_name: str,
        user_id: int,
        guild_name: Optional[str],
        guild_id: Optional[int],
        channel_name: Optional[str],
        channel_id: Optional[int],
        traceback_text: str,
        error_count: int,
        first_seen: datetime.datetime,
        occurred_at: datetime.datetime,
    ) -> None:
        super().__init__(accent_colour=ErrorReporter._error_colour)  # noqa: SLF001

        # Header, with the kuma_sad thumbnail if we have a url for it.
        header: str = "## ⚠ Command Error"
        kuma_url: Optional[str] = KumaEmojiTable.to_cdn_url("kuma_sad")
        if kuma_url is not None:
            self.add_item(discord.ui.Section(header, accessory=discord.ui.Thumbnail(media=kuma_url)))
        else:
            self.add_item(discord.ui.TextDisplay(header))
        self.add_separator(large=True)

        # Escape names so a backtick doesn't break the inline code around the IDs.
        escape = discord.utils.escape_markdown
        self.add_item(discord.ui.TextDisplay(f"**Command** · `{command_name}` · {command_type}"))
        self.add_item(discord.ui.TextDisplay(f"**Author** · {escape(user_name)} (`{user_id}`)"))

        if guild_name is not None and channel_name is not None:
            location: str = f"**Location** · #{escape(channel_name)} (`{channel_id}`) · {escape(guild_name)} (`{guild_id}`)"
        elif channel_name is not None:
            location = f"**Location** · #{escape(channel_name)} (`{channel_id}`) · DMs"
        else:
            location = "**Location** · Unknown"
        self.add_item(discord.ui.TextDisplay(location))
        self.add_separator()

        # The traceback, cut down to our display budget.
        display_limit: int = ErrorReporter._traceback_display_limit  # noqa: SLF001
        display: str = traceback_text[:display_limit]
        block: str = f"```py\n{display}\n```"
        if len(traceback_text) > display_limit:
            over: int = len(traceback_text) - display_limit
            block += f"\n-# …{over:,} more characters; full traceback attached."
        self.add_item(discord.ui.TextDisplay(block))

        # Footer; the timestamp, plus how many times we have seen this one.
        ts: str = f"<t:{int(occurred_at.timestamp())}:F>"
        if error_count > 1:
            first: str = f"<t:{int(first_seen.timestamp())}:D>"
            footer: str = f"-# {ts} · Seen {error_count}× since {first}"
        else:
            footer = f"-# {ts}"
        self.add_item(discord.ui.TextDisplay(footer))


class ErrorReporter:
    """Records command errors to SQLite and DMs the owner a CV2 report.

    Intended to live on the bot instance as ``bot.error_reporter``.

    Parameters
    ----------
    pool : :class:`asqlite.Pool`
        The shared database pool.

    """

    # Display constants for the error report container.
    _error_colour: ClassVar[discord.Color] = discord.Color(0xA32952)
    _report_reserve: ClassVar[int] = 800
    _view_budget: ClassVar[int] = 4000
    _traceback_display_limit: ClassVar[int] = _view_budget - _report_reserve

    __slots__ = ("_pool",)

    def __init__(self, pool: Pool) -> None:
        self._pool: Pool = pool

    async def setup(self, *, prune_days: int = 7) -> None:
        """One-call startup; creates the tables and prunes stale occurrences.

        Called from :meth:`KumaKuma.setup_hook` so the bot file doesn't have to know about the
        individual table and cleanup steps.

        Parameters
        ----------
        prune_days : :class:`int`, optional
            Occurrence rows older than this many days get deleted, by default `7`.

        """
        await self._setup_tables()
        await self.cleanup_occurrences(days=prune_days)

    async def _setup_tables(self) -> None:
        """Create the error tables if they don't exist yet."""
        async with self._pool.acquire() as conn:
            await conn.execute(ERRORS_SETUP_SQL)
            await conn.execute(OCCURRENCES_SETUP_SQL)

    async def cleanup_occurrences(self, *, days: int = 7) -> int:
        """Delete occurrence rows older than *days*; returns how many we pruned.

        We leave the `errors` table alone - its `count` and `first_seen` are lifetime stats.

        Parameters
        ----------
        days : :class:`int`, optional
            Occurrence rows older than this many days get deleted, by default `7`.

        Returns
        -------
        :class:`int`
            The number of pruned rows.

        """
        cutoff: str = (datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(days=days)).isoformat()
        async with self._pool.acquire() as conn:
            cursor = await conn.execute("""DELETE FROM error_occurrences WHERE timestamp < ?""", cutoff)
            removed: int = cursor.get_cursor().rowcount

        if removed > 0:
            LOGGER.info(
                "<%s.%s> | Pruned old error occurrences | Removed: %s | Older than (days): %s",
                __class__.__name__,
                "cleanup_occurrences",
                removed,
                days,
            )
        return removed

    async def report(
        self,
        *,
        owner: discord.User,
        error: BaseException,
        command: str,
        command_type: str,
        user: Union[discord.User, discord.Member],
        guild: Optional[discord.Guild] = None,
        channel: Any = None,
    ) -> None:
        """Record an error to the database and DM the owner a CV2 report.

        Anything that goes wrong in here gets logged and swallowed; reporting an error must never
        be the thing that crashes the error handler.

        Parameters
        ----------
        owner : :class:`discord.User`
            The bot owner to DM.
        error : :class:`BaseException`
            The exception that was raised.
        command : :class:`str`
            The command name.
        command_type : :class:`str`
            `"prefix"` or `"app"`.
        user : :class:`Union[discord.User, discord.Member]`
            Who triggered the command.
        guild : :class:`Optional[discord.Guild]`, optional
            The guild, if any.
        channel : :class:`Any`, optional
            The channel the command was invoked in, if resolvable.

        """
        now: datetime.datetime = datetime.datetime.now(tz=datetime.UTC)
        trace: list[str] = tb_module.format_exception(type(error), error, error.__traceback__)
        traceback_text: str = "".join(trace)

        guild_id: Optional[int] = guild.id if guild is not None else None
        guild_name: Optional[str] = guild.name if guild is not None else None
        channel_id: Optional[int] = getattr(channel, "id", None)
        channel_name: Optional[str] = self._channel_name(channel)

        count: int = 1
        first_seen: datetime.datetime = now
        try:
            _, count, first_seen = await self._record_error(
                traceback_text=traceback_text,
                error_type=self._error_type_name(error),
                command_name=command,
                command_type=command_type,
                user_id=user.id,
                user_name=str(user),
                guild_id=guild_id,
                guild_name=guild_name,
                channel_id=channel_id,
                channel_name=channel_name,
            )
        except Exception:
            LOGGER.exception("<%s.%s> | Could not record an error to the database:", __class__.__name__, "report")

        container: ErrorReportContainer = ErrorReportContainer(
            command_name=command,
            command_type=command_type,
            user_name=str(user),
            user_id=user.id,
            guild_name=guild_name,
            guild_id=guild_id,
            channel_name=channel_name,
            channel_id=channel_id,
            traceback_text=traceback_text,
            error_count=count,
            first_seen=first_seen,
            occurred_at=now,
        )
        view: KumaLayoutView = await KumaLayoutView(owner=owner, timeout=None).add_containers(container)

        send_kwargs: dict[str, Any] = {"view": view, "silent": True}
        if len(traceback_text) > self._traceback_display_limit:
            send_kwargs["file"] = discord.File(fp=BytesIO(traceback_text.encode()), filename="traceback.py")

        try:
            await owner.send(**send_kwargs)
        except discord.HTTPException:
            LOGGER.exception("<%s.%s> | Could not DM the owner an error report:", __class__.__name__, "report")

    async def _record_error(
        self,
        *,
        traceback_text: str,
        error_type: str,
        command_name: str,
        command_type: str,
        user_id: int,
        user_name: str,
        guild_id: Optional[int],
        guild_name: Optional[str],
        channel_id: Optional[int],
        channel_name: Optional[str],
    ) -> tuple[int, int, datetime.datetime]:
        """Insert the error and its occurrence; returns `(error_id, count, first_seen)`."""
        now: str = datetime.datetime.now(tz=datetime.UTC).isoformat()
        tb_hash: str = sha256(traceback_text.encode()).hexdigest()

        async with self._pool.acquire() as conn:
            row = await conn.fetchone(
                """INSERT INTO errors (hash, traceback, error_type, count, first_seen, last_seen)
                   VALUES (?, ?, ?, 1, ?, ?)
                   ON CONFLICT(hash) DO UPDATE
                       SET count = count + 1,
                           last_seen = excluded.last_seen
                   RETURNING id, count, first_seen""",
                tb_hash,
                traceback_text,
                error_type,
                now,
                now,
            )
            error_id: int = row["id"]
            count: int = row["count"]
            first_seen: datetime.datetime = datetime.datetime.fromisoformat(row["first_seen"])

            await conn.execute(
                """INSERT INTO error_occurrences
                   (error_id, timestamp, command_name, command_type, user_id, user_name,
                    guild_id, guild_name, channel_id, channel_name)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                error_id,
                now,
                command_name,
                command_type,
                user_id,
                user_name,
                guild_id,
                guild_name,
                channel_id,
                channel_name,
            )

        return error_id, count, first_seen

    @staticmethod
    def _error_type_name(error: BaseException) -> str:
        """Get the most specific exception name, unwrapping discord.py's wrapper if there is one."""
        original: Optional[BaseException] = getattr(error, "original", None)
        return type(original).__name__ if original is not None else type(error).__name__

    @staticmethod
    def _channel_name(channel: Any) -> Optional[str]:
        """Get a channel name, defensively - `channel` can be almost anything."""
        if channel is None:
            return None
        if isinstance(channel, (discord.DMChannel, discord.PartialMessageable)):
            return "DMs"
        return getattr(channel, "name", None)
