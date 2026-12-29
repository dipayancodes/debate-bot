# Modern Discord Debate Bot

A modern Python (`discord.py` 2.x) Discord bot built with **100% slash commands**, **persistent interactive buttons**, **modals**, and **SQLite (`aiosqlite`)** persistence.

## Features

### ⚖️ Debate System (`/debate`)
- `/debate create` — Start a debate lobby (pass options inline or leave `topic` blank to open a popup Modal).
- **Persistent Lobby Buttons:** `Join FOR 🟢`, `Join AGAINST 🔴`, `Leave Side ↩️`, `Start Debate ▶️`, `Cancel ✖️`.
- **Automated Debate Arena:** Creates a dedicated Discord Thread, tracks timed rounds in the background, and provides `Next Round ⏭️`, `Open Voting 🗳️`, `End Now 🏁`, and `Rules & Info ℹ️` buttons.
- **Community Voting & Match Ratings:** Audience voting buttons (`Vote FOR`, `Vote AGAINST`, `Live Tally`, `Close & Crown Winner`) with automatic match-rating updates and debater self-vote protection.
- `/debate topics` — Interactive topic generator by category with a **Launch This Debate 🚀** button.
- `/debate list` — Active/open/voting debate browser with filter buttons.
- `/debate profile` & `/debate leaderboard` — Progression rank, counted debate messages, progress, W/L/D records, sortable & paginated rankings.
- `/debate setup` — Configure default debate channel, mod-log channel, and round/voting timers.

### 📊 Interactive Polls (`/poll`)
- `/poll create` — Multi-option polls (up to 5 options, single/multi-select, optional auto-close timer) with live progress bars and buttons.
- `/poll quick` — Instant Yes / No / Abstain button poll.

### 🎭 Roles & Hierarchy (`/roles`)
- `/roles setup_server` — One-time creation, cohesive coloring, permission presets, and top-to-bottom hierarchy arrangement for all 100 Debate Server roles across 12 categories (`Leadership`, `Moderation`, `Judging and Coaching`, `Achievements`, `Progression Ranks`, `Topic Specialist Roles`, `Tournament Roles`, `Topic Interest Roles`, `Debate Style`, `Format Specialist`, `Notifications`, `System Roles`).
- `/roles panel` — Posts the permanent Self-Assign Role Hub with persistent buttons opening per-category toggle boards (`Topic Interests`, `Debate Styles`, `Format Specialist`, `Notifications`, `My Self-Roles`).
- `/roles catalog` — Interactive category browser showing role order and hex colors.
- `/roles assign <member>` — Staff button board to grant/revoke Specialist, Progression, Achievement, Judging, and Tournament roles.

### 🏗️ Server Channels & Permissions (`/channels`)
- `/channels setup_server` — One-time creation of all **15 categories / 179 channels** (`[T]` Text, `[A]` Announcement, `[F]` Forum, `[V]` Voice with room limits 1–6, `[S]` Stage, `[M]` Media), applying role overwrites for Leadership, Moderation, Judging, `Topic Moderator`, `Event Staff`, `Coach`/`Mentor`, `Restricted Access`, `Debate Cooldown`, and `Muted`, plus auto-linking `#debate-registration` and `#mod-log`.
- `/channels blueprint` — Interactive category browser showing channel types, limits, and permission policies.
- `/channels lock` & `/channels unlock` — Lock/unlock channels with persistent toggle buttons.

### 🛡️ Moderation (`/mod`, `/automod`, `/mute`, `/unmute`, `/ban`, `/unban`)
- **Intent-first, deterministic-first.** Most messages are decided by pure Python rules with no model call at all:
  - **Direct-target gate** — a message with no `@mention`, no reply, and no member's name addresses nobody, so it cannot be a threat against anybody. Debating that a profession, government, regime, or historical figure deserves violence is political argument and is allowed outright. *"Should we kill all the lawyers?"* in a tort-reform debate never reaches the AI.
  - **Targetless bypasses** — real-world identifying details (doxxing) and sexual language about minors still route for evaluation and human review.
  - The language model is consulted only for messages that genuinely address someone, and it is told the targeting result as fact.
- **Auto-action is limited to direct attacks.** The bot only deletes-and-warns for a credible threat, sustained harassment, doxxing, self-harm encouragement, or minor-safety content aimed at a specific person, above a confidence *and* severity floor. Everything uncertain becomes a staff escalation with review buttons and applies no punishment. A bare `warn` from the model is never honoured, because a warning starts the mute ladder.
- Context-aware: replies, forum posts, and rolling conversation context. Messages with images are handled using their text only.
- Actions route to the existing moderation, warning, mute, ban, and bot log channels.
- **English-only enforcement needs no AI.** Unicode script detection covers Hindi, Bengali, Punjabi, Tamil, Telugu, Arabic, Hebrew, Russian, Greek, Chinese, Japanese, Korean, Thai and more; curated word markers cover romanised text such as *"kya kar rahe ho bhai"*. Results are identical every run. Designated language spaces (`ADDITIONAL_LANGUAGE_FORUM_ID`, `ADDITIONAL_LANGUAGE_CHANNEL_IDS`) are exempt. Server promotion enforcement covers messages, forum titles, threads, event descriptions, and names.
- Warnings, role-based 24-hour mutes, and bans are recorded permanently. Mutes save and restore assignable member roles. Members receive concise private notices.
- `/mute add`, `/mute config`, `/unmute`, `/ban`, `/unban`, `/automod status|config|scan_history|test`, and `/mod purge|warn|warnings|history|slowmode`.

### 🎫 Tickets & Community Panels (`/reportpanel`, `/supportpanel`, `/rulespanel`, `/guidepanel`)
- `/reportpanel` & `/supportpanel` — Administrator panels with persistent **Report a Member** and **General Support** buttons opening private tickets inside `REPORT_CATEGORY_ID`, plus the **Report DM Advertising** user context-menu command.
- `/rulespanel` — Posts the English-only rules in consecutive messages under 2000 characters and attaches a `✅` reaction.
- `/guidepanel` — Administrator command to publish or refresh the server guide as plain text, without embeds. The guide is maintained in `content/server_guide.md` and also synchronized to its configured channel when the bot starts.

### 🎨 Debate Progression & Image Cards (`/profile`, `/rank`, `/leaderboard`, `/achievements`, `/history`, `/stats`, `/season`)
- Counts genuine debate contributions, assigns the matching progression rank (`Newcomer` through `Grandmaster`), and shows debate-message progress in the profile and rankings cards.
- Generates white-and-navy Pillow cards for profiles, rankings, debate statistics, and tournament results.

### 🌍 Topics, Web Research & Scheduling (`/topic`)
- `/topic random`, `/topic current`, `/topic research` (**keyless** live web search via Google News RSS + DuckDuckGo, with Trafilatura article extraction, 6h caching, and per-member cooldowns/daily caps), `/topic suggest` (staff approval queue), `/topic vote`, and `/topic history`.
- Automatic **Daily (`00:00` UTC)** and **Weekly (`Monday 00:00` UTC)** topic posts with persistent thread buttons (`DailyTopicButton`, `WeeklyTopicButton`).

### 🏟️ Debate Arena, Tournaments & Admin (`/timer`, `/poi`, `/judge`, `/audience`, `/debate-tools`, `/tournament`, `/matchmaking`, `/practice`, `/setup`, `/settings`)
- **Live Debate Tools:** `/timer`, `/poi`, `/judge`, `/audience vote`, `/archive`, and expanded `/debate` subcommands (`challenge`, `open`, `accept`, `decline`, `coinflip`, `info`, `cancel`, `forfeit`, `schedule`, `register`, `rematch`).
- **Debate Coaching & Engagement:** `/debate-tools` commands, `/changemymind`, `/devilsadvocate`, `/hottake`, `/fallacy daily`, `/trivia`, `/glossary`, `/resources`, `/formats`, `/practice`, `/matchmaking`, `/tournament`, `/setup`, and `/settings`.
- Personal voice rooms include remembered owner settings, a private control panel, and room-only moderation actions.

### 🧰 Utilities (`/help`, `/ping`, `/serverinfo`, `/userinfo`, `/announce`, `/diagnostics`, `/fetch`, `/sync`)
- Nine-tab `/help` Center covering every command group, refreshable `/ping`, inspectable `/serverinfo` and `/userinfo`, Modal-powered `/announce` with a persistent **Acknowledge 👍** counter button, and `/sync` for admins.
- `/diagnostics` — Administrator health check that verifies every configured channel and role ID resolves in the guild, that the `Muted` and progression roles sit below the bot, that all required bot permissions are granted, and that Groq is reachable. Reports problems, warnings, and healthy checks separately.
- `/fetch` — Administrator-only export. Posts a `.json` file in the channel it is run in, listing every role with its permissions and every category, text, voice, stage, forum and announcement channel with its settings and per-role permissions, plus open threads, emojis, stickers and sounds. Discord hides channels a bot cannot view, so give the bot View Channel everywhere (or Administrator) for a complete file; anything hidden is reported rather than skipped.

## Setup & Deployment

1. Configure `.env` (see [.env.example](.env.example)):
   - `TOKEN` (or `DISCORD_BOT_TOKEN`) — Your Discord bot token.
   - `GROQ_API_KEY` — Your Groq API key.
   - `GROQ_TEXT_MODEL=openai/gpt-oss-120b` and `GROQ_SAFETY_MODEL=openai/gpt-oss-safeguard-20b`.
   - Fill in the new role and channel IDs listed in `.env.example` for progression, the guide, welcomes, and personal voice rooms.
   - Optional behaviour tuning: `WARNINGS_BEFORE_MUTE`, `WARNING_ACTIVE_MINUTES`,
     `MUTE_STRIKES_BEFORE_BAN`, `PROGRESSION_THRESHOLDS`, `LOG_FILE`.
   - `.env.example` ships with every channel, forum, role, and log ID for the
     live **Debate** guild already filled in — copy it to `.env` and add only
     two secrets (`TOKEN`, `GROQ_API_KEY`). Web search needs no API key.
2. Install dependencies:
   ```powershell
   .\.venv\Scripts\python.exe -m pip install --use-feature=truststore -r requirements-dev.txt
   ```
3. **Discord Developer Portal Requirements:**
   - Enable **Server Members Intent** AND **Message Content Intent** under *Bot → Privileged Gateway Intents*.
   - Invite the bot with `bot` + `applications.commands` scopes and permissions: `Manage Roles`, `Manage Channels`, `Manage Messages`, `Manage Threads`, `Moderate Members`, `Ban Members`, `Read Message History`, `Send Messages`, `Embed Links`.
4. Start the bot:
   ```powershell
   .\.venv\Scripts\python.exe bot.py
   ```

### 🙌 Onboarding & Reference Panels
- **Welcome message** — posted automatically in `#welcome` when a member joins. Plain text, no embed, with a rotating opening line over a fixed orientation body covering the first four steps, where conversation happens, the English-only rule, and how ranks are earned.
- **`/faqpanel`** — publishes the FAQ to `CHANNEL_FAQ` as consecutive plain-text messages (no embeds). The format table is generated from `DEBATE_FORMATS` and the rank ladder from `PROGRESSION_RANKS`, so the FAQ can never contradict what the bot actually does. Competition speech times quoted are the published NSDA figures.
- **`/rolespanel`** — posts the Self-Assign Role Hub to `CHANNEL_ROLES`. **This is the one panel that keeps its embed**, since it is a button hub rather than prose.
- **`/guidepanel`** — publishes `content/server_guide.md` (35 sections) to `#server-guide` as plain text, hash-tracked so re-syncing only edits what changed.

### 📰 Daily News Digest
- Posts once a day at `NEWS_HOUR_UTC` (default 00:00 UTC = 5:30 AM IST) to `NEWS_CHANNEL_ID`.
- **Header message** pings `NEWS_ROLE_ID` and opens with plain prose, not a markdown heading — push notifications render markdown raw, so a leading `#` would show up literally on a phone. The opening line rotates so it doesn't read identically every morning.
- **One message per topic**, ordered so the day's busiest, freshest topic leads. Each carries that topic's stories **explained** by the model in plain English — 4 to 6 sentences covering what happened, who is involved and what they are, the background needed for it to make sense, and why it matters. Every term is explained inside the sentence rather than assumed ("overrode the veto" becomes "overruled the president's block on the bill"; "abstained" becomes "chose not to vote either way"), because a member has to understand a story before they can debate it. A topic whose explanations run long continues into a second message rather than losing stories.
- **Sources**: drawn worldwide, not from one broadcaster. Google News is read across eight national editions (India, US, UK, Australia, Canada, South Africa, Singapore, Ireland) alongside BBC's own section feeds, then **everything is filtered against an allowlist** in `utils/news_sources.py` — ~97 vetted outlets across 10 regions: wire services (Reuters, AP, AFP), public broadcasters (BBC, DW, France 24, NHK, ABC Australia, CBC, NPR), and national papers of record (The Hindu, Al Jazeera, Le Monde, SCMP, Haaretz, Premium Times…). An allowlist rather than a blocklist because there is no finite list of unreliable sites — anything built on exclusion leaks. A story from an unvetted domain never enters the pool, however highly a search ranks it.\n- **Major stories first**: duplicate reports of one story are merged rather than discarded, so the number of independent outlets that ran it becomes the prominence signal. A story eight newsrooms carried outranks four nobody else picked up, and the more authoritative outlet is cited first — a wire service ahead of a paper that ran the same wire copy.
- **Nothing is padded.** A topic with no fresh story is skipped for the day.
- **No embeds anywhere**: `suppress_embeds=True` plus angle-bracketed URLs, so a link cannot sprout a preview card even if one method fails.
- **Only the header is crossposted.** Discord allows about 10 publishes per channel per hour and a digest is ~15 messages, so publishing all of them would fail part way through; followers get one clean notification instead.
- **Posted URLs are recorded** for `NEWS_DEDUPE_DAYS`, so a run cannot repeat a story the server has already seen.
- `/news run` posts on demand, `/news preview <topic>` builds one topic privately without posting, and `/news sources` checks which feeds are reachable from where the bot actually runs.

### ⚙️ Configuration
Settings are read from three places, highest priority first:

1. **Real environment variables**
2. **`.env`** — private, gitignored, **secrets only**
3. **`.env.example`** — committed, everything else

Channel IDs, role IDs and feature toggles live in `.env.example` on purpose. A Discord ID is visible to every member of the server anyway, so there is nothing to protect, and keeping them in the committed file means they can be edited and reviewed like code rather than by hand in a private file. `.env` then holds only the handful of values that genuinely must stay private.

**Credentials are never read from `.env.example`.** The loader classifies a setting as a credential by name — `TOKEN`, any `*_API_KEY`, `*_SECRET`, `*_PASSWORD`, `*_TOKEN`, a webhook URL or a database URL — and skips it, whatever the file contains. If such a setting holds a value that looks real rather than a placeholder, the bot logs a `SECURITY` error at startup naming it and telling you to rotate it. The repository is public, so a token committed there is exposed the moment it is pushed; a test asserts the real `.env.example` carries no live credential.

**`.env` wins where both files set the same key.** If a value is changed in `.env.example` but the same key is also present in `.env`, the private copy is used. Delete the key from `.env` for the shared value to take effect.

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

## Configuration Notes

| Variable | Default | Notes |
| --- | --- | --- |
| `WARNINGS_BEFORE_MUTE` | `3` | Active warnings in the rolling window before a 24-hour role mute. |
| `WARNING_ACTIVE_MINUTES` | `60` | How long each warning stays active. Warnings expire individually; the window is never extended. |
| `MUTE_STRIKES_BEFORE_BAN` | `3` | Active mute strikes before the next automatic violation bans the member. |
| `PROGRESSION_THRESHOLDS` | `0,10000,…,70000` | Counted debate messages per rank, lowest to highest. Must be 8 strictly increasing values starting at `0`. Ranks never demote, so lowering these promotes existing members. |
| `LOG_FILE` | *(unset)* | Path to a rotating log file (5 MB × 5). Console logging is always on. |
| `MODERATION_EXEMPT_CATEGORY_IDS` | — | Include your staff category. Automod matches category names containing `staff`/`moderation`, but listing the ID is exact. |
| `PROMOTION_EXEMPT_CHANNEL_IDS` | — | Include `#partnerships` and any bump channel, or legitimate partner invites get removed. |
| `CONDUCT_REQUIRES_DIRECT_TARGET` | `true` | A message addressing nobody is allowed without any AI call. Turn off to restore per-message AI evaluation. |
| `AUTO_ACTION_ONLY_DIRECT_THREATS` | `true` | Uncertain cases escalate to staff instead of auto-warning. |
| `LANGUAGE_DETECTION_USE_AI` | `false` | Adds a model opinion only for ambiguous Latin-script text. Off means fully deterministic. |
| `LANGUAGE_MIN_CONFIDENCE` | `0.90` | Confidence required before a non-English message is removed. |
