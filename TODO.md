# TODO

## General
- Work on readme for cogs/etc.
- Add Helper replies to `support-forums` or any forum.
- Online Member Count for Discord Guild via locked channel and edit channel name to current count. Use emojis for channel names.
- Double check sqlite connection pool and or other sqlite connections.
- Automate handling Sentry IO issues and write out a proposed POA for a fix.
    - Create GH issues? Show "traffic/usage".
    - Needs the Sentry API token/scope decided first.
- Decide whether the no-abbreviations rule applies repo-wide. `conn` and `row` are kept as established pattern.
- Pick one docstring mood convention (`"Get the…"` vs `"Set the…"` vs `"Returns…"`) before the next big pass.
- Decide whether `extensions/private/` should be held to `ruff` standard or excluded explicitly.

## Dependencies (`pyproject.toml`)
- #25 `moogle-intuition` is installed from the local checkout in the venv only, so `uv sync` puts back the broken `development` commit.
    - The committed branch imports `FishingDataPartial`, which only the uncommitted moogles_intuition batch has.
    - Either commit and push that batch, or pin `{ path = "../moogles_intuition", editable = true }` and add the path to pyright's `extraPaths`.
- #27 `a-sonarr-radarr` is pinned to the git `main` branch (1.1.0.dev0, no `Episode`), so `uv sync` replaces the editable install and `sonarr_radarr` fails to import.
    - Pin `{ path = "../a_sonarr_radarr", editable = true }` like `googleapi-python`.

## Modules

### Claude (`kuma_claude/`)
- Verify cleanup against Discord: expired post rename, hand-made post removal + DM, orphan workspace grace window.
- Inline transcript costs extra message creates per text block; `interject(reopen=False)` trades spinner continuity for one fewer message if 429s show up.
- Revisit the prompt-view structure: one builder for container, budget and component count; settled form as the same view with actions swapped. Fold `SessionPanel` into the same builder.
    - CV2 enforces limits at **construction**, so a builder catches oversized views before they raise inside an event handler.
- Fix `.claude/settings.json` Bash rules — written `Bash(python*)`, missing the `:*` for prefix matching. See NOTES.md for the recommended set and measured findings.
- Confirm what `auto`, `dontAsk` and `manual` modes do before relying on them.
- `thinking` events dropped by `on_cli_event` — could drive a progress line via `system/thinking_tokens`.
- Tune `IDLE_REAP_MINUTES` (30) and verify `USAGE_BLOCK_PERCENT` once there is real usage / an exhausted account.
- Read model-specific usage limits — only `five_hour` and `seven_day` are checked; `seven_day_opus`, `seven_day_sonnet` and `extra_usage` are all `null` so far.
- `.help` could list the CLI's 45 slash commands or offer them as autocomplete.
- Capture `/effort` reply so a rejected level is reported back instead of the panel claiming it.
- `panel_files` could render images as a `MediaGallery` instead of a filename list.
- Move pre-existing research folders in `extensions/.claude_asks/` under a `_shared/` folder.

#### Claude — shelved variants (`.archive/`)
- Decide what comes forward from `.archive/_claude.py` — access tiers, cwd-boundary denial handling, `tools_explicit`, `/claude spoof`. See NOTES.md for the measured findings on each.

### KumaAnimation (`utils/animation.py`)
- Migrate `ffxiv.py` off its own `processing_replies` loop onto `self.animate(...)` — would drop the shared `reply_messages` list, `reply_flag` toggle and `_reply_lock`.

### BaseView / paging (`extensions/ffxiv.py`)
- `CurrencyView.reset_view` neither calls `super()` nor resets `indx` — override looks deliberately trimmed (commented-out `super()`). Needs a decision.
    - `UserView`, `RecipeView` and `FishingView` also skip `super()` but don't page.
- `BaseView` does not inherit `KumaView` — every fix has to be applied twice. Decide whether the fork can be collapsed.
- Footers written unconditionally at `ffxiv.py:1730`/`:1758` — latent only, no caller builds its own footer today. Port `page_embed()` if one ever does.


### Hints (`extensions/hints.py`)
- `HINTS_PER_PAGE` is 8 — nine items hit 38 of the 40-component CV2 cap.
- No cog declares `__hints__` yet. First planned: on `/moderator_settings`, telling admins their options live under `/preferences`.

### Preferences (`extensions/preferences.py`)
- `PreferencesPanel` is CV2 — replies cannot carry `content` or `embeds`.
- A choice preference costs three components to a switch's two; past ~5 choices the panel needs paging.
- `/preferences set` only offers switches; cog-declared choices are panel-only (`KumaCog.settings_choices` resolves at import time).
- Two kinds of preference:
    - Core **switch**: column on `USER_SETTINGS_SETUP_SQL` + entry in `USER_SETTING_DEFAULTS`.
    - Cog **choice**: a `Preference` on the cog's `__preferences__`, read with `Preferences.value()`.

### Housing (`extensions/private/housing.py`)
- Untested against Discord — thread-swap fix is the one that matters.
- Forum matched by name (`house-hunting`) and family role ID is a class attribute — move to settings table.
- The `?` commands are an if-chain; docstring already calls for a mapping.

### AutoMod (`extensions/automod.py`)
- Check the kick live: a test account under 7 days old, a rule with an alert channel, then delete the rule in Server Settings.
    - The bot needs Manage Server to get AutoMod events at all, and Kick Members for the kick.
- `AutoModEmbed` lives in `moderator.py` — move to `utils/embeds.py` if AutoMod needs to report escalations.

### Moderator (`extensions/moderator.py`)
- `ModeratorSettingsPanel` is CV2 — replies cannot carry `content` or `embeds`.
- Add a function to start and stop `self.bot.task_loops`.

### Gatekeeper (`extensions/gatekeeper.py`)
- #28.4 The status and chat loops are commented out in `cog_load`, and have bugs to fix before they run again.
- Take Announcements channel that @role and pass into the Server Console for each server.
- Notification when server is online.

### Reddit Image Crawler (`extensions/reddit.py`)
- Extend the compare commands (`hash_comparison` / `edge_comparison`) - they take raw URL strings only:
    - Support `RedditEmbeds`, file attachments and urls.
    - Support message links/IDs.
    - Store last 50/60 Embeds? Use Title for listings?
- See about getting the Subreddit's Banner/Icon for the Embed.
- `check_subreddit` hits the Reddit API via `search_by_name` — expensive, could cache or HEAD `/r/{sub}/about.json`.
- Tag AI images, plan in `.local_data/plans/reddit_ai_tag/plan.md`.
    - #2 Tag the unlabelled ones. A ready-made local model was wrong on about half its tags, Hive caught all of a small test set.
        - #2.4 A classifier trained on anime art catches 82% of flair-AI posts, and is still wrong on half its tags by itself.
        - #2.5 Layer it: flair, subreddit, the classifier, the poster, then Hive or Sightengine for what is left.
        - #2.7 Save a successful Sightengine answer into `.responses/`, only the failure is there.
        - #2.7 Look over the `image_report` table after a week: what it cost, how many posts were tagged, how many by poster.
    - #5 Tag by the poster, a username rule and a list of AI authors.
- #9 Check a post that shows Danbooru's original in Discord. If the image is missing, set `use_original = false` under `[DANBOORU]`.
- Tell me when a subreddit keeps failing, a DM that can be snoozed (#4a).
- #29 More reverse image search for an image Danbooru doesn't have (2026-12-30). An idea, not started.
    - #29.1 SauceNao after Danbooru finds nothing: Pixiv, Twitter and other boorus, with a score and the artist. It has an
      API, and needs a free account's key in the ini. The free key has a short-term and a daily limit, so start with the
      `sauce` command and leave the crawler out.
    - #29.2 iqdb.org after SauceNao, for Gelbooru, yande.re and Konachan. It has no API, so parse its results page.
    - #29.3 Read the artist of a Pixiv match through `extensions/pixiv.py`.
    - #29a Yandex is left out: no official API, and scraping it meets a captcha.

### Pixiv (`extensions/pixiv.py`)
- #6.3 Check the first post from a followed artist (ふわり, illusts), plan in `.local_data/plans/pixiv_follow/plan.md`.
    - Check an R-18 work only reaches an age-restricted channel.

### Sonarr / Radarr (`extensions/sonarr_radarr.py`)
- Try TVDB for movie ID to search Sonarr — Radarr's lookup accepts `imdb:tt…` terms, likely the better bridge.
- #15 The cog gives every request 90 seconds so a cold library call can finish. A timeout on the wrapper's `library()` alone would be tidier.
- Needs `[SONARR]` and/or `[RADARR]` sections in `.local.ini` before commands work.
- `ListingPanel` and `SearchPanel` rebuild the whole panel on each page turn; consider paging them through `KumaContainer` pages on `KumaLayoutView` like the Reddit crawler.
- `a_sonarr_radarr` needs editable install (`pip install -e ~/gitHub/a_sonarr_radarr --no-deps`) before the cog loads.
- Hub carries `queue` messages — live-updating queue panel possible without Refresh.
- Episode-level commands modelled but not exposed — tracked in the wrapper's own `TODO.md`.

### Diablo 4 (`extensions/diablo4.py`)
- Paginated inventory browser with filtering and comparison (currently a flat list, capped at 25).
- In-game item icon resolver — needs a CDN or asset table from d4-cauldron to populate the `Thumbnail`.
- Local LLM pipeline via llama-server (`~/gitHub/local_llm`) - send the image as an `image_url` part to its `vision` model (Qwen3.6 35B A3B), with thinking off. It read a test tooltip exactly in ~8 s.
- `DispatchedTask` keyed by a unique task ID to support multiple concurrent tasks per user.
- Roll quality comparison and best-in-slot tracking across saved items.
- Affix search — find saved items matching a stat filter.

### Grocery (`extensions/private/grocery/`)
- Map the person tags to people: E is Elliot, J is Jewell, K is Kat, S is Sammy (#18f).
- Put `walking_order` in `layout.json` into the order we walk the Issaquah store.
- Trim `recipes.json`, and add the dinners from the Keep note "Dinner idea's" with their ingredients.

### Utility (`extensions/utility.py`)
- GitHub issue attachment links expire in ~a day (Discord signs CDN URLs). Making them durable means re-hosting the bytes.
    - Untested against Discord — verified offline only.
- Expand `source`: the new `fnsearch` command already covers dotted `Class.method` queries and multiple matches; `source` itself still resolves only bot commands (single result). Remaining: arbitrary objects via dotted paths, and a selectable list.
- Add auto-thread creation for a "set" channel with rulesets (contains images, @mentions, etc.).

### FFXIV (`extensions/ffxiv.py`)
- Store a user's inventory via `Item.id` and `Item.quantity`.
    - Create a `to_dict()` function for an Inventory Item.
- Change most button styles to secondary.
- ConsoleGamesWiki parsing via url searching.
- Convert saved gifs/video into animated Emojis.

#### Item/Recipe
- Show crafting ingredients breakdown entirely.
    - Possibly show first way to obtain.
- Add recipes related to an ingredient via button.

#### Features/Improvements
- Timers for Housing, Journal, etc.
- Add wildcard searching (multi item lookup).
- Add item watch list.
- Add inventory functionality.
- Add collect list for glamour/etc.
- Store a user's recent item lookups (3–4).
