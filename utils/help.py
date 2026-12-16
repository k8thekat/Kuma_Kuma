"""Copyright (C) 2021-2025 Katelynn Cadwallader.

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
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Optional, Union

import discord
from discord import app_commands
from discord.ext import commands

from .codeblocks import AnsiFore, AnsiStyle, CodeFormat, ansi, code_block
from .cog import KumaEmojiTable, KumaResources, UnicodeTable

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

__all__ = ("HelpEntry", "HelpSection", "KumaHelpCommand")

LOGGER: logging.Logger = logging.getLogger(__name__)

# Inactivity timeout for a help panel, in seconds.
HELP_TIMEOUT: float = 180.0
# The line a timed out panel ends with, in place of its controls.
EXPIRED_LINE: str = f"-# This panel has timed out. Ask me again for a fresh one. {KumaEmojiTable.kuma_shrug}"
# Commands listed per cog before the rest are summed up as a count.
ENTRIES_PER_SECTION: int = 12
# Discord allows 25 options on a select, so any cog past that can't be picked.
MAX_SELECT_OPTIONS: int = 25

# Attachment filenames the panel's media items point at, named the same as `/about` uses.
BANNER_NAME: str = "banner.png"
THUMBNAIL_NAME: str = "thumbnail.png"
# Attachment name -> the KumaResources attribute it is uploaded from.
_MEDIA_SOURCES: dict[str, str] = {BANNER_NAME: "banner", THUMBNAIL_NAME: "sticker2"}

# Section name for right-click actions, they are commands but you can't type them.
CONTEXT_SECTION: str = "Context Menus"
# What each context menu type is attached to, for its one line summary.
_CONTEXT_TARGETS: dict[discord.AppCommandType, str] = {
    discord.AppCommandType.message: f"Right-click a message {UnicodeTable.right_arrow} Apps",
    discord.AppCommandType.user: f"Right-click a user {UnicodeTable.right_arrow} Apps",
}
# What `_requirement` returns for an owner gated command, it already reads as a whole phrase.
OWNER_ONLY: str = "Owner only"


# region --- Helpers ---
def _permission_label(names: Iterable[str]) -> str:
    # Word them the way Discord's UI does, eg. "manage_messages" becomes "Manage Messages"
    return ", ".join(name.replace("_", " ").title() for name in sorted(names))


def _requirement(command: Any) -> str:
    """Get what a command demands of its caller, for the panel to show.

    Application commands and the app half of a hybrid declare `default_permissions`, so that is read directly.
    A prefix command only has the closure `commands.has_permissions()` builds, so we unwrap its predicate instead.

    .. warning::
        Reading a closure reaches into discord.py's internals, and a rewrite of those decorators would quietly
        return an empty string. Failures are suppressed, because a missing label is cosmetic and a crashing help
        command is not.

    Parameters
    ----------
    command : :class:`Any`
        The prefix, hybrid, application or context menu command to inspect.

    Returns
    -------
    :class:`str`
        The permissions the command needs, eg. "Manage Messages", or :data:`OWNER_ONLY`.
        - An empty string when the command has no requirement we can read.

    """
    app_command: Any = getattr(command, "app_command", None)
    permissions: Optional[discord.Permissions] = getattr(command, "default_permissions", None) or getattr(
        app_command, "default_permissions", None
    )
    if permissions is not None:
        return _permission_label(name for name, value in permissions if value)

    for check in getattr(command, "checks", ()):
        factory: str = getattr(check, "__qualname__", "").split(".")[0]
        if factory == "is_owner":
            return OWNER_ONLY

        if factory in {"has_permissions", "has_guild_permissions"}:
            # The decorator's closure holds the permissions it was given as `perms`
            try:
                position: int = check.__code__.co_freevars.index("perms")
                wanted: dict[str, bool] = check.__closure__[position].cell_contents
            except Exception as e:  # noqa: BLE001
                LOGGER.debug(
                    "<%s.%s> | Unable to read the check permissions | Command: %s | Error: %s", __name__, "_requirement", command, e
                )
                continue

            if wanted:
                return _permission_label(name for name, value in wanted.items() if value)
    return ""


def _plural(count: int, noun: str, suffix: str = "s") -> str:
    return f"{count} {noun}{'' if count == 1 else suffix}"


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


# endregion


# region --- Media ---
def help_files(names: Iterable[str]) -> list[discord.File]:
    """Build fresh attachments for a help panel.

    A :class:`discord.File` is used up when it is sent, so every message gets newly built files.
    Only what the panel references is uploaded. A Components V2 message carries an attachment without showing it,
    so an unreferenced file would be uploaded for no reason.

    Parameters
    ----------
    names : :class:`Iterable[str]`
        The attachment filenames to build, keys of :data:`_MEDIA_SOURCES`.

    Returns
    -------
    :class:`list[discord.File]`
        One file per requested name.

    """
    resources: KumaResources = KumaResources()
    return [discord.File(getattr(resources, _MEDIA_SOURCES[name]), filename=name) for name in names]


@dataclass(slots=True, frozen=True)
class PanelMedia:
    """The URLs a panel's banner and thumbnail load from, for one message.

    An `attachment://` URL only resolves against files uploaded in the same request.
    An edit that keeps the message's attachments uploads nothing, so Discord rejects the whole payload with
    `50035 ... The referenced attachment was not found`. An image already on the message is pointed at by its CDN URL instead.

    """

    banner: str
    "The URL of the banner image on the overview."
    thumbnail: str
    "The URL of the bear thumbnail beside every panel's header."


# Media for a message that uploads its images alongside the components.
UPLOADED_MEDIA: PanelMedia = PanelMedia(banner=f"attachment://{BANNER_NAME}", thumbnail=f"attachment://{THUMBNAIL_NAME}")


def media_from(message: Optional[discord.Message], *, needed: Iterable[str]) -> Optional[PanelMedia]:
    """Get CDN backed media for `message`, or None if the message lacks an attachment in `needed`.

    Parameters
    ----------
    message : :class:`Optional[discord.Message]`
        The message being edited.
    needed : :class:`Iterable[str]`
        The attachment names the replacement panel will reference.

    Returns
    -------
    :class:`Optional[PanelMedia]`
        The URLs to reuse, or None when the caller should upload the images again.

    """
    by_name: dict[str, str] = {attachment.filename: attachment.url for attachment in (message.attachments if message else [])}
    for name in needed:
        if name not in by_name:
            return None

    return PanelMedia(
        banner=by_name.get(BANNER_NAME, UPLOADED_MEDIA.banner),
        thumbnail=by_name.get(THUMBNAIL_NAME, UPLOADED_MEDIA.thumbnail),
    )


def edit_media(message: Optional[discord.Message], *, needed: tuple[str, ...]) -> tuple[PanelMedia, list[Any]]:
    """Get the media and attachments for an edit that replaces the panel on `message`.

    Reuses the images already on the message when it has every one in `needed`, otherwise uploads them again.

    Parameters
    ----------
    message : :class:`Optional[discord.Message]`
        The message being edited.
    needed : :class:`tuple[str, ...]`
        The attachment names the replacement panel will reference.

    Returns
    -------
    :class:`tuple[PanelMedia, list[Any]]`
        The media for the replacement panel, and the `attachments` to pass to the edit.

    """
    media: Optional[PanelMedia] = media_from(message, needed=needed)
    if media is None or message is None:
        return UPLOADED_MEDIA, list(help_files(needed))

    keep: dict[str, discord.Attachment] = {attachment.filename: attachment for attachment in message.attachments}
    return media, [keep[name] for name in needed]


# endregion


# region --- Data models ---
@dataclass(slots=True)
class HelpEntry:
    """One command, flattened into the fields the panel renders."""

    name: str
    params: str
    summary: str
    aliases: tuple[str, ...] = ()
    slash: bool = False
    "If the command is a slash command, shown as `/name`, or not."
    requires: str = ""
    "What the caller needs, eg. `Manage Messages` or `Owner only`. Shown on the panel, never used to filter."
    subcommands: tuple[str, ...] = ()
    "The names of a group's subcommands the invoker can run, empty for a plain command."


@dataclass(slots=True)
class HelpSection:
    """One cog and the commands the invoker is allowed to run."""

    name: str
    description: str
    entries: list[HelpEntry] = field(default_factory=list)

    @property
    def key(self) -> str:
        """The section's select option value, its name lowercased."""
        return self.name.lower()


# endregion


# region --- Panels ---
class HelpCloseButton(discord.ui.Button[discord.ui.LayoutView]):
    """Button that deletes the help panel it sits under."""

    def __init__(self) -> None:
        super().__init__(label="Close", style=discord.ButtonStyle.danger)

    async def callback(self, interaction: discord.Interaction) -> None:
        """Delete the panel's message. The panel's `interaction_check` already turned away anyone but the asker."""
        await interaction.response.defer()
        try:
            await interaction.delete_original_response()
        except discord.HTTPException as e:
            LOGGER.warning("<%s.%s> | Failed to delete the help panel. | Error: %s", __class__.__name__, "callback", e)
            return

        if self.view is not None:
            self.view.stop()


class HelpSelect(discord.ui.Select["KumaHelpPanel"]):
    """Select for jumping between cogs without running `help` again."""

    def __init__(self, *, sections: Sequence[HelpSection], selected: Optional[str] = None) -> None:
        options: list[discord.SelectOption] = [
            discord.SelectOption(
                label=_truncate(section.name, 100),
                value=section.key,
                description=_truncate(section.description, 100) or None,
                default=section.key == selected,
            )
            for section in sections[:MAX_SELECT_OPTIONS]
        ]
        super().__init__(placeholder="Which drawer shall we open?", options=options, min_values=1, max_values=1)

    async def callback(self, interaction: discord.Interaction) -> None:
        """Re-render the panel in place, focused on the chosen cog."""
        view: Optional[KumaHelpPanel] = self.view
        if view is None:
            return

        await view.rerender(interaction=interaction, selected=self.values[0])


class HelpHomeButton(discord.ui.Button["KumaHelpPanel"]):
    """Button that takes a focused panel back to the overview."""

    def __init__(self) -> None:
        super().__init__(label="Overview", style=discord.ButtonStyle.secondary)

    async def callback(self, interaction: discord.Interaction) -> None:
        """Re-render the panel with no cog selected."""
        view: Optional[KumaHelpPanel] = self.view
        if view is None:
            return

        await view.rerender(interaction=interaction, selected=None)


class KumaHelpPanel(discord.ui.LayoutView):
    """The panel `help` sends, either the overview or opened on one cog.

    The panel renders from a snapshot of :class:`HelpSection` taken when the command ran.
    Paging between cogs never runs command checks again or touches the bot.

    .. warning::
        A Components V2 message can't carry `content` or `embeds`, but it can carry attachments, which is how the
        banner and thumbnail get here. The first send and a later edit reference them differently, see
        :class:`PanelMedia` and :meth:`rerender`.

    """

    def __init__(
        self,
        *,
        sections: Sequence[HelpSection],
        user_id: int,
        prefixes: Sequence[str],
        selected: Optional[str] = None,
        media: PanelMedia = UPLOADED_MEDIA,
        expired: bool = False,
    ) -> None:
        super().__init__(timeout=HELP_TIMEOUT)
        self.sections: Sequence[HelpSection] = sections
        self.user_id: int = user_id
        self.prefixes: Sequence[str] = prefixes
        self.selected: Optional[str] = selected
        self.media: PanelMedia = media
        # The message the panel is on, set after it is sent so `on_timeout` can edit it
        self.message: Optional[discord.Message] = None

        # The section the panel is opened on, None for the overview
        self.focus: Optional[HelpSection] = None
        for section in sections:
            if section.key == selected:
                self.focus = section
                break

        # Only the overview shows the banner, so a focused panel doesn't upload it
        self.media_names: tuple[str, ...] = (THUMBNAIL_NAME,) if self.focus is not None else (BANNER_NAME, THUMBNAIL_NAME)

        container: discord.ui.Container = discord.ui.Container(accent_colour=discord.Color.og_blurple())
        if self.focus is None:
            self._build_home(container)
        else:
            self._build_section(container, self.focus)

        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(f"-# {self._summary()}"))
        # The banner closes the overview like `/about` does with `set_image`. A focused list keeps that room for commands
        if self.focus is None:
            container.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(self.media.banner)))
        # A timed out panel no longer answers its controls, so it drops them and says why
        if expired:
            container.add_item(discord.ui.TextDisplay(EXPIRED_LINE))
            self.add_item(container)
            return

        self.add_item(container)

        # Navigation goes outside the container, it acts on the panel instead of being part of it
        if sections:
            self.add_item(discord.ui.ActionRow(HelpSelect(sections=sections, selected=selected)))
        buttons: discord.ui.ActionRow[KumaHelpPanel] = discord.ui.ActionRow()
        if self.focus is not None:
            buttons.add_item(HelpHomeButton())
        buttons.add_item(HelpCloseButton())
        self.add_item(buttons)

    def _header(self, *, title: str, blurb: str) -> discord.ui.Section:
        return discord.ui.Section(
            f"## {title}",
            f"-# {blurb}",
            accessory=discord.ui.Thumbnail(media=self.media.thumbnail),
        )

    def _build_home(self, container: discord.ui.Container) -> None:
        container.add_item(
            self._header(title="Kuma Kuma Bear", blurb="Pick a drawer below to see what is in it, or ask about one command directly."),
        )
        container.add_item(discord.ui.TextDisplay(f"-# {self._prefix_line()}"))
        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))

        sections_text: str = "\n".join(
            f"**{section.name}** {UnicodeTable.middle_dot} {len(section.entries)}\n-# {section.description}" for section in self.sections
        )
        if not sections_text:
            sections_text = f"-# Nothing here you can run right now. {KumaEmojiTable.kuma_shrug}"
        container.add_item(discord.ui.TextDisplay(sections_text))

    def _build_section(self, container: discord.ui.Container, section: HelpSection) -> None:
        container.add_item(self._header(title=section.name, blurb=section.description))
        container.add_item(discord.ui.Separator(spacing=discord.SeparatorSpacing.large))

        window: list[HelpEntry] = section.entries[:ENTRIES_PER_SECTION]
        lines: list[str] = []
        for entry in window:
            label: str = f"/{entry.name}" if entry.slash else entry.name
            params: str = f" `{entry.params}`" if entry.params else ""
            # Aliases go on the summary line, `-#` is only subtext at the start of a line
            names: str = ", ".join(f"`{name}`" for name in entry.aliases)
            alias: str = f" {UnicodeTable.middle_dot} {_plural(len(entry.aliases), 'alias', 'es')}: {names}" if entry.aliases else ""

            # Shown but never used to filter, so a moderator can still see a command exists and why they can't run it
            needs: str = ""
            if entry.requires:
                # "needs Owner only" doesn't read right, that label is already a phrase
                needs = (
                    f" {UnicodeTable.middle_dot} **{entry.requires}**"
                    if entry.requires == OWNER_ONLY
                    else f" {UnicodeTable.middle_dot} needs **{entry.requires}**"
                )
            # A group's subcommands get their own line, so `reminder list` shows up without crowding the drawer
            subcommands: str = ""
            if entry.subcommands:
                subcommands = f"\n-# Subcommands: {', '.join(f'`{name}`' for name in entry.subcommands)}"
            lines.append(f"**{label}**{params}\n-# {entry.summary}{alias}{needs}{subcommands}")

        if remaining := len(section.entries) - len(window):
            lines.append(f"-# ...and {remaining} more. Ask about one by name for the details.")

        container.add_item(
            discord.ui.TextDisplay("\n".join(lines) or f"-# This drawer is empty. {KumaEmojiTable.kuma_shrug}"),
        )

    def _prefix_line(self) -> str:
        listed: str = " ".join(f"`{prefix.strip()}`" for prefix in self.prefixes)
        # `_get_prefix` wraps the guild's prefixes in `when_mentioned_or`, so a mention works even with no text prefix set
        return f"Prefix: {listed} {UnicodeTable.middle_dot} or just mention me" if listed else "Mention me to run a command."

    def _summary(self) -> str:
        if self.focus is not None:
            # Context menus have no name you can type, so `help <command>` would be a dead end there
            if self.focus.name == CONTEXT_SECTION:
                return f"{_plural(len(self.focus.entries), 'action')} {UnicodeTable.middle_dot} found under Apps on the right-click menu"
            return (
                f"{_plural(len(self.focus.entries), 'command')} in {self.focus.name} {UnicodeTable.middle_dot} `help <command>` for detail"
            )

        total: int = sum(len(section.entries) for section in self.sections)
        hidden: str = ""
        if len(self.sections) > MAX_SELECT_OPTIONS:
            hidden = f" {UnicodeTable.middle_dot} {_plural(len(self.sections) - MAX_SELECT_OPTIONS, 'cog')} not listed"
        return f"{_plural(total, 'command')} {UnicodeTable.middle_dot} {_plural(len(self.sections), 'cog')}{hidden}"

    async def rerender(self, *, interaction: discord.Interaction, selected: Optional[str]) -> None:
        """Replace the panel in place, reusing the images already on the message.

        The replacement points at the images' CDN URLs instead of uploading them again.
        If the message is missing an image the new panel needs, eg. going back to the overview after the banner
        was dropped, the images are uploaded again.

        Parameters
        ----------
        interaction : :class:`discord.Interaction`
            The select or button press asking for the new panel.
        selected : :class:`Optional[str]`
            The :attr:`HelpSection.key` to open, or None for the overview.

        """
        needed: tuple[str, ...] = (THUMBNAIL_NAME,) if selected else (BANNER_NAME, THUMBNAIL_NAME)
        media, attachments = edit_media(interaction.message, needed=needed)

        panel = KumaHelpPanel(
            sections=self.sections,
            user_id=self.user_id,
            prefixes=self.prefixes,
            selected=selected,
            media=media,
        )
        await interaction.response.edit_message(view=panel, attachments=attachments)
        panel.message = interaction.message
        # The new panel owns the message now. Left running, this panel's timer would expire the new one early
        self.stop()

    async def on_timeout(self) -> None:
        """Swap the panel for a copy without its controls, so a later click doesn't fail with no reply."""
        if self.message is None:
            return

        media, attachments = edit_media(self.message, needed=self.media_names)
        expired = KumaHelpPanel(
            sections=self.sections,
            user_id=self.user_id,
            prefixes=self.prefixes,
            selected=self.selected,
            media=media,
            expired=True,
        )
        try:
            await self.message.edit(view=expired, attachments=attachments)
        except discord.HTTPException as e:
            LOGGER.warning("<%s.%s> | Failed to expire the help panel. | Error: %s", __class__.__name__, "on_timeout", e)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Reject anyone but the person who asked for help."""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                content=f"That panel isn't yours! Ask me for your own. {KumaEmojiTable.kuma_shrug}",
                ephemeral=True,
            )
            return False
        return True


class KumaCommandPanel(discord.ui.LayoutView):
    """Detail panel for a single command or group."""

    def __init__(
        self,
        *,
        command: commands.Command[Any, ..., Any],
        subcommands: Sequence[HelpEntry],
        user_id: int,
        media: PanelMedia = UPLOADED_MEDIA,
        expired: bool = False,
    ) -> None:
        super().__init__(timeout=HELP_TIMEOUT)
        self.command: commands.Command[Any, ..., Any] = command
        self.subcommands: Sequence[HelpEntry] = subcommands
        self.user_id: int = user_id
        self.media_names: tuple[str, ...] = (THUMBNAIL_NAME,)
        # The message the panel is on, set after it is sent so `on_timeout` can edit it
        self.message: Optional[discord.Message] = None

        container: discord.ui.Container = discord.ui.Container(accent_colour=discord.Color.og_blurple())
        container.add_item(
            discord.ui.Section(
                f"## {command.qualified_name}",
                f"-# {command.short_doc or 'No description given.'}",
                accessory=discord.ui.Thumbnail(media=media.thumbnail),
            ),
        )

        # We sent it, so the ESC bytes survive. The name reads cyan and the parameters gray, same as the console logger
        invocation: str = ansi(command.qualified_name, fore=AnsiFore.CYAN, style=AnsiStyle.BOLD)
        if command.signature:
            invocation += " " + ansi(command.signature, fore=AnsiFore.GRAY)
        container.add_item(discord.ui.TextDisplay(code_block(invocation, CodeFormat.ANSI)))

        # `short_doc` is the first line of `help` and already in the header, so we skip it here
        detail: str = "\n".join((command.help or "").splitlines()[1:]).strip()
        if detail:
            container.add_item(discord.ui.TextDisplay(f"> {detail}"))

        if command.aliases:
            container.add_item(
                discord.ui.TextDisplay(
                    f"-# {_plural(len(command.aliases), 'alias', 'es')}: {', '.join(f'`{alias}`' for alias in command.aliases)}",
                ),
            )

        if subcommands:
            container.add_item(discord.ui.Separator())
            container.add_item(
                discord.ui.TextDisplay(
                    "\n".join(
                        f"**{'/' if entry.slash else ''}{entry.name}**{f' `{entry.params}`' if entry.params else ''}\n-# {entry.summary}"
                        for entry in subcommands
                    ),
                ),
            )

        # A timed out panel no longer answers its Close button, so it drops it and says why
        if expired:
            container.add_item(discord.ui.TextDisplay(EXPIRED_LINE))
            self.add_item(container)
            return

        self.add_item(container)
        self.add_item(discord.ui.ActionRow(HelpCloseButton()))

    async def on_timeout(self) -> None:
        """Swap the panel for a copy without its Close button, so a later click doesn't fail with no reply."""
        if self.message is None:
            return

        media, attachments = edit_media(self.message, needed=self.media_names)
        expired = KumaCommandPanel(
            command=self.command,
            subcommands=self.subcommands,
            user_id=self.user_id,
            media=media,
            expired=True,
        )
        try:
            await self.message.edit(view=expired, attachments=attachments)
        except discord.HTTPException as e:
            LOGGER.warning("<%s.%s> | Failed to expire the command panel. | Error: %s", __class__.__name__, "on_timeout", e)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Reject anyone but the person who asked for help."""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message(
                content=f"That panel isn't yours! Ask me for your own. {KumaEmojiTable.kuma_shrug}",
                ephemeral=True,
            )
            return False
        return True


# endregion


# region --- Help command ---
class KumaHelpCommand(commands.HelpCommand):
    """A Components V2 help command for Kuma Kuma Bear.

    Replaces discord.py's `DefaultHelpCommand`, which pages through plain code blocks.
    Every response is a `LayoutView`, so nothing carries `content` or `embeds`.

    """

    def __init__(self, **options: Any) -> None:
        if options.get("command_attrs") is None:
            options["command_attrs"] = {
                "help": "Shows what Kuma Kuma Bear can do.",
                "aliases": ["commands", "h"],
                # Keeps `help` out of its own listing, anyone reading the panel already found it. `help help` still works
                "hidden": True,
            }
        super().__init__(**options)

    async def resolve_prefixes(self) -> list[str]:
        """Get the guild's text prefixes, with the mention prefixes removed.

        `_get_prefix` wraps the guild's prefixes in `when_mentioned_or`, so the list includes the bot's mention forms.
        Those are dropped, because they render as a raw `<@id>` in a code span. The panel says "or just mention me" instead.

        Returns
        -------
        :class:`list[str]`
            The text prefixes, deduplicated, in the order `_get_prefix` gave them.
            - Empty when the guild has set no text prefixes or the lookup failed, and the panel then says to mention the bot.

        """
        try:
            resolved: Union[list[str], str] = await self.context.bot.get_prefix(self.context.message)
        except Exception as e:
            LOGGER.exception(
                "<%s.%s> | Failed to resolve prefixes | Guild ID: %s",
                __class__.__name__,
                "resolve_prefixes",
                getattr(self.context.guild, "id", None),
                exc_info=e,
            )
            return []

        candidates: list[str] = [resolved] if isinstance(resolved, str) else list(resolved)
        prefixes: list[str] = []
        for candidate in candidates:
            # Skip the mention forms and any duplicates
            if candidate and not candidate.startswith("<@") and candidate not in prefixes:
                prefixes.append(candidate)
        return prefixes

    async def _send(self, view: Union[KumaHelpPanel, KumaCommandPanel]) -> None:
        # Nobody needs a ping for a help panel they just asked for
        view.message = await self.get_destination().send(
            view=view,
            files=help_files(view.media_names),
            allowed_mentions=discord.AllowedMentions.none(),
            silent=True,
        )

    def _entry(self, command: commands.Command[Any, ..., Any]) -> HelpEntry:
        return HelpEntry(
            name=command.qualified_name,
            params=command.signature,
            summary=_truncate(command.short_doc or "No description given.", 120),
            aliases=tuple(command.aliases),
            requires=_requirement(command),
        )

    def _app_entry(self, command: app_commands.Command[Any, ..., Any]) -> HelpEntry:
        params: str = " ".join(
            f"<{parameter.display_name}>" if parameter.required else f"[{parameter.display_name}]" for parameter in command.parameters
        )
        return HelpEntry(
            name=command.qualified_name,
            params=params,
            summary=_truncate(command.description or "No description given.", 120),
            slash=True,
            requires=_requirement(command),
        )

    def _app_entries(self, cog: Optional[commands.Cog]) -> list[HelpEntry]:
        """Flatten a cog's application commands, walking groups for their subcommands.

        `HelpCommand` only sees `cog.get_commands()`, which holds prefix and hybrid commands.
        A cog with only `app_commands`, such as one built on an `app_commands.Group`, would be missing from the panel without this.
        Hybrids aren't counted twice, because `get_app_commands()` leaves them out.

        """
        if cog is None:
            return []

        entries: list[HelpEntry] = []
        for command in cog.get_app_commands():
            if isinstance(command, app_commands.Group):
                entries.extend(self._app_entry(child) for child in command.walk_commands() if isinstance(child, app_commands.Command))
            elif isinstance(command, app_commands.Command):
                entries.append(self._app_entry(command))
        return entries

    def _context_section(self) -> Optional[HelpSection]:
        """Collect the right-click actions into a section, or None when no context menus are registered.

        A cog registers its context menus straight onto the tree in `__init__`, so no cog owns them and `get_bot_mapping`
        never sees them. They also have no name to type, so they get a section instead of being mixed into the cogs.

        """
        tree: app_commands.CommandTree[Any] = self.context.bot.tree
        found: list[app_commands.ContextMenu] = []
        for scope in (None, self.context.guild):
            for command in tree.get_commands(guild=scope):
                if isinstance(command, app_commands.ContextMenu) and command not in found:
                    found.append(command)

        if not found:
            return None

        entries: list[HelpEntry] = [
            HelpEntry(
                name=menu.name,
                params="",
                summary=_CONTEXT_TARGETS.get(menu.type, f"Right-click {UnicodeTable.right_arrow} Apps"),
                requires=_requirement(menu),
            )
            for menu in sorted(found, key=lambda menu: menu.name.lower())
        ]
        return HelpSection(
            name=CONTEXT_SECTION,
            description="Right-click actions, run from the Apps menu rather than typed.",
            entries=entries,
        )

    async def _sections(
        self,
        mapping: Mapping[Optional[commands.Cog], list[commands.Command[Any, ..., Any]]],
    ) -> list[HelpSection]:
        """Build the panel snapshot, dropping every command the invoker can't run."""
        sections: list[HelpSection] = []
        for cog, cog_commands in mapping.items():
            usable: list[commands.Command[Any, ..., Any]] = await self.filter_commands(cog_commands, sort=True)
            entries: list[HelpEntry] = []
            for command in usable:
                entry: HelpEntry = self._entry(command)
                # Only the group itself is in the mapping, so its subcommands would never show in the drawer
                if isinstance(command, commands.Group):
                    children: list[commands.Command[Any, ..., Any]] = await self.filter_commands(command.commands, sort=True)
                    entry.subcommands = tuple(child.name for child in children)
                entries.append(entry)

            entries.extend(self._app_entries(cog))
            if not entries:
                continue

            entries.sort(key=lambda entry: entry.name.lower())
            description: str = (cog.description or "").split("\n")[0] if cog else "Bits that belong nowhere else."
            sections.append(
                HelpSection(
                    name=cog.qualified_name if cog else "Odds and Ends",
                    description=_truncate(description, 90),
                    entries=entries,
                ),
            )

        sections.sort(key=lambda section: section.name.lower())
        context: Optional[HelpSection] = self._context_section()
        if context is not None:
            sections.append(context)

        return sections

    async def send_bot_help(
        self,
        mapping: Mapping[Optional[commands.Cog], list[commands.Command[Any, ..., Any]]],
        /,
    ) -> None:
        """Render the overview panel."""
        sections: list[HelpSection] = await self._sections(mapping)
        await self._send(
            KumaHelpPanel(sections=sections, user_id=self.context.author.id, prefixes=await self.resolve_prefixes()),
        )

    async def send_cog_help(self, cog: commands.Cog, /) -> None:
        """Render the overview panel, opened on `cog`."""
        sections: list[HelpSection] = await self._sections(self.get_bot_mapping())
        await self._send(
            KumaHelpPanel(
                sections=sections,
                user_id=self.context.author.id,
                prefixes=await self.resolve_prefixes(),
                selected=cog.qualified_name.lower(),
            ),
        )

    async def send_command_help(self, command: commands.Command[Any, ..., Any], /) -> None:
        """Render a single command's detail."""
        await self._send(KumaCommandPanel(command=command, subcommands=(), user_id=self.context.author.id))

    async def send_group_help(self, group: commands.Group[Any, ..., Any], /) -> None:
        """Render a group's detail, listing the subcommands the invoker can run."""
        usable: list[commands.Command[Any, ..., Any]] = await self.filter_commands(group.commands, sort=True)
        await self._send(
            KumaCommandPanel(
                command=group,
                subcommands=[self._entry(command) for command in usable],
                user_id=self.context.author.id,
            ),
        )

    async def send_error_message(self, error: str, /) -> None:
        """Report an unknown command in Kuma's voice instead of a bare string."""
        await self.get_destination().send(
            content=f"{error} {KumaEmojiTable.kuma_hmm}",
            allowed_mentions=discord.AllowedMentions.none(),
            silent=True,
        )


# endregion
