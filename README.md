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
- `/debate profile` & `/debate leaderboard` — The same cards as `/profile` and `/leaderboard`.
- `/debate setup` — Configure default debate channel, mod-log channel, and round/voting timers.

### 💬 Where Answers Go
- **Member commands answer in `#bot-commands`**, wherever they were typed. The member is pinged there, and gets a private note with a link in the channel they typed in, so the chats stay free of bot messages.
- Answers that only the member can see stay where they are. So do the commands that belong to a place: timers and points of information in a running debate, starting or ending a debate in the debate channels, and posts such as `/hottake` that go to a channel of their own. The lists are in `utils/command_replies.py`.
- Staff commands are never moved.

### 📊 Interactive Polls (`/poll`)
- `/poll create` — Multi-option polls (up to 5 options, single/multi-select, optional auto-close timer) with live progress bars and buttons.
- `/poll quick` — Instant Yes / No / Abstain button poll.

### 🎭 Roles & Hierarchy (`/roles`)
- `/roles setup_server` — One-time creation, cohesive coloring, permission presets, and top-to-bottom hierarchy arrangement for all 100 Debate Server roles across 12 categories (`Leadership`, `Moderation`, `Judging and Coaching`, `Achievements`, `Progression Ranks`, `Topic Specialist Roles`, `Tournament Roles`, `Topic Interest Roles`, `Debate Style`, `Format Specialist`, `Notifications`, `System Roles`).
- `/roles panel` — Posts the permanent Self-Assign Role Hub with persistent buttons opening per-category toggle boards (`Topic Interests`, `Debate Styles`, `Format Specialist`, `Notifications`, `My Self-Roles`).
- `/roles catalog` — Interactive category browser showing role order and hex colors.
- `/roles assign <member>` — Staff button board to grant/revoke Specialist, Progression, Achievement, Judging, and Tournament roles.

### 🪄 Server Changes (`/automate`)
- `/automate` — **Server owner only.** Shows a prepared list of server changes, one page per section with a full file attached, and does nothing until the owner presses **Confirm**. A finished job has nothing left to do, so running it again is safe; an interrupted one continues where it stopped.
- **Every run can be undone**, with a button on its report in `#automate-logs`. Undo restores names, categories, descriptions, texts and permissions exactly, and leaves alone anything a person changed afterwards.
- Changes are written as jobs in `automations/`. The engine in `utils/automation.py` plans each step against the live server, records it before making it, and checks the result at the end. Channels the bot creates are remembered in its database, so no ID has to be copied into a settings file.

### 🏗️ Channels (`/channels`)
- `/channels lock` & `/channels unlock` — Lock/unlock channels with persistent toggle buttons.
- `/channels blueprint` — Browse the channel plan the server was first built from.

### 📋 Server Logs
- Twenty read-only channels in one category, created by `/automate`: messages edited or deleted, members, voice, invites, tickets, debates, roles, channels, server settings, commands, bot errors and more. Only the bot can write there, and moderators cannot delete entries.
- **Private channels stay private.** A message is copied to `#message-logs` only when everyone who can read that log can already open the channel it came from.
- `#security-alerts` pings the owner when somebody is given Administrator, a bot is added, or many channels, roles or members are removed within a minute.
- `#ticket-logs` keeps a transcript of every closed ticket, with its screenshots.
- `#bot-errors` repeats the bot's own errors, with credentials removed.

### 📨 Invites (`/invites`)
- `/invites who`, `/invites by`, `/invites top` — Who invited a member, everyone a member invited, and the top inviters. Staff only.
- Discord does not say which invite was used, so the bot compares use counts from before and after each join. When two people join with different invites at the same moment, it says so instead of guessing.

### 🏠 Home Turf
- Voice rooms with their own **Room Hosts**, who can mute, remove people, delete messages and set the status in their own room only. A host's mute ends when the member leaves the room.
- `#host-applications` has a button for every room. Five short questions open a private thread for the reviewers, who can let the applicant in to talk, accept, or reject.

### 🛡️ Moderation (`/mod`, `/automod`, `/mute`, `/unmute`, `/ban`, `/unban`)
- **Intent-first, deterministic-first.** Most messages are decided by pure Python rules with no model call at all:
  - **Direct-target gate** — a message with no `@mention`, no reply, and no member's name addresses nobody, so it cannot be a threat against anybody. Debating that a profession, government, regime, or historical figure deserves violence is political argument and is allowed outright. *"Should we kill all the lawyers?"* in a tort-reform debate never reaches the AI.
  - **Targetless bypasses** — real-world identifying details (doxxing) and sexual language about minors still route for evaluation and human review.
  - The language model is consulted only for messages that genuinely address someone, and it is told the targeting result as fact.
- **Auto-action is limited to direct attacks.** The bot only deletes-and-warns for a credible threat, sustained harassment, doxxing, self-harm encouragement, or minor-safety content aimed at a specific person, above a confidence *and* severity floor. Everything uncertain becomes a staff escalation with review buttons and applies no punishment. A bare `warn` from the model is never honoured, because a warning starts the mute ladder.
- Context-aware: replies, forum posts, and rolling conversation context. Messages with images are handled using their text only.
- Actions route to the existing moderation, warning, mute, ban, and bot log channels.
- **English only, rules first** (`utils/languages.py`). Another alphabet is recognised by itself. Another language typed in English letters, such as *"kya kar rahe ho bhai"*, is recognised by its words, with lists for 67 languages in `assets/words`. One foreign word in an English sentence, names, quotes, greetings and prayers are fine. Only what stays unclear is sent to the model.
- The rule covers messages, forum titles, polls and forwarded messages, also in the chats of voice and stage channels. Other languages are allowed in `ADDITIONAL_LANGUAGE_CHANNEL_IDS`, in `ADDITIONAL_LANGUAGE_FORUM_ID`, and in the rooms members open with **Join to Create**. Staff are not checked. The bot cannot listen, so what is spoken in voice is up to the moderators.
- Server promotion enforcement covers messages, forum titles, threads, event descriptions, and names.
- Warnings, role-based 24-hour mutes, and bans are recorded permanently. Mutes save and restore assignable member roles. Members receive concise private notices.
- **A muted member sees one channel: their own.** It is made in the `MUTED_CATEGORY_ID` category with their server name, they can read it but not write, and it shows how long the mute is, the reason, and a timer that counts down. It is removed when the mute ends. This works for every way to be muted, including giving the `Muted` role by hand.
- The bot hides every channel from the `Muted` role by itself, also channels made later. To let muted members see a channel anyway, allow **View Channel** for the `Muted` role there.
- `/mute add`, `/mute config`, `/unmute`, `/ban`, `/unban`, `/automod status|config|scan_history|test`, and `/mod purge|warn|warnings|history|slowmode`.

### 🧭 Pointers
- Somebody who asks in a chat how to report a person, how to get help from the team or how the server works gets a reply with a ping and the right channel: `#report-a-user`, `#create-ticket` or `#server-guide`. Arguments that merely contain words such as "report" or "help" are left alone, and nobody gets the same pointer twice within ten minutes.
- Somebody new is shown the server guide once, after their first message. `SIGNPOSTS_ENABLED=false` switches all of this off.

### 🎫 Tickets & Community Panels (`/reportpanel`, `/supportpanel`, `/rulespanel`, `/guidepanel`)
- `/reportpanel` & `/supportpanel` — Administrator panels with persistent **Report a Member** and **General Support** buttons opening private tickets next to the ticket button, or in `REPORT_CATEGORY_ID` if a category is kept for tickets alone, plus the **Report DM Advertising** user context-menu command.
- `/rulespanel` — Posts the English-only rules in consecutive messages under 2000 characters and attaches a `✅` reaction.
- `/guidepanel` — Administrator command to publish or refresh the server guide as plain text, without embeds. The guide is maintained in `content/server_guide.md` and also synchronized to its configured channel when the bot starts. When a guide describes channels that `/automate` still has to create, it waits until that job has run.

### 🎨 Debate Progression & Image Cards (`/profile`, `/rank`, `/leaderboard`, `/achievements`, `/history`, `/stats`, `/season`)
- Counts every real message (one point each) plus a capped bonus for time in voice, assigns the matching progression rank (`Newcomer` through `Grandmaster`), and shows progress in the profile and rankings cards.
- Points come from one place, `utils/standings.py`, so the leaderboard, the season, the profile and the rank roles always agree. Only people who are in the server take a place, and equal scores share one. `/leaderboard` ranks by points, messages, voice time, debates won or debates taken part in.
- Reads the full message history once, and after that collects whatever was written while the bot was off each time it starts. `/rankrecount` (Manage Server) reads everything again. Nobody's points drop while it runs.
- **New ranks and achievements** are posted in `#member-milestones` with a card and a ping for the person who earned them.
- **The leaderboard of each month** is posted in `#leaderboard` on the 1st at 00:00 UTC, without pinging anybody. If the bot is off at that moment, it posts it after the next start, up to the 10th.
- Fourteen image cards, each with its own layout, drawn from the server's crest: profile, rank, new rank, new achievement, user info, statistics, match history, achievements, leaderboard, head-to-head, season, tournament standings, tournament bracket and server info. Every card has its own file in `utils/cards/`; colours, borders and emblems are in `utils/cards/canvas.py`.
- The crest's parts are in `assets/crest` and the fonts in `assets/fonts` (Piazzolla, Atkinson Hyperlegible Next, Noto and DejaVu, all under open licences), so the cards look the same on every computer. Names in any script, with emoji or in styled letters, are drawn or made readable. Each picture carries a text description for screen readers, and that text is sent instead if a card cannot be drawn.

### 🌍 Topics, Web Research & Scheduling (`/topic`)
- `/topic random`, `/topic current`, `/topic research` (**keyless** live web search via Google News RSS + DuckDuckGo, with Trafilatura article extraction, 6h caching, and per-member cooldowns/daily caps), `/topic suggest` (staff approval queue), `/topic vote`, and `/topic history`.
- Automatic **Daily (`00:00` UTC)** and **Weekly (`Monday 00:00` UTC)** topic posts with persistent thread buttons (`DailyTopicButton`, `WeeklyTopicButton`).

### 🏟️ Debate Arena, Tournaments & Admin (`/timer`, `/poi`, `/judge`, `/audience`, `/debate-tools`, `/tournament`, `/matchmaking`, `/practice`, `/setup`, `/settings`)
- **Live Debate Tools:** `/timer`, `/poi`, `/judge`, `/audience vote`, `/archive`, and expanded `/debate` subcommands (`challenge`, `open`, `accept`, `decline`, `coinflip`, `info`, `cancel`, `forfeit`, `schedule`, `register`, `rematch`).
- **Debate Coaching & Engagement:** `/debate-tools` commands, `/changemymind`, `/devilsadvocate`, `/hottake`, `/fallacy daily`, `/trivia`, `/glossary`, `/resources`, `/formats`, `/practice`, `/matchmaking`, `/tournament`, `/setup`, and `/settings`.
- Personal voice rooms include remembered owner settings, a private control panel, and room-only moderation actions.
- **Activities:** once `/automate` has run, everyone can use Activities in every voice chat, also in ones made later and in Join to Create rooms. `NO_ACTIVITIES_CHANNEL_IDS` lists the exceptions. To switch them off in another voice chat, set a red cross on **Use Activities** there; the bot leaves it alone. Discord also asks for **Use External Apps**, so the bot gives that as well, in voice chats only.

### 🧰 Utilities (`/help`, `/ping`, `/uptime`, `/serverinfo`, `/userinfo`, `/announce`, `/diagnostics`, `/fetch`, `/sync`)
- Nine-tab `/help` Center covering every command group, refreshable `/ping`, inspectable `/serverinfo` and `/userinfo`, Modal-powered `/announce` with a persistent **Acknowledge 👍** counter button, and `/sync` for admins.
- `/uptime` — Administrator-only. Shows privately how long the bot has been running and when it last restarted, so you can tell whether an update is live.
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
   - Invite the bot with `bot` + `applications.commands` scopes and permissions: `Manage Roles`, `Manage Channels`, `Manage Messages`, `Manage Threads`, `Moderate Members`, `Ban Members`, `Read Message History`, `Send Messages`, `Embed Links`. The logs and invite tracking also need `View Audit Log` and `Manage Server`, and `/automate` works best with `Administrator`.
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
- **Sources**: more than 130 vetted outlets, each read through its own feed (`FEEDS` in `utils/news_sources.py`): BBC, CNN, Al Jazeera, DW, France 24, NPR, The Guardian, The Hindu, CNA, Yonhap, Africanews and many more, plus specialists for law, religion, history, education, climate and science. Only outlets on the allowlist in the same file can be posted. Google News is asked which stories are carried widely, but never linked: its links no longer lead to the article. The feeds are read a few at a time, and whoever does not answer is asked once more at the end. The log then names the outlets that sent nothing, and why.
- **Big news first**: stories about the same event are put together (`utils/news_events.py`), and the number of outlets that carry it says how big it is. The AI model then picks each topic's biggest news and corrects wrong topics. If the model gives no usable answer, the number of outlets decides, and the digest goes out all the same.
- **Links**: every story ends with up to three outlets and their plain links, without a preview. Free outlets are quoted before ones behind a payment page, and outlets that were not quoted yet before ones that were.
- **A forum post for every story**: once the digest is out, each story also gets a post of its own in the debate forum of its topic (`FORUM_*` in the settings), with the headline as the title and the same text and links. There it also gets the article's picture (`utils/news_pictures.py`), which the news channel never does. The posts notify nobody, and a post nobody answers moves down to the older posts after a day. `NEWS_FORUM_POSTS=false` switches them off, `NEWS_FORUM_PICTURES=false` only the pictures.
- **On time**: the digest is prepared from 25 minutes before the hour, because writing it can mean waiting for the AI account's limit per minute.
- **Nothing is padded.** A topic with no fresh story is skipped for the day.
- **No embeds anywhere**: `suppress_embeds=True` plus angle-bracketed URLs, so a link cannot sprout a preview card even if one method fails.
- **Only the header is crossposted.** Discord allows about 10 publishes per channel per hour and a digest is up to 30 messages, so publishing all of them would fail part way through; followers get one clean notification instead.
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
| `LANGUAGE_DETECTION_USE_AI` | `true` | Asks the model only about messages whose language the word lists cannot settle. Off means those are let through. |
| `SIGNPOSTS_ENABLED` | `true` | Shows people who ask in a chat where to report, get help or learn the server. |
| `HOME_TURF_SUBJECT_ROOMS`, `HOME_TURF_VIEWPOINT_ROOMS` | — | One `voice_room_id=host_role_id` per line. The order is the order of the application buttons; room names are read from the server. |
| `LANGUAGE_MIN_CONFIDENCE` | `0.90` | Confidence required before a non-English message is removed. |
