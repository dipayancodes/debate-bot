# Modern Discord Debate Bot

A modern Python (`discord.py` 2.x) Discord bot built with **100% slash commands**, **persistent interactive buttons**, **modals**, and **SQLite (`aiosqlite`)** persistence.

## Features

### ⚖️ Debate System (`/debate`)
- `/debate create` — Start a debate lobby (pass options inline or leave `topic` blank to open a popup Modal).
- **Persistent Lobby Buttons:** `Join FOR 🟢`, `Join AGAINST 🔴`, `Leave Side ↩️`, `Start Debate ▶️`, `Cancel ✖️`.
- **Automated Debate Arena:** Creates a dedicated Discord Thread, tracks timed rounds in the background, and provides `Next Round ⏭️`, `Open Voting 🗳️`, `End Now 🏁`, and `Rules & Info ℹ️` buttons.
- **Community Voting & ELO:** Audience voting buttons (`Vote FOR`, `Vote AGAINST`, `Live Tally`, `Close & Crown Winner`) with automatic ELO updates and debater self-vote protection.
- `/debate topics` — Interactive topic generator by category with a **Launch This Debate 🚀** button.
- `/debate list` — Active/open/voting debate browser with filter buttons.
- `/debate profile` & `/debate leaderboard` — ELO, W/L/D records, sortable & paginated rankings.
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

### 🛡️ Moderation & Groq AI Moderation (`/mod`, `/aimod`, `/mute`, `/unmute`)
- **Context-Aware Groq AI Moderation:** Automatically inspects server messages, replies, edits, Discord Forum posts/titles, uploaded images, animated GIFs/stickers, custom emojis, and embedded media using `openai/gpt-oss-120b` (text/reasoning), `openai/gpt-oss-safeguard-20b` (fallback/safety), and `qwen/qwen3.8-27b` (vision).
- **Debate-Safe Policy & Separate Log Routing:** Distinguishes discussing, quoting, condemning, or debating sensitive topics from genuine harassment, threats, and abuse. Routes events to dedicated channels (`mod log`, `warnings and deletions`, `mutes and bans`, `media mod logs`, `ai escalations`, `mod actions log`, `bot logs`) with 10s delayed deletion for confirmed serious text violations and immediate deletion for explicit visuals.
- **English-Only & Server Promotion Enforcement:** Enforces English outside designated language spaces (`ADDITIONAL_LANGUAGE_FORUM_ID` and `ADDITIONAL_LANGUAGE_CHANNEL_IDS`). Runs a dedicated strict **Server Promotion** track (messages, edits, forum titles, threads, event descriptions, nicknames) with a one-time final warning on strike 1 and 24-hour role-based mutes on repeat offenses.
- **Rolling Warning Window & Automated Escalation:** Warnings stay active for `WARNING_ACTIVE_MINUTES` (default 60 minutes) while keeping permanent history. **3 active warnings = 24-hour role-based mute** (`Muted` role, saving and restoring member roles), and **3 lifetime mutes = 1 server ban**, with short friendly DMs.
- `/mute add`, `/mute config`, `/unmute`, `/aimod status|config|scan_history|test`, and `/mod purge|timeout|warn|warnings|history|slowmode`.

### 🎫 Tickets & Community Panels (`/reportpanel`, `/supportpanel`, `/rulespanel`, `/guidepanel`)
- `/reportpanel` & `/supportpanel` — Administrator panels with persistent **Report a Member** and **General Support** buttons opening private tickets inside `REPORT_CATEGORY_ID`, plus the **Report DM Advertising** user context-menu command.
- `/rulespanel` — Posts the English-only rules in consecutive messages under 2000 characters and attaches a `✅` reaction.
- `/guidepanel` — Posts non-pinging embeds with clickable channel/role mentions covering member channels and the 25 Guest Rooms (excluding staff channels).

### 🎨 Rankings & Visual Image Cards (`/profile`, `/rank`, `/leaderboard`, `/achievements`, `/history`, `/stats`, `/season`)
- Generates crisp Pillow PNG cards for `/profile`, `/rank`, `/leaderboard`, `/achievements`, `/history`, `/stats overview`, `/stats head-to-head`, and `/season info` using database-only progression ranks (`Newcomer` through `Grandmaster`) and earned achievements.

### 🌍 Topics, Web Research & Scheduling (`/topic`)
- `/topic random`, `/topic current`, `/topic research` (Tavily + Trafilatura with 6h caching, per-user cooldowns, and monthly budget caps), `/topic suggest` (staff approval queue), `/topic vote`, and `/topic history`.
- Automatic **Daily (`00:00` UTC)** and **Weekly (`Monday 00:00` UTC)** topic posts with persistent thread buttons (`DailyTopicButton`, `WeeklyTopicButton`).

### 🏟️ Debate Arena, Tournaments, AI Tools & Admin (`/timer`, `/poi`, `/judge`, `/audience`, `/ai`, `/tournament`, `/matchmaking`, `/practice`, `/setup`, `/settings`)
- **Live Debate Tools:** `/timer`, `/poi`, `/judge`, `/audience vote`, `/archive`, and expanded `/debate` subcommands (`challenge`, `open`, `accept`, `decline`, `coinflip`, `info`, `cancel`, `forfeit`, `schedule`, `register`, `rematch`).
- **AI Debate Coach & Engagement:** `/ai` tools, `/changemymind`, `/devilsadvocate`, `/hottake`, `/fallacy daily`, `/trivia`, `/glossary`, `/resources`, `/formats`, `/practice`, `/matchmaking`, `/tournament`, `/setup`, and `/settings`.

### 🧰 Utilities (`/help`, `/ping`, `/serverinfo`, `/userinfo`, `/announce`, `/sync`)
- Tabbed `/help` Center, refreshable `/ping`, inspectable `/serverinfo` and `/userinfo`, Modal-powered `/announce` with a persistent **Acknowledge 👍** counter button, and `/sync` for admins.

## Setup & Deployment

1. Configure `.env` (see [.env.example](.env.example)):
   - `TOKEN` (or `DISCORD_BOT_TOKEN`) — Your Discord bot token.
   - `GROQ_API_KEY` — Your Groq API key.
   - `GROQ_TEXT_MODEL=openai/gpt-oss-120b`, `GROQ_SAFETY_MODEL=openai/gpt-oss-safeguard-20b`, `GROQ_VISION_MODEL=qwen/qwen3.8-27b`.
   - Optional: `GUILD_ID`, `MODERATION_LOG_CHANNEL_ID`, `WARNINGS_BEFORE_MUTE=3`, `MUTES_BEFORE_BAN=3`, `FIRST_MUTE_DURATION_HOURS=24`, `MAX_MUTE_DURATION_HOURS=48`, `MODERATION_CONFIDENCE_THRESHOLD=0.85`.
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

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
