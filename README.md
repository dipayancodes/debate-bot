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

### 🛡️ Moderation (`/mod`)
- `/mod purge` — Bulk delete messages (optionally filtered by member).
- `/mod timeout` — Timeout members with a persistent **Lift Timeout 🔓** button.
- `/mod warn` & `/mod warnings` — SQLite-backed warning log with **Clear Warnings 🧹** buttons.
- `/mod slowmode` — Set channel slowmode with a **Reset Slowmode (0s) ⚡** button.

### 🧰 Utilities (`/help`, `/ping`, `/serverinfo`, `/userinfo`, `/announce`, `/sync`)
- Tabbed `/help` Center, refreshable `/ping`, inspectable `/serverinfo` and `/userinfo`, Modal-powered `/announce` with a persistent **Acknowledge 👍** counter button, and `/sync` for admins.

## Setup & Running

1. `.env` already contains `TOKEN=...` (see `.env.example` for optional `GUILD_ID` and `DB_PATH`).
2. Activate the virtual environment or run directly with it:
   ```powershell
   .\.venv\Scripts\python.exe bot.py
   ```
3. **Discord Developer Portal Note:** Enable the **Server Members Intent** (`Privileged Gateway Intents`) for your bot application so member lookups in moderation/userinfo work smoothly, and invite the bot with `bot` + `applications.commands` scopes.

## Running Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
