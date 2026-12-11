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

### 🛡️ Moderation & Groq AI Moderation (`/mod`, `/aimod`)
- **Context-Aware Groq AI Moderation:** Automatically inspects server messages, replies, edits, Discord Forum posts/titles, uploaded images, animated GIFs/stickers, custom emojis, and embedded media using `openai/gpt-oss-120b` (text/reasoning), `openai/gpt-oss-safeguard-20b` (fallback/safety), and `qwen/qwen3.8-27b` (vision).
- **Debate-Safe Policy:** Distinguishes discussing, quoting, condemning, or debating sensitive topics (war, racism, crime, sexual violence, hypotheticals) from genuine harassment, threats, and abuse. Low-confidence or ambiguous cases escalate to `#mod-log` with **Warn / Delete & Warn / Apply Muted Role / Dismiss** buttons.
- **Automated Escalation:** Persistent SQLite punishment tracking where **3 active warnings = a 24-hour role-based mute** (resetting the active warning cycle while keeping full history) and **3 completed mutes = 1 server ban**, with automatic DM notifications and rich `#mod-log` embeds. The bot saves and removes the member's roles while muted, then restores them automatically after 24 hours; `/unmute` restores them sooner.
- `/mute add` assigns the Muted role, `/mute config` hides all current categories and channels from it, and `/unmute` removes it and restores saved roles.
- `/aimod status`, `/aimod config`, `/aimod scan_history`, `/aimod test` — Manage models, sensitivity, thresholds, channel history seeding, and dry-run testing.
- `/mod purge`, `/mod timeout` (with **Lift Timeout 🔓**), `/mod warn` & `/mod warnings` (with **Clear Warnings 🧹**), `/mod history`, and `/mod slowmode` (with **Reset Slowmode ⚡**).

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
