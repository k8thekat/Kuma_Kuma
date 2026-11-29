# Kuma_Kuma

See the parent directory `CLAUDE.md` at `~/gitHub/CLAUDE.md` for the global project index and repo overview.

Use `KumaEmoji` styling when sending replies and errors.

## Code style

Derived from the existing source. `ruff` config lives in `pyproject.toml` - run `ruff check <files>` on anything
touched and leave it clean. Pre-existing errors in files you did not touch are not yours to fix
unless asked.

About half of today's source is Claude's, written in her voice. Measure her style at the AI-free pins, `0952c22` here and
`f5bef8f` for `extensions/` (`CODING_STYLE.md` §0), and never from the files as they are now.

### Typing

- **`Optional[X]`, never `X | None`.** `UP045` is disabled in `pyproject.toml` specifically to allow
  this. Likewise `Union[A, B]` rather than `A | B`.
- **Annotate locals**, not just signatures: `messages: list[discord.Message] = []`. This is pervasive,
  about 470 at the pins and 48% of her bot code's locals (`CODING_STYLE.md` §18).
- `ClassVar[...]` for mutable class attributes.
- `from __future__ import annotations` at the top of new modules.
- Runtime-only imports go under `if TYPE_CHECKING:`.

### Docstrings

numpydoc, with Sphinx roles on every type:

```python
def parse_log(self, entries: int = 15, *, colour: bool = False) -> str:
    """Read the tail of the current log file.

    Slices by *record*, not by line, so a traceback always arrives attached to the message that
    raised it.

    Parameters
    ----------
    entries : :class:`int`, optional
        How many of the most recent records to return, by default 15.
    colour : :class:`bool`, optional
        Re-apply :class:`KumaLogFormatter` colours, by default False.

    Returns
    -------
    :class:`str`
        The selected records, newline joined.

    Raises
    ------
    FileNotFoundError
        The current log file does not exist.

    """
```

- `:class:`X`` on every parameter and return type, `Optional[...]` included.
- **Space-colon-space separator: `name : type`, not `name: type`.** The space *before* the colon is
  required; it is the separator numpydoc's own format spec uses (`first : array_like`) and the one
  Pylance splits on. Written `entries: :class:`int``, Pylance mis-parses the type slot and renders a
  raw `%%REF` placeholder in the hover instead of a link (needs
  `python.analysis.supportRestructuredText`); `entries : :class:`int`` resolves cleanly.
- **`Raises` lists the exception bare**, no role: `FileNotFoundError`, not `:class:`FileNotFoundError``.
  That is what numpydoc specifies and Sphinx auto-links it. `:class:` roles belong on the
  `Parameters`/`Returns`/`Attributes` type lines only; if a `Raises` entry ever needs an explicit
  cross-reference role the correct one is `:exc:`, never `:class:` and never `:err:` (not a real role).
- `, optional` and `, by default X` on anything with a default.
- Blank line before the closing `"""`.
- `.. note::` and `.. warning::` for caveats worth interrupting the reader for.
- `D101` (public class) and `D107` (`__init__`) are disabled - a class docstring is still wanted when
  it has something non-obvious to say, but is not mandatory.

### Comments

Per `~/gitHub/CLAUDE.md` §3: comment a section when it needs a clearer explanation, or to say why it was
done that way when the code doesn't. The established habit here is a comment above a block explaining
the reasoning or the trap it avoids, not a running narration.

- **`# TODO(@k8thekat):` only for something she has to do,** or that only she can do. Any other TODO
  drops the tag: `# TODO:`. The detail goes on the line under the tag line.

- **Abbreviated names are fine for common short-lived locals** - `e` / `err` for exceptions,
  `res` for results, loop counters, and similar cases where meaning is obvious from context.
  Avoid them in parameters, class attributes, and longer-lived variables where the intent
  isn't immediately clear: `for attachment in ...`, not `for a in ...`.
- Line length is **140**.
- **No em dashes (`—`) anywhere; no ` -- ` asides.** k8thekat cannot type an em dash, so one in the
  source is proof the line was not hers - it is the single most reliable Claude tell. This is absolute
  and covers **comments, docstrings, and every string the bot sends** (replies, error notes,
  `app_commands` `describe`/`choices` text), not just prose comments. Where you would reach for one,
  use nothing, a single `-`, a comma, or split it into two sentences. Copied content (e.g. the
  `UnicodeTable`) is the only exemption.
- **Section markers use regions, not dashed banners.** A structural block gets a folding region,
  `# region --- Name ---` closed by `# endregion` (see the top of `extensions/sonarr_radarr.py`); a
  section inside a method body gets a plain informal comment, `# What this does.` on its own line. A
  `# -- Name ------` banner is a Claude tell; do not add them.
- Keep them **short**. Hers run one or two lines and stop; a comment that needs a paragraph is
  usually a `.. note::` on the docstring instead. Do not narrate the history of a bug in a comment;
  what it protects against is worth a clause, not a story. `CHANGELOG.md` is where the history goes.
- Sentence case, ordinary prose, and a conversational voice that talks as the bot or as her ("ignore
  ourselves and any other bot accounts", "we grab the parent from our cache").
- **Go easy on `;`.** She uses one in only 1-4% of comments, and hers sits where a comma would: after
  an opening clause ("If a partial match is found; we run"), before "otherwise" / "then", or after a short
  label ("Edge case; some gallery's apparently"). Claude's joins two full sentences, the second explaining
  the first ("Bypass the response cache; image blobs bloat the SQLite backend"), and that shape reads as
  Claude. Write it with "so" / "because" or as two short sentences. See `CODING_STYLE.md` §17.
- **Say what the code does, and leave out the option it didn't take.** She never writes "rather than" (0 in 2,508
  prose lines) or a ", not X" contrast (0), while Claude's `kuma_claude` has 135 and 31 in 3,457 lines.
  "Instead of" is fine for a plain swap, as she writes it ("Start at 1 instead of 0").

### Logging

`LOGGER.info("<%s.%s> | Message | Key: %s", __class__.__name__, "method_name", value)`

- Lazy `%s` formatting, never f-strings in a logging call (0 occurrences of the latter in the repo).
- The `<Class.method> | Thing | Key: value` shape is the house format.
- `__class__.__name__` is the usual form. It resolves inside a `@staticmethod` too, so a helper like
  `Preferences.migrate` still logs as `<Preferences.migrate>` without hardcoding a name.
- **`type(self).__name__` when the runtime class is the point.** This is case by case, not a ban.
  `__class__` is bound to the class the method is *written* in, so in anything shared by subclasses it
  only ever reports the base. Where disambiguating which class actually raised or failed is what makes
  the line useful, `type(self)` is the right call - `KumaCog.get_request` names the cog that lost the
  connection, and `KumaCog.__init__` keys its metrics by the subclass for the same reason. Say why in a
  comment when you reach for it.

### Discord

- Set `allowed_mentions` on important responses or long-timed responses where an accidental ping would
  be disruptive; not every send needs it. See `~/.claude/skills/discord-py/` for the behavioural traps.
- Components V2 (`LayoutView`) cannot carry `content` or `embeds`, but *can* carry attachments.
- `KumaEmojiTable` for emoji in text and replies, `KumaResources` for image paths. Unicode emoji and
  default Discord emoji (🔍, 🔄, 🗑️, ➕, etc.) are fine for button styling and visual markers where
  no kuma or unicode table entry fits the intent. `UnicodeTable` for structural characters (middle
  dot, star, arrows).
- **Markdown tables do not render in Discord.** `| a | b |` with a `|---|` rule arrives as literal
  pipes and dashes, separator row and all. This applies to every string the bot sends *and* to every
  reply written into a thread. Discord markdown is otherwise excellent, so use it:
    - Two columns, few rows: a bullet list, `- **Key:** value`. Keeps bold, `code`, links and emoji.
    - Three or more columns, or anything needing alignment: a fenced code block, space padded.
      Nothing inside a fence renders, so no links, emoji or mentions in one.
    - Rows that each need a link or an emoji: a `###` heading per row with `-#` subtext under it.
    - `UnicodeTable.middle_dot` is the separator that reads well inline; `|` reads as a broken
      table. Its glyph is `・` (U+30FB), not `·` (U+00B7). The table is the source of truth, so use
      the table entry even where older text or a doc shows a different character.

## Replying about code

Include the actual code in replies - the real diff or the real snippet, formatted as it lands in the
file, so the style can be checked at a glance rather than after the fact. Do not paraphrase a change
into prose when the code itself is the answer.

## Before reporting work as done

Every Claude_Tools hook and check passes first, and every WARN line gets read. Bring her anything that needs her.

Run `python3 ~/.claude/hooks/land_check.py <base>` from the repo root, or from `extensions/` for a cog change, since the
submodule keeps its own history. `dead-code` in its WARN lines comes from vulture, with the `[tool.vulture]` table in
`pyproject.toml`. A command, listener or override that discord.py or a base class calls by itself goes in that table.

Her lines change only when the batch needs them to (`CODING_STYLE.md` §14, "Her lines in general"). land_check's
`her-line` WARN lists any line of hers the batch rewrote without changing what it does, eg. `if self.recent_edit:` to
`is True`, or a reason added to the end of her comment. Put it back, or list it under "Noticed in your code" in the
report. `voice_pins` in `[tool.land_check]` holds the two pins, so it can tell her lines from Claude's older ones.

## Git

- **Do not add `Co-Authored-By` trailers to commit messages.** They pollute the generated changelogs.

## Housekeeping

`TODO.md` and `NOTES.md` are maintained per `~/gitHub/CLAUDE.md`.

- **`CHANGELOG.md` is generated, never hand-edited.** neko_devkit's `neko-changelog` builds it from the commit
  messages on a push to `development`, so the commit message carries the format. `[tool.neko_changelog]` in
  `pyproject.toml` points it at `kuma_kuma.py` for the version.
- It only writes a new block when the version in `kuma_kuma.py` changes. A commit pushed while the version stays the
  same waits for the next bump.
- The numbered TODO index is `local_data/plans/TODO_index.md`, finished plans go in `local_data/plans/finished/`.
  `local_data/` keeps its old name until Kuma moves to `neko_devkit`.
- Both repos are stage-only unless she says to commit, and the extensions submodule commits first. The parent then
  stages `extensions` to bump it.
