"""Async SQLite persistence layer for debates, polls, stats, and moderation."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import aiosqlite

log = logging.getLogger("debate_bot.database")


MODE_CAPACITY: dict[str, int | None] = {
    "1v1": 1,
    "2v2": 2,
    "open": None,
}


SEASON_SECONDS = 90 * 86400


def compute_elo_delta(team_elo: float, opp_elo: float, score: float, k: int = 32) -> int:
    """Return the signed ELO delta for a team given expected vs actual score (1, 0.5, 0)."""
    expected = 1.0 / (1.0 + 10.0 ** ((opp_elo - team_elo) / 400.0))
    return round(k * (score - expected))


class Database:
    """Thread-safe async SQLite wrapper using aiosqlite."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        # Called with (name, payload) when a debate or tournament changes state,
        # or when a mute ends. Every route to a change -- a button, a command, a timer running out --
        # goes through this class, so one hook here cannot miss one.
        self.on_event: Callable[[str, dict[str, Any]], None] | None = None

    async def connect(self) -> None:
        """Open the SQLite connection and ensure schema exists."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        # WAL + NORMAL is the standard durable-but-fast pairing; busy_timeout stops
        # a concurrent reader from raising "database is locked" outright.
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        await self._conn.execute("PRAGMA temp_store=MEMORY;")
        await self._create_schema()

    async def close(self) -> None:
        """Checkpoint the WAL and close the SQLite connection gracefully."""
        if self._conn is not None:
            try:
                await self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except Exception:  # pragma: no cover - best effort on shutdown
                log.debug("WAL checkpoint on shutdown failed", exc_info=True)
            await self._conn.close()
            self._conn = None

    def _announce(self, name: str, **payload: Any) -> None:
        """Tell the bot something changed. Never lets a listener break a write."""
        if self.on_event is None:
            return
        try:
            self.on_event(name, payload)
        except Exception:
            log.exception("A database event listener failed for %s", name)

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected.")
        return self._conn

    async def _create_schema(self) -> None:
        async with self._lock:
            await self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS guild_settings (
                    guild_id INTEGER PRIMARY KEY,
                    debate_channel_id INTEGER,
                    mod_log_channel_id INTEGER,
                    default_round_minutes INTEGER NOT NULL DEFAULT 5,
                    default_rounds INTEGER NOT NULL DEFAULT 3,
                    voting_minutes INTEGER NOT NULL DEFAULT 3
                );

                CREATE TABLE IF NOT EXISTS debates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    thread_id INTEGER,
                    message_id INTEGER,
                    panel_message_id INTEGER,
                    topic TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    creator_id INTEGER NOT NULL,
                    mode TEXT NOT NULL DEFAULT '1v1',
                    round_minutes INTEGER NOT NULL DEFAULT 5,
                    max_rounds INTEGER NOT NULL DEFAULT 3,
                    current_round INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'open',
                    round_ends_at REAL,
                    voting_ends_at REAL,
                    winner_side TEXT,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS debate_participants (
                    debate_id INTEGER NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('for', 'against')),
                    joined_at REAL NOT NULL,
                    PRIMARY KEY (debate_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS debate_votes (
                    debate_id INTEGER NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('for', 'against')),
                    voted_at REAL NOT NULL,
                    PRIMARY KEY (debate_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS user_stats (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    wins INTEGER NOT NULL DEFAULT 0,
                    losses INTEGER NOT NULL DEFAULT 0,
                    draws INTEGER NOT NULL DEFAULT 0,
                    debates_joined INTEGER NOT NULL DEFAULT 0,
                    votes_cast INTEGER NOT NULL DEFAULT 0,
                    elo INTEGER NOT NULL DEFAULT 1000,
                    current_streak INTEGER NOT NULL DEFAULT 0,
                    best_streak INTEGER NOT NULL DEFAULT 0,
                    favorite_topic TEXT NOT NULL DEFAULT 'Open Topics',
                    favorite_format TEXT NOT NULL DEFAULT '1v1',
                    provisional_matches INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS user_achievements (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT NOT NULL,
                    unlocked_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, user_id, code)
                );

                CREATE TABLE IF NOT EXISTS seasons (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    season_number INTEGER NOT NULL DEFAULT 1,
                    name TEXT NOT NULL,
                    started_at REAL NOT NULL,
                    ends_at REAL,
                    active INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS topics_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    category TEXT NOT NULL,
                    motion TEXT NOT NULL,
                    difficulty TEXT NOT NULL DEFAULT 'intermediate',
                    format_name TEXT NOT NULL DEFAULT 'Oxford',
                    background TEXT NOT NULL DEFAULT '',
                    args_for_json TEXT NOT NULL DEFAULT '[]',
                    args_against_json TEXT NOT NULL DEFAULT '[]',
                    key_terms_json TEXT NOT NULL DEFAULT '[]',
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    is_live INTEGER NOT NULL DEFAULT 0,
                    sensitive INTEGER NOT NULL DEFAULT 0,
                    source_type TEXT NOT NULL DEFAULT 'random',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS topic_suggestions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    author_id INTEGER NOT NULL,
                    category TEXT NOT NULL,
                    motion TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    reviewer_id INTEGER,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS topic_schedules (
                    guild_id INTEGER NOT NULL,
                    schedule_kind TEXT NOT NULL CHECK(schedule_kind IN ('daily', 'weekly')),
                    last_period_key TEXT NOT NULL,
                    message_id INTEGER,
                    channel_id INTEGER,
                    thread_ids_json TEXT NOT NULL DEFAULT '{}',
                    archived INTEGER NOT NULL DEFAULT 0,
                    posted_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, schedule_kind)
                );

                CREATE TABLE IF NOT EXISTS search_usage (
                    period_month TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    last_search_at REAL NOT NULL DEFAULT 0,
                    daily_date TEXT NOT NULL DEFAULT '',
                    daily_count INTEGER NOT NULL DEFAULT 0,
                    monthly_total INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (period_month, user_id)
                );

                CREATE TABLE IF NOT EXISTS search_cache (
                    cache_key TEXT PRIMARY KEY,
                    response_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS debate_timers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER,
                    format_name TEXT NOT NULL,
                    phase_name TEXT NOT NULL,
                    seconds_left INTEGER NOT NULL,
                    paused INTEGER NOT NULL DEFAULT 0,
                    side TEXT NOT NULL DEFAULT 'For',
                    ends_at REAL,
                    warned_30 INTEGER NOT NULL DEFAULT 0,
                    warned_10 INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS judge_ballots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    debate_id INTEGER NOT NULL,
                    judge_id INTEGER NOT NULL,
                    for_score INTEGER NOT NULL,
                    against_score INTEGER NOT NULL,
                    winner_side TEXT NOT NULL,
                    feedback TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tournaments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    format_type TEXT NOT NULL DEFAULT 'single_elim',
                    debate_format TEXT NOT NULL DEFAULT 'Oxford',
                    status TEXT NOT NULL DEFAULT 'open',
                    current_round INTEGER NOT NULL DEFAULT 0,
                    winner_id INTEGER,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tournament_participants (
                    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    seed INTEGER NOT NULL DEFAULT 0,
                    points REAL NOT NULL DEFAULT 0,
                    wins INTEGER NOT NULL DEFAULT 0,
                    losses INTEGER NOT NULL DEFAULT 0,
                    eliminated INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (tournament_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS tournament_matches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
                    round_number INTEGER NOT NULL,
                    match_index INTEGER NOT NULL,
                    player1_id INTEGER NOT NULL,
                    player2_id INTEGER,
                    winner_id INTEGER,
                    thread_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending'
                );

                CREATE TABLE IF NOT EXISTS matchmaking_queue (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    format_name TEXT NOT NULL DEFAULT '1v1',
                    joined_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS debate_archives (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    debate_id INTEGER,
                    topic TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'open-topics',
                    format_name TEXT NOT NULL DEFAULT 'Oxford',
                    summary TEXT NOT NULL DEFAULT '',
                    winner_side TEXT NOT NULL DEFAULT 'draw',
                    channel_id INTEGER,
                    thread_id INTEGER,
                    archived_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_preferences (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    dm_reminders INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS polls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER,
                    question TEXT NOT NULL,
                    creator_id INTEGER NOT NULL,
                    options_json TEXT NOT NULL,
                    multi_select INTEGER NOT NULL DEFAULT 0,
                    ends_at REAL,
                    closed INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS poll_votes (
                    poll_id INTEGER NOT NULL REFERENCES polls(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL,
                    option_index INTEGER NOT NULL,
                    PRIMARY KEY (poll_id, user_id, option_index)
                );

                CREATE TABLE IF NOT EXISTS warnings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    moderator_id INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'general',
                    message_id INTEGER,
                    channel_id INTEGER,
                    evidence TEXT NOT NULL DEFAULT '',
                    severity INTEGER NOT NULL DEFAULT 0,
                    confidence REAL,
                    warning_number INTEGER NOT NULL DEFAULT 1,
                    active INTEGER NOT NULL DEFAULT 1,
                    expires_at REAL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS promotion_strikes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    strike_number INTEGER NOT NULL DEFAULT 1,
                    object_id TEXT NOT NULL DEFAULT '',
                    source_type TEXT NOT NULL DEFAULT 'message',
                    content_excerpt TEXT NOT NULL DEFAULT '',
                    action_taken TEXT NOT NULL DEFAULT 'final_warning',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tickets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    opener_id INTEGER NOT NULL,
                    ticket_type TEXT NOT NULL CHECK(ticket_type IN ('report', 'support')),
                    reported_user_id INTEGER,
                    claimed_by INTEGER,
                    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'closed')),
                    created_at REAL NOT NULL,
                    closed_at REAL
                );

                CREATE TABLE IF NOT EXISTS mutes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    moderator_id INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'escalation',
                    duration_hours INTEGER NOT NULL,
                    severity INTEGER NOT NULL DEFAULT 0,
                    trigger_warning_ids TEXT NOT NULL DEFAULT '[]',
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS muted_member_roles (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    role_ids_json TEXT NOT NULL,
                    saved_at REAL NOT NULL,
                    expires_at REAL,
                    PRIMARY KEY (guild_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS bans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    moderator_id INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    mute_count INTEGER NOT NULL DEFAULT 3,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS moderation_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER,
                    username TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    context_summary TEXT NOT NULL DEFAULT '',
                    severity INTEGER NOT NULL DEFAULT 0,
                    confidence REAL NOT NULL DEFAULT 0.0,
                    channel_id INTEGER,
                    message_id INTEGER,
                    evidence TEXT NOT NULL DEFAULT '',
                    dm_delivered INTEGER,
                    log_type TEXT NOT NULL DEFAULT 'general',
                    status TEXT NOT NULL DEFAULT 'completed',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS processed_events (
                    event_key TEXT PRIMARY KEY,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rank_messages (
                    message_id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    counted INTEGER NOT NULL DEFAULT 0,
                    classified_at REAL
                );
                CREATE TABLE IF NOT EXISTS deleted_rank_messages (
                    message_id INTEGER PRIMARY KEY,
                    deleted_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_rank_messages_user_created
                    ON rank_messages (user_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_rank_messages_points
                    ON rank_messages (user_id, created_at) WHERE counted = 1;

                CREATE TABLE IF NOT EXISTS rank_backfill_cursors (
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    after_message_id INTEGER NOT NULL DEFAULT 0,
                    complete INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    started_at REAL NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, channel_id)
                );

                CREATE TABLE IF NOT EXISTS migration_flags (
                    name TEXT PRIMARY KEY,
                    completed_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mute_strikes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    mute_id INTEGER,
                    created_at REAL NOT NULL,
                    expires_at REAL,
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS idx_mute_strikes_active
                    ON mute_strikes (guild_id, user_id, active, expires_at);

                CREATE TABLE IF NOT EXISTS moderation_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    moderator_id INTEGER,
                    message_id INTEGER,
                    channel_id INTEGER,
                    created_at REAL NOT NULL,
                    source TEXT NOT NULL DEFAULT 'bot'
                );
                CREATE INDEX IF NOT EXISTS idx_moderation_events_member
                    ON moderation_events (guild_id, user_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS rank_roles_backup (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    role_id INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, role_id)
                );

                CREATE TABLE IF NOT EXISTS guide_messages (
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    ordinal INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    content_hash TEXT NOT NULL,
                    PRIMARY KEY (guild_id, ordinal),
                    UNIQUE (message_id)
                );

                CREATE TABLE IF NOT EXISTS personal_voice_rooms (
                    owner_id INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL UNIQUE,
                    custom_name TEXT,
                    user_limit INTEGER NOT NULL DEFAULT 0,
                    locked INTEGER NOT NULL DEFAULT 0,
                    trusted_ids_json TEXT NOT NULL DEFAULT '[]',
                    banned_ids_json TEXT NOT NULL DEFAULT '[]',
                    muted_ids_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    panel_message_id INTEGER,
                    last_rename_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_voice_rooms_guild
                    ON personal_voice_rooms (guild_id, channel_id);

                CREATE TABLE IF NOT EXISTS personal_voice_settings (
                    owner_id INTEGER PRIMARY KEY,
                    guild_id INTEGER NOT NULL,
                    custom_name TEXT,
                    user_limit INTEGER NOT NULL DEFAULT 0,
                    locked INTEGER NOT NULL DEFAULT 0,
                    trusted_ids_json TEXT NOT NULL DEFAULT '[]',
                    banned_ids_json TEXT NOT NULL DEFAULT '[]',
                    muted_ids_json TEXT NOT NULL DEFAULT '[]',
                    last_rename_at REAL
                );

                CREATE TABLE IF NOT EXISTS voice_room_cooldowns (
                    guild_id INTEGER NOT NULL,
                    owner_id INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, owner_id)
                );

                CREATE TABLE IF NOT EXISTS voice_room_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_voice_room_events
                    ON voice_room_events (guild_id, channel_id, id DESC);

                CREATE TABLE IF NOT EXISTS nickname_changes (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    original_nickname TEXT,
                    allowed_name TEXT,
                    last_changed_name TEXT,
                    PRIMARY KEY (guild_id, user_id)
                );

                -- Every story URL the daily news digest has posted, so a
                -- run cannot repeat a story the server has already seen. Rows
                -- are pruned on write rather than kept forever.
                CREATE TABLE IF NOT EXISTS posted_news (
                    guild_id INTEGER NOT NULL,
                    url TEXT NOT NULL,
                    topic TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    posted_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, url)
                );
                CREATE INDEX IF NOT EXISTS idx_posted_news_time
                    ON posted_news (guild_id, posted_at);
                -- Voice participation credited toward ranks, one row per
                -- member per UTC day. Stored per day rather than as a running
                -- total so a daily cap costs no extra bookkeeping, and so a
                -- bad day's credit can be inspected or removed on its own.
                CREATE TABLE IF NOT EXISTS voice_activity (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    day TEXT NOT NULL,
                    seconds INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, user_id, day)
                );
                CREATE INDEX IF NOT EXISTS idx_voice_activity_user
                    ON voice_activity (user_id);

                -- Channels and messages this bot made or looks after itself,
                -- under a stable key. A channel the bot makes is usable the
                -- moment it exists, with no ID to copy into a settings file.
                CREATE TABLE IF NOT EXISTS server_objects (
                    guild_id INTEGER NOT NULL,
                    key TEXT NOT NULL,
                    object_id INTEGER NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, key)
                );

                -- The private channel each muted member has, and the message in
                -- it that shows the reason and the time left.
                CREATE TABLE IF NOT EXISTS muted_rooms (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER,
                    PRIMARY KEY (guild_id, user_id)
                );
                -- Channels that had to be hidden from one muted member by name,
                -- because the Muted role alone did not hide them. Kept so that
                -- exactly these are given back when the mute ends.
                CREATE TABLE IF NOT EXISTS muted_hidden_channels (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    was_allowed INTEGER NOT NULL,
                    PRIMARY KEY (guild_id, user_id, channel_id)
                );

                -- One row per /automate run, and one row per change it made.
                -- A step is written down BEFORE Discord is asked to make the
                -- change, so a run that is cut short can still be undone.
                CREATE TABLE IF NOT EXISTS automation_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    job_id TEXT NOT NULL,
                    started_by INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'running',
                    started_at REAL NOT NULL,
                    finished_at REAL
                );
                CREATE TABLE IF NOT EXISTS automation_steps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id INTEGER NOT NULL,
                    label TEXT NOT NULL,
                    undo_json TEXT NOT NULL,
                    undone INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_automation_steps_run
                    ON automation_steps (run_id);

                -- Last known use count of every invite. Discord never says
                -- which invite a member used, so it is worked out by comparing
                -- the counts from before and after they joined.
                CREATE TABLE IF NOT EXISTS invite_uses (
                    guild_id INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    uses INTEGER NOT NULL DEFAULT 0,
                    max_uses INTEGER NOT NULL DEFAULT 0,
                    inviter_id INTEGER,
                    inviter_name TEXT,
                    channel_id INTEGER,
                    expires_at REAL,
                    PRIMARY KEY (guild_id, code)
                );
                CREATE TABLE IF NOT EXISTS invite_snapshots (
                    guild_id INTEGER PRIMARY KEY,
                    taken_at REAL NOT NULL
                );

                -- One row per join, so a member who leaves and comes back
                -- keeps both visits.
                CREATE TABLE IF NOT EXISTS member_joins (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'unknown',
                    invite_code TEXT,
                    inviter_id INTEGER,
                    inviter_name TEXT,
                    invite_channel_id INTEGER,
                    candidates_json TEXT NOT NULL DEFAULT '[]',
                    joined_at REAL NOT NULL,
                    left_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_member_joins_user
                    ON member_joins (guild_id, user_id, id);
                CREATE INDEX IF NOT EXISTS idx_member_joins_inviter
                    ON member_joins (guild_id, inviter_id);

                -- Applications to host a Home Turf room.
                CREATE TABLE IF NOT EXISTS host_applications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    room_id INTEGER NOT NULL,
                    role_id INTEGER NOT NULL,
                    thread_id INTEGER,
                    message_id INTEGER,
                    answers_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'open',
                    allowed INTEGER NOT NULL DEFAULT 0,
                    decided_by INTEGER,
                    created_at REAL NOT NULL,
                    decided_at REAL
                );
                -- The database itself refuses a second open application for
                -- the same room, so a double click cannot create two.
                CREATE UNIQUE INDEX IF NOT EXISTS idx_host_applications_open
                    ON host_applications (guild_id, user_id, room_id)
                    WHERE status = 'open';

                -- A room host's voice mute belongs to that room only. Discord
                -- mutes the member everywhere, so the bot remembers which
                -- mutes came from a host and lifts them on the way out.
                CREATE TABLE IF NOT EXISTS host_mutes (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    room_id INTEGER NOT NULL,
                    host_id INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (guild_id, user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_debates_guild_status
                    ON debates (guild_id, status);
                CREATE INDEX IF NOT EXISTS idx_polls_closed_ends
                    ON polls (closed, ends_at);
                CREATE INDEX IF NOT EXISTS idx_warnings_guild_user
                    ON warnings (guild_id, user_id);
                CREATE INDEX IF NOT EXISTS idx_promotion_guild_user
                    ON promotion_strikes (guild_id, user_id);
                CREATE INDEX IF NOT EXISTS idx_tickets_open_lookup
                    ON tickets (guild_id, opener_id, ticket_type, status);
                CREATE INDEX IF NOT EXISTS idx_mutes_guild_user
                    ON mutes (guild_id, user_id);
                CREATE INDEX IF NOT EXISTS idx_bans_guild_user
                    ON bans (guild_id, user_id);
                CREATE INDEX IF NOT EXISTS idx_modlogs_guild_created
                    ON moderation_logs (guild_id, created_at DESC);
                """
            )
            await self._migrate_columns()
            # Existing databases may predate warnings.expires_at. Create this
            # index only after the column migration has run.
            await self.conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_warnings_active_expiry "
                "ON warnings (active, expires_at)"
            )
            await self.conn.commit()
            await self._wipe_legacy_rank_data_once()

    async def _wipe_legacy_rank_data_once(self) -> None:
        """Back up and retire only the previous ELO rank data once."""
        cur = await self.conn.execute(
            "SELECT 1 FROM migration_flags WHERE name = 'legacy_rank_data_wiped'"
        )
        if await cur.fetchone():
            return

        backup: dict[str, Any] = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "tables": {},
            "notes": [
                "Debate records and wins/losses were preserved.",
                "Prior rating history, ELO-derived rank achievements, and old ELO values were retired.",
            ],
        }
        cur = await self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'rating_history'"
        )
        if await cur.fetchone():
            table = "rating_history"
            cur = await self.conn.execute(f'SELECT * FROM "{table}"')
            backup["tables"][table] = [dict(row) for row in await cur.fetchall()]
        cur = await self.conn.execute(
            "SELECT guild_id, user_id, elo FROM user_stats ORDER BY guild_id, user_id"
        )
        backup["tables"]["user_stats_elo"] = [dict(row) for row in await cur.fetchall()]
        cur = await self.conn.execute(
            "SELECT * FROM user_achievements WHERE code IN ('orator_tier', 'grandmaster')"
        )
        backup["tables"]["elo_rank_achievements"] = [dict(row) for row in await cur.fetchall()]

        try:
            backup_dir = Path.cwd() / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            backup_path = backup_dir / f"rank_data_{stamp}.json"
            suffix = 1
            while backup_path.exists():
                backup_path = backup_dir / f"rank_data_{stamp}_{suffix}.json"
                suffix += 1
            backup_path.write_text(json.dumps(backup, indent=2), encoding="utf-8")
        except OSError:
            log.exception("Could not back up previous rank data; leaving it untouched")
            return

        try:
            await self.conn.execute("DROP TABLE IF EXISTS rating_history")
            await self.conn.execute("UPDATE user_stats SET elo = 1000")
            await self.conn.execute(
                "DELETE FROM user_achievements WHERE code IN ('orator_tier', 'grandmaster')"
            )
            await self.conn.execute(
                "INSERT INTO migration_flags (name, completed_at) VALUES (?, ?)",
                ("legacy_rank_data_wiped", time.time()),
            )
            await self.conn.commit()
        except Exception:
            log.exception("Could not complete one-time rank migration; rolling back")
            await self.conn.rollback()

    async def _migrate_columns(self) -> None:
        """Add new columns safely to pre-existing SQLite databases."""
        migrations: dict[str, dict[str, str]] = {
            "guild_settings": {
                "ai_mod_enabled": "INTEGER NOT NULL DEFAULT 1",
                "ai_sensitivity": "TEXT NOT NULL DEFAULT 'balanced'",
                "ai_confidence_threshold": "REAL",
            },
            "warnings": {
                "username": "TEXT NOT NULL DEFAULT ''",
                "category": "TEXT NOT NULL DEFAULT 'general'",
                "message_id": "INTEGER",
                "channel_id": "INTEGER",
                "evidence": "TEXT NOT NULL DEFAULT ''",
                "severity": "INTEGER NOT NULL DEFAULT 0",
                "confidence": "REAL",
                "warning_number": "INTEGER NOT NULL DEFAULT 1",
                "active": "INTEGER NOT NULL DEFAULT 1",
                "expires_at": "REAL",
            },
            "moderation_logs": {
                "log_type": "TEXT NOT NULL DEFAULT 'general'",
            },
            "user_stats": {
                "current_streak": "INTEGER NOT NULL DEFAULT 0",
                "best_streak": "INTEGER NOT NULL DEFAULT 0",
                "favorite_topic": "TEXT NOT NULL DEFAULT 'Open Topics'",
                "favorite_format": "TEXT NOT NULL DEFAULT '1v1'",
                "provisional_matches": "INTEGER NOT NULL DEFAULT 0",
            },
            "rank_backfill_cursors": {
                "started_at": "REAL NOT NULL DEFAULT 0",
            },
            "muted_member_roles": {
                "expires_at": "REAL",
                "muted_at": "REAL",
                "unmute_at": "REAL",
                "reason": "TEXT NOT NULL DEFAULT ''",
                "issuer_id": "INTEGER",
                "active": "INTEGER NOT NULL DEFAULT 1",
                # What the member is told. "reason" is for the server's audit
                # log and names the moderator. NULL: saved before this existed.
                "shown_reason": "TEXT",
            },
        }
        for table, columns in migrations.items():
            cur = await self.conn.execute(f"PRAGMA table_info({table})")
            existing = {row["name"] for row in await cur.fetchall()}
            for col_name, col_def in columns.items():
                if col_name not in existing:
                    await self.conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}"
                    )
        await self.conn.execute(
            "UPDATE muted_member_roles SET expires_at = saved_at + 86400, unmute_at = saved_at + 86400 "
            "WHERE expires_at IS NULL"
        )
        # Somebody who was already muted when shown_reason arrived. The text
        # left out is what an older version noted for a role given by hand.
        await self.conn.execute(
            "UPDATE muted_member_roles SET shown_reason = COALESCE((SELECT NULLIF(m.reason, "
            "'Muted role removed manually') FROM mutes m WHERE m.guild_id = muted_member_roles.guild_id "
            "AND m.user_id = muted_member_roles.user_id AND m.active = 1 ORDER BY m.id DESC LIMIT 1), '') "
            "WHERE active = 1 AND shown_reason IS NULL"
        )
        await self.conn.execute(
            "UPDATE warnings SET expires_at = created_at + 3600 WHERE expires_at IS NULL"
        )
        await self.conn.execute(
            "UPDATE warnings SET active = 0 WHERE active = 1 AND expires_at <= ?",
            (time.time(),),
        )

    # ------------------------------------------------------------------
    # Guild Settings
    # ------------------------------------------------------------------

    async def get_guild_settings(self, guild_id: int) -> dict[str, Any]:
        async with self._lock:
            await self.conn.execute(
                "INSERT OR IGNORE INTO guild_settings (guild_id) VALUES (?)",
                (guild_id,),
            )
            await self.conn.commit()
            cur = await self.conn.execute(
                "SELECT * FROM guild_settings WHERE guild_id = ?",
                (guild_id,),
            )
            row = await cur.fetchone()
            return dict(row)

    async def update_guild_settings(self, guild_id: int, **fields: Any) -> dict[str, Any]:
        allowed = {
            "debate_channel_id",
            "mod_log_channel_id",
            "default_round_minutes",
            "default_rounds",
            "voting_minutes",
            "ai_mod_enabled",
            "ai_sensitivity",
            "ai_confidence_threshold",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        await self.get_guild_settings(guild_id)
        if updates:
            set_clause = ", ".join(f"{col} = ?" for col in updates)
            values = [*updates.values(), guild_id]
            async with self._lock:
                await self.conn.execute(
                    f"UPDATE guild_settings SET {set_clause} WHERE guild_id = ?",
                    values,
                )
                await self.conn.commit()
        return await self.get_guild_settings(guild_id)

    # ------------------------------------------------------------------
    # Debates
    # ------------------------------------------------------------------

    async def create_debate(
        self,
        guild_id: int,
        channel_id: int,
        topic: str,
        creator_id: int,
        mode: str = "1v1",
        round_minutes: int = 5,
        max_rounds: int = 3,
        description: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT INTO debates (
                    guild_id, channel_id, topic, description, creator_id,
                    mode, round_minutes, max_rounds, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (
                    guild_id,
                    channel_id,
                    topic,
                    description,
                    creator_id,
                    mode,
                    round_minutes,
                    max_rounds,
                    now,
                ),
            )
            debate_id = cur.lastrowid
            await self.conn.commit()
        debate = await self.get_debate(debate_id)
        self._announce("debate_opened", debate=debate)
        return debate  # type: ignore[return-value]

    async def get_debate(self, debate_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute("SELECT * FROM debates WHERE id = ?", (debate_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def set_debate_messages(
        self,
        debate_id: int,
        message_id: int | None = None,
        thread_id: int | None = None,
        panel_message_id: int | None = None,
    ) -> None:
        updates: dict[str, Any] = {}
        if message_id is not None:
            updates["message_id"] = message_id
        if thread_id is not None:
            updates["thread_id"] = thread_id
        if panel_message_id is not None:
            updates["panel_message_id"] = panel_message_id
        if not updates:
            return
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        async with self._lock:
            await self.conn.execute(
                f"UPDATE debates SET {set_clause} WHERE id = ?",
                [*updates.values(), debate_id],
            )
            await self.conn.commit()

    async def list_debates(
        self, guild_id: int, status: str | None = None, limit: int = 10
    ) -> list[dict[str, Any]]:
        if status:
            cur = await self.conn.execute(
                """
                SELECT * FROM debates
                WHERE guild_id = ? AND status = ?
                ORDER BY created_at DESC LIMIT ?
                """,
                (guild_id, status, limit),
            )
        else:
            cur = await self.conn.execute(
                """
                SELECT * FROM debates
                WHERE guild_id = ? AND status IN ('open', 'active', 'voting')
                ORDER BY created_at DESC LIMIT ?
                """,
                (guild_id, limit),
            )
        rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def get_participants(self, debate_id: int) -> dict[str, list[int]]:
        cur = await self.conn.execute(
            """
            SELECT user_id, side FROM debate_participants
            WHERE debate_id = ? ORDER BY joined_at ASC
            """,
            (debate_id,),
        )
        rows = await cur.fetchall()
        sides: dict[str, list[int]] = {"for": [], "against": []}
        for r in rows:
            sides[r["side"]].append(r["user_id"])
        return sides

    async def join_debate(
        self, debate_id: int, user_id: int, side: str
    ) -> tuple[bool, str]:
        """Add or switch a user's side in an open debate."""
        if side not in ("for", "against"):
            return False, "Invalid side."

        async with self._lock:
            cur = await self.conn.execute(
                "SELECT status, mode FROM debates WHERE id = ?", (debate_id,)
            )
            debate = await cur.fetchone()
            if not debate:
                return False, "Debate no longer exists."
            if debate["status"] != "open":
                return False, "Signups are closed because the debate has already started."

            cur = await self.conn.execute(
                "SELECT side FROM debate_participants WHERE debate_id = ? AND user_id = ?",
                (debate_id, user_id),
            )
            existing = await cur.fetchone()
            if existing and existing["side"] == side:
                return False, f"You are already on the **{side.upper()}** side."

            cap = MODE_CAPACITY.get(debate["mode"])
            if cap is not None:
                cur = await self.conn.execute(
                    "SELECT COUNT(*) AS cnt FROM debate_participants WHERE debate_id = ? AND side = ?",
                    (debate_id, side),
                )
                cnt = (await cur.fetchone())["cnt"]
                if cnt >= cap:
                    return (
                        False,
                        f"The **{side.upper()}** side is full ({cnt}/{cap}) for this `{debate['mode']}` debate.",
                    )

            now = time.time()
            await self.conn.execute(
                """
                INSERT INTO debate_participants (debate_id, user_id, side, joined_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(debate_id, user_id) DO UPDATE SET
                    side = excluded.side,
                    joined_at = excluded.joined_at
                """,
                (debate_id, user_id, side, now),
            )
            await self.conn.commit()
            verb = "switched to" if existing else "joined"
            return True, f"You {verb} the **{side.upper()}** side!"

    async def leave_debate(self, debate_id: int, user_id: int) -> tuple[bool, str]:
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT status FROM debates WHERE id = ?", (debate_id,)
            )
            debate = await cur.fetchone()
            if not debate:
                return False, "Debate no longer exists."
            if debate["status"] != "open":
                return False, "You cannot leave after the debate has started."

            cur = await self.conn.execute(
                "DELETE FROM debate_participants WHERE debate_id = ? AND user_id = ?",
                (debate_id, user_id),
            )
            await self.conn.commit()
            if cur.rowcount == 0:
                return False, "You are not signed up for this debate."
            return True, "You left the debate lineup."

    async def start_debate(self, debate_id: int) -> tuple[bool, str, dict[str, Any] | None]:
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT * FROM debates WHERE id = ?", (debate_id,)
            )
            row = await cur.fetchone()
            if not row:
                return False, "Debate not found.", None
            if row["status"] != "open":
                return False, "This debate has already started or ended.", None

            cur = await self.conn.execute(
                "SELECT side, user_id FROM debate_participants WHERE debate_id = ?",
                (debate_id,),
            )
            parts = await cur.fetchall()
            for_count = sum(1 for p in parts if p["side"] == "for")
            against_count = sum(1 for p in parts if p["side"] == "against")
            if for_count == 0 or against_count == 0:
                return (
                    False,
                    "At least 1 debater is required on **both** FOR and AGAINST sides before starting.",
                    None,
                )

            round_ends_at = time.time() + (row["round_minutes"] * 60)
            await self.conn.execute(
                """
                UPDATE debates
                SET status = 'active', current_round = 1, round_ends_at = ?
                WHERE id = ?
                """,
                (round_ends_at, debate_id),
            )
            for p in parts:
                await self._ensure_user_stats(row["guild_id"], p["user_id"])
                await self.conn.execute(
                    """
                    UPDATE user_stats SET debates_joined = debates_joined + 1
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (row["guild_id"], p["user_id"]),
                )
            await self.conn.commit()

        updated = await self.get_debate(debate_id)
        self._announce("debate_started", debate=updated)
        return True, "Debate started!", updated

    async def advance_round(
        self, debate_id: int, voting_minutes: int = 3
    ) -> tuple[str, dict[str, Any] | None]:
        """Advance to next round or transition to voting if at max_rounds.

        Returns tuple (outcome_state, updated_debate) where outcome_state is
        'next_round', 'voting', or 'invalid'.
        """
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT * FROM debates WHERE id = ?", (debate_id,)
            )
            row = await cur.fetchone()
            if not row or row["status"] != "active":
                return "invalid", None

            now = time.time()
            if row["current_round"] < row["max_rounds"]:
                next_round = row["current_round"] + 1
                round_ends_at = now + (row["round_minutes"] * 60)
                await self.conn.execute(
                    """
                    UPDATE debates
                    SET current_round = ?, round_ends_at = ?
                    WHERE id = ?
                    """,
                    (next_round, round_ends_at, debate_id),
                )
                await self.conn.commit()
                outcome = "next_round"
            else:
                voting_ends_at = now + (voting_minutes * 60)
                await self.conn.execute(
                    """
                    UPDATE debates
                    SET status = 'voting', round_ends_at = NULL, voting_ends_at = ?
                    WHERE id = ?
                    """,
                    (voting_ends_at, debate_id),
                )
                await self.conn.commit()
                outcome = "voting"

        return outcome, await self.get_debate(debate_id)

    async def start_voting(
        self, debate_id: int, voting_minutes: int = 3
    ) -> dict[str, Any] | None:
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT status FROM debates WHERE id = ?", (debate_id,)
            )
            row = await cur.fetchone()
            if not row or row["status"] not in ("active", "open"):
                return None
            voting_ends_at = time.time() + (voting_minutes * 60)
            await self.conn.execute(
                """
                UPDATE debates
                SET status = 'voting', round_ends_at = NULL, voting_ends_at = ?
                WHERE id = ?
                """,
                (voting_ends_at, debate_id),
            )
            await self.conn.commit()
        return await self.get_debate(debate_id)

    async def cast_debate_vote(
        self, debate_id: int, user_id: int, side: str
    ) -> tuple[bool, str]:
        if side not in ("for", "against"):
            return False, "Invalid vote choice."

        async with self._lock:
            cur = await self.conn.execute(
                "SELECT guild_id, status FROM debates WHERE id = ?", (debate_id,)
            )
            debate = await cur.fetchone()
            if not debate:
                return False, "Debate not found."
            if debate["status"] != "voting":
                return False, "Voting is not currently open for this debate."

            cur = await self.conn.execute(
                "SELECT 1 FROM debate_participants WHERE debate_id = ? AND user_id = ?",
                (debate_id, user_id),
            )
            if await cur.fetchone():
                return False, "Debaters cannot vote in their own debate."

            cur = await self.conn.execute(
                "SELECT side FROM debate_votes WHERE debate_id = ? AND user_id = ?",
                (debate_id, user_id),
            )
            existing = await cur.fetchone()
            if existing and existing["side"] == side:
                return False, f"Your vote is already on **{side.upper()}**."

            now = time.time()
            await self.conn.execute(
                """
                INSERT INTO debate_votes (debate_id, user_id, side, voted_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(debate_id, user_id) DO UPDATE SET
                    side = excluded.side,
                    voted_at = excluded.voted_at
                """,
                (debate_id, user_id, side, now),
            )
            if not existing:
                await self._ensure_user_stats(debate["guild_id"], user_id)
                await self.conn.execute(
                    """
                    UPDATE user_stats SET votes_cast = votes_cast + 1
                    WHERE guild_id = ? AND user_id = ?
                    """,
                    (debate["guild_id"], user_id),
                )
            await self.conn.commit()
            verb = "switched your vote to" if existing else "voted"
            return True, f"You {verb} **{side.upper()}**!"

    async def get_vote_counts(self, debate_id: int) -> dict[str, int]:
        cur = await self.conn.execute(
            """
            SELECT side, COUNT(*) AS cnt
            FROM debate_votes WHERE debate_id = ?
            GROUP BY side
            """,
            (debate_id,),
        )
        rows = await cur.fetchall()
        counts = {"for": 0, "against": 0}
        for r in rows:
            counts[r["side"]] = r["cnt"]
        return counts

    async def cancel_debate(self, debate_id: int) -> dict[str, Any] | None:
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT status FROM debates WHERE id = ?", (debate_id,)
            )
            row = await cur.fetchone()
            if not row or row["status"] in ("finished", "cancelled"):
                return None
            await self.conn.execute(
                """
                UPDATE debates
                SET status = 'cancelled', round_ends_at = NULL, voting_ends_at = NULL
                WHERE id = ?
                """,
                (debate_id,),
            )
            await self.conn.commit()
        debate = await self.get_debate(debate_id)
        self._announce("debate_cancelled", debate=debate)
        return debate

    async def finish_debate(
        self, debate_id: int, forced_winner: str | None = None
    ) -> tuple[dict[str, Any] | None, dict[str, int], dict[int, int]]:
        """Close a debate, compute winner, and update ELO/stats.

        Returns (debate, vote_counts, elo_deltas_by_user_id).
        """
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT * FROM debates WHERE id = ?", (debate_id,)
            )
            debate = await cur.fetchone()
            if not debate or debate["status"] in ("finished", "cancelled"):
                return None, {"for": 0, "against": 0}, {}

            cur = await self.conn.execute(
                "SELECT side, COUNT(*) AS cnt FROM debate_votes WHERE debate_id = ? GROUP BY side",
                (debate_id,),
            )
            vote_rows = await cur.fetchall()
            counts = {"for": 0, "against": 0}
            for vr in vote_rows:
                counts[vr["side"]] = vr["cnt"]

            if forced_winner in ("for", "against", "draw"):
                winner_side = forced_winner
            elif counts["for"] > counts["against"]:
                winner_side = "for"
            elif counts["against"] > counts["for"]:
                winner_side = "against"
            else:
                winner_side = "draw"

            cur = await self.conn.execute(
                "SELECT user_id, side FROM debate_participants WHERE debate_id = ?",
                (debate_id,),
            )
            parts = await cur.fetchall()
            for_ids = [p["user_id"] for p in parts if p["side"] == "for"]
            against_ids = [p["user_id"] for p in parts if p["side"] == "against"]

            elo_deltas: dict[int, int] = {}
            unlocked: list[dict[str, Any]] = []
            guild_id = debate["guild_id"]

            if for_ids and against_ids:
                for uid in for_ids + against_ids:
                    await self._ensure_user_stats(guild_id, uid)

                placeholders = ",".join("?" for _ in (for_ids + against_ids))
                cur = await self.conn.execute(
                    f"SELECT user_id, elo FROM user_stats WHERE guild_id = ? AND user_id IN ({placeholders})",
                    [guild_id, *for_ids, *against_ids],
                )
                elo_map = {r["user_id"]: r["elo"] for r in await cur.fetchall()}

                avg_for = sum(elo_map[u] for u in for_ids) / len(for_ids)
                avg_against = sum(elo_map[u] for u in against_ids) / len(against_ids)

                if winner_side == "for":
                    for_score, against_score = 1.0, 0.0
                elif winner_side == "against":
                    for_score, against_score = 0.0, 1.0
                else:
                    for_score, against_score = 0.5, 0.5

                for_delta = compute_elo_delta(avg_for, avg_against, for_score)
                against_delta = compute_elo_delta(avg_against, avg_for, against_score)

                for uid in for_ids:
                    elo_deltas[uid] = for_delta
                    unlocked += await self._apply_match_result(
                        guild_id, uid, for_score, max(100, elo_map[uid] + for_delta)
                    )
                for uid in against_ids:
                    elo_deltas[uid] = against_delta
                    unlocked += await self._apply_match_result(
                        guild_id, uid, against_score, max(100, elo_map[uid] + against_delta)
                    )

            await self.conn.execute(
                """
                UPDATE debates
                SET status = 'finished', winner_side = ?,
                    round_ends_at = NULL, voting_ends_at = NULL
                WHERE id = ?
                """,
                (winner_side, debate_id),
            )
            await self.conn.commit()

        finished = await self.get_debate(debate_id)
        self._announce(
            "debate_finished", debate=finished, votes=dict(counts), rating_changes=dict(elo_deltas)
        )
        for achievement in unlocked:
            self._announce("achievement_unlocked", **achievement)
        return finished, counts, elo_deltas

    async def get_due_round_debates(self, now: float | None = None) -> list[dict[str, Any]]:
        ts = now if now is not None else time.time()
        cur = await self.conn.execute(
            """
            SELECT * FROM debates
            WHERE status = 'active' AND round_ends_at IS NOT NULL AND round_ends_at <= ?
            """,
            (ts,),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_due_voting_debates(self, now: float | None = None) -> list[dict[str, Any]]:
        ts = now if now is not None else time.time()
        cur = await self.conn.execute(
            """
            SELECT * FROM debates
            WHERE status = 'voting' AND voting_ends_at IS NOT NULL AND voting_ends_at <= ?
            """,
            (ts,),
        )
        return [dict(r) for r in await cur.fetchall()]

    # ------------------------------------------------------------------
    # Stats & Leaderboard
    # ------------------------------------------------------------------

    async def _ensure_user_stats(self, guild_id: int, user_id: int) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO user_stats (guild_id, user_id) VALUES (?, ?)",
            (guild_id, user_id),
        )

    async def _apply_match_result(
        self, guild_id: int, user_id: int, score: float, new_elo: int
    ) -> list[dict[str, Any]]:
        """Write one result into a member's record. Returns what it unlocked."""
        now = time.time()
        if score == 1.0:
            await self.conn.execute(
                """
                UPDATE user_stats
                SET wins = wins + 1,
                    elo = ?,
                    current_streak = current_streak + 1,
                    best_streak = MAX(best_streak, current_streak + 1),
                    provisional_matches = provisional_matches + 1
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_elo, guild_id, user_id),
            )
        elif score == 0.0:
            await self.conn.execute(
                """
                UPDATE user_stats
                SET losses = losses + 1,
                    elo = ?,
                    current_streak = 0,
                    provisional_matches = provisional_matches + 1
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_elo, guild_id, user_id),
            )
        else:
            await self.conn.execute(
                """
                UPDATE user_stats
                SET draws = draws + 1,
                    elo = ?,
                    provisional_matches = provisional_matches + 1
                WHERE guild_id = ? AND user_id = ?
                """,
                (new_elo, guild_id, user_id),
            )
        # Unlock debate activity milestones in DB.
        cur = await self.conn.execute(
            "SELECT wins, best_streak, debates_joined FROM user_stats WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        st = await cur.fetchone()
        unlocked: list[dict[str, Any]] = []
        if st:
            milestones = [
                (st["wins"] >= 1, "first_win", "First Victory", "Won your first debate."),
                (st["best_streak"] >= 3, "streak_3", "On Fire", "Reached a 3-win streak."),
                (st["debates_joined"] >= 5, "veteran_5", "Regular Debater", "Joined 5 debates."),
            ]
            for cond, code, title, desc in milestones:
                if cond:
                    cur = await self.conn.execute(
                        """
                        INSERT OR IGNORE INTO user_achievements (guild_id, user_id, code, title, description, unlocked_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (guild_id, user_id, code, title, desc, now),
                    )
                    if cur.rowcount > 0:
                        unlocked.append(dict(
                            guild_id=guild_id, user_id=user_id, code=code, title=title, description=desc,
                        ))
        return unlocked

    async def get_user_achievements(
        self, guild_id: int, user_id: int
    ) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            """
            SELECT * FROM user_achievements
            WHERE guild_id = ? AND user_id = ?
            ORDER BY unlocked_at DESC
            """,
            (guild_id, user_id),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def award_achievement(
        self, guild_id: int, user_id: int, code: str, title: str, description: str
    ) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT OR IGNORE INTO user_achievements (guild_id, user_id, code, title, description, unlocked_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (guild_id, user_id, code, title, description, time.time()),
            )
            await self.conn.commit()
            new = cur.rowcount > 0
        if new:
            self._announce(
                "achievement_unlocked", guild_id=guild_id, user_id=user_id, code=code, title=title,
                description=description,
            )
        return new

    async def get_head_to_head(
        self, guild_id: int, user_a: int, user_b: int
    ) -> dict[str, int]:
        cur = await self.conn.execute(
            """
            SELECT d.winner_side, pa.side AS side_a, pb.side AS side_b
            FROM debates d
            JOIN debate_participants pa ON pa.debate_id = d.id AND pa.user_id = ?
            JOIN debate_participants pb ON pb.debate_id = d.id AND pb.user_id = ?
            WHERE d.guild_id = ? AND d.status = 'finished' AND pa.side != pb.side
            """,
            (user_a, user_b, guild_id),
        )
        a_wins = b_wins = draws = 0
        for row in await cur.fetchall():
            w = row["winner_side"]
            if w == row["side_a"]:
                a_wins += 1
            elif w == row["side_b"]:
                b_wins += 1
            else:
                draws += 1
        return {
            "a_wins": a_wins,
            "b_wins": b_wins,
            "draws": draws,
            "total": a_wins + b_wins + draws,
        }

    async def get_or_create_active_season(self, guild_id: int) -> dict[str, Any]:
        """The season running now. One that has reached its end hands over to the next."""
        async with self._lock:
            now = time.time()
            cur = await self.conn.execute(
                "SELECT * FROM seasons WHERE guild_id = ? AND active = 1 ORDER BY id DESC LIMIT 1",
                (guild_id,),
            )
            row = await cur.fetchone()
            if row is not None and (row["ends_at"] is None or row["ends_at"] > now):
                return dict(row)

            number, started_at = 1, now
            if row is not None:
                # Back to back, however long nobody asked: a season that ended
                # while the bot was off still ends on its own date.
                number, started_at = int(row["season_number"]) + 1, float(row["ends_at"])
                while started_at + SEASON_SECONDS <= now:
                    number, started_at = number + 1, started_at + SEASON_SECONDS
                await self.conn.execute(
                    "UPDATE seasons SET active = 0 WHERE guild_id = ?", (guild_id,)
                )
            cur = await self.conn.execute(
                """
                INSERT INTO seasons (guild_id, season_number, name, started_at, ends_at, active)
                VALUES (?, ?, ?, ?, ?, 1)
                """,
                (guild_id, number, f"Season {number}", started_at, started_at + SEASON_SECONDS),
            )
            sid = cur.lastrowid
            await self.conn.commit()
            cur = await self.conn.execute("SELECT * FROM seasons WHERE id = ?", (sid,))
            return dict(await cur.fetchone())

    async def get_user_stats(self, guild_id: int, user_id: int) -> dict[str, Any]:
        async with self._lock:
            await self._ensure_user_stats(guild_id, user_id)
            await self.conn.commit()
        cur = await self.conn.execute(
            "SELECT * FROM user_stats WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        row = await cur.fetchone()
        return dict(row)

    async def list_debate_records(self, guild_id: int) -> list[dict[str, Any]]:
        """Everybody who has taken part in a debate, with their record."""
        cur = await self.conn.execute(
            """SELECT user_id, wins, losses, draws, debates_joined FROM user_stats
            WHERE guild_id = ? AND debates_joined + wins + losses + draws > 0""",
            (guild_id,),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def list_member_debates(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        """Every finished debate a member argued in, newest first, with the outcome for them."""
        cur = await self.conn.execute(
            """SELECT d.id, d.topic, d.mode, d.created_at, d.winner_side, p.side,
                      (SELECT group_concat(o.user_id) FROM debate_participants o
                        WHERE o.debate_id = d.id AND o.side != p.side) AS opponents
            FROM debates d JOIN debate_participants p ON p.debate_id = d.id
            WHERE d.guild_id = ? AND p.user_id = ? AND d.status = 'finished'
            ORDER BY d.created_at DESC, d.id DESC""",
            (guild_id, user_id),
        )
        debates = []
        for row in await cur.fetchall():
            debate = dict(row)
            debate["opponents"] = [int(uid) for uid in (row["opponents"] or "").split(",") if uid]
            debate["result"] = (
                "win" if row["winner_side"] == row["side"]
                else "loss" if row["winner_side"] in ("for", "against")
                else "draw"
            )
            debates.append(debate)
        return debates

    async def create_poll(
        self,
        guild_id: int,
        channel_id: int,
        question: str,
        creator_id: int,
        options: list[str],
        multi_select: bool = False,
        duration_minutes: int | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        ends_at = now + (duration_minutes * 60) if duration_minutes else None
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT INTO polls (
                    guild_id, channel_id, question, creator_id,
                    options_json, multi_select, ends_at, closed, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    guild_id,
                    channel_id,
                    question,
                    creator_id,
                    json.dumps(options),
                    int(multi_select),
                    ends_at,
                    now,
                ),
            )
            poll_id = cur.lastrowid
            await self.conn.commit()
        return await self.get_poll(poll_id)  # type: ignore[return-value]

    async def set_poll_message(self, poll_id: int, message_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE polls SET message_id = ? WHERE id = ?",
                (message_id, poll_id),
            )
            await self.conn.commit()

    async def get_poll(self, poll_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute("SELECT * FROM polls WHERE id = ?", (poll_id,))
        row = await cur.fetchone()
        if not row:
            return None
        data = dict(row)
        data["options"] = json.loads(data["options_json"])
        data["multi_select"] = bool(data["multi_select"])
        data["closed"] = bool(data["closed"])
        return data

    async def toggle_poll_vote(
        self, poll_id: int, user_id: int, option_index: int
    ) -> tuple[bool, str]:
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT options_json, multi_select, closed FROM polls WHERE id = ?",
                (poll_id,),
            )
            poll = await cur.fetchone()
            if not poll:
                return False, "Poll not found."
            if poll["closed"]:
                return False, "This poll is closed."

            options = json.loads(poll["options_json"])
            if option_index < 0 or option_index >= len(options):
                return False, "Invalid poll option."

            cur = await self.conn.execute(
                "SELECT option_index FROM poll_votes WHERE poll_id = ? AND user_id = ?",
                (poll_id, user_id),
            )
            existing = {r["option_index"] for r in await cur.fetchall()}

            if option_index in existing:
                await self.conn.execute(
                    "DELETE FROM poll_votes WHERE poll_id = ? AND user_id = ? AND option_index = ?",
                    (poll_id, user_id, option_index),
                )
                await self.conn.commit()
                return True, f"Removed your vote for **{options[option_index]}**."

            if not poll["multi_select"] and existing:
                await self.conn.execute(
                    "DELETE FROM poll_votes WHERE poll_id = ? AND user_id = ?",
                    (poll_id, user_id),
                )

            await self.conn.execute(
                "INSERT INTO poll_votes (poll_id, user_id, option_index) VALUES (?, ?, ?)",
                (poll_id, user_id, option_index),
            )
            await self.conn.commit()
            return True, f"Voted for **{options[option_index]}**!"

    async def get_poll_results(self, poll_id: int, num_options: int) -> tuple[list[int], int]:
        counts = [0] * num_options
        cur = await self.conn.execute(
            "SELECT option_index, COUNT(*) AS cnt FROM poll_votes WHERE poll_id = ? GROUP BY option_index",
            (poll_id,),
        )
        for r in await cur.fetchall():
            idx = r["option_index"]
            if 0 <= idx < num_options:
                counts[idx] = r["cnt"]

        cur = await self.conn.execute(
            "SELECT COUNT(DISTINCT user_id) AS voters FROM poll_votes WHERE poll_id = ?",
            (poll_id,),
        )
        voters = (await cur.fetchone())["voters"]
        return counts, voters

    async def close_poll(self, poll_id: int) -> dict[str, Any] | None:
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE polls SET closed = 1 WHERE id = ? AND closed = 0",
                (poll_id,),
            )
            await self.conn.commit()
            if cur.rowcount == 0:
                return None
        return await self.get_poll(poll_id)

    async def get_due_polls(self, now: float | None = None) -> list[dict[str, Any]]:
        ts = now if now is not None else time.time()
        cur = await self.conn.execute(
            "SELECT id FROM polls WHERE closed = 0 AND ends_at IS NOT NULL AND ends_at <= ?",
            (ts,),
        )
        rows = await cur.fetchall()
        polls: list[dict[str, Any]] = []
        for r in rows:
            p = await self.get_poll(r["id"])
            if p:
                polls.append(p)
        return polls

    # ------------------------------------------------------------------
    # Moderation Warnings, Escalation (3 Warnings -> Mute, 3 Mutes -> Ban)
    # ------------------------------------------------------------------

    async def claim_event_once(self, event_key: str) -> bool:
        """Atomically record an event key; returns False if already processed."""
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT OR IGNORE INTO processed_events (event_key, created_at) VALUES (?, ?)",
                (event_key, time.time()),
            )
            await self.conn.commit()
            return cur.rowcount > 0

    async def expire_warnings(self, now: float | None = None) -> int:
        """Deactivate any active warnings whose individual 60-minute window has passed."""
        ts = now if now is not None else time.time()
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE warnings SET active = 0 WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
                (ts,),
            )
            await self.conn.commit()
            return cur.rowcount

    async def add_warning(
        self,
        guild_id: int,
        user_id: int,
        moderator_id: int,
        reason: str,
        *,
        username: str = "",
        category: str = "general",
        message_id: int | None = None,
        channel_id: int | None = None,
        evidence: str = "",
        severity: int = 0,
        confidence: float | None = None,
        warning_active_minutes: int = 60,
        member_already_muted: bool = False,
        issued_at: float | None = None,
    ) -> int:
        """Record a warning with its own expiry and return the member's active count."""
        now = issued_at if issued_at is not None else time.time()
        expires_at = now + (warning_active_minutes * 60)
        async with self._lock:
            await self.conn.execute(
                "UPDATE warnings SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
                (guild_id, user_id, now),
            )
            cur = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM warnings WHERE guild_id = ? AND user_id = ? AND active = 1",
                (guild_id, user_id),
            )
            active_before = (await cur.fetchone())["cnt"]
            warning_number = active_before + 1
            await self.conn.execute(
                """
                INSERT INTO warnings (
                    guild_id, user_id, username, moderator_id, reason, category,
                    message_id, channel_id, evidence, severity, confidence,
                    warning_number, active, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    guild_id,
                    user_id,
                    username,
                    moderator_id,
                    reason,
                    category,
                    message_id,
                    channel_id,
                    evidence,
                    severity,
                    confidence,
                    warning_number,
                    expires_at,
                    now,
                ),
            )
            await self.conn.commit()
            return warning_number

    async def record_warning_with_escalation(
        self,
        *,
        guild_id: int,
        user_id: int,
        username: str,
        moderator_id: int,
        reason: str,
        category: str,
        message_id: int | None = None,
        channel_id: int | None = None,
        evidence: str = "",
        severity: int = 50,
        confidence: float | None = None,
        event_key: str | None = None,
        warnings_before_mute: int = 3,
        warning_active_minutes: int = 60,
        issued_at: float | None = None,
        member_already_muted: bool = False,
    ) -> dict[str, Any]:
        """Atomically record a rolling-window warning and compute the 3-warning mute escalation.

        When ``member_already_muted`` is true the member is serving an active role
        mute, so the warning is recorded without stacking a second mute on top of it.
        """
        now = issued_at if issued_at is not None else time.time()
        expires_at = now + (warning_active_minutes * 60)
        async with self._lock:
            if event_key:
                cur = await self.conn.execute(
                    "INSERT OR IGNORE INTO processed_events (event_key, created_at) VALUES (?, ?)",
                    (event_key, now),
                )
                if cur.rowcount == 0:
                    await self.conn.commit()
                    return {"duplicate": True}

            # Expire any prior warnings whose individual window has passed (never extend them)
            await self.conn.execute(
                "UPDATE warnings SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
                (guild_id, user_id, now),
            )

            cur = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM warnings WHERE guild_id = ? AND user_id = ? AND active = 1",
                (guild_id, user_id),
            )
            active_before = (await cur.fetchone())["cnt"]
            warning_number = active_before + 1

            cur = await self.conn.execute(
                """
                INSERT INTO warnings (
                    guild_id, user_id, username, moderator_id, reason, category,
                    message_id, channel_id, evidence, severity, confidence,
                    warning_number, active, expires_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    guild_id,
                    user_id,
                    username,
                    moderator_id,
                    reason,
                    category,
                    message_id,
                    channel_id,
                    evidence,
                    severity,
                    confidence,
                    warning_number,
                    expires_at,
                    now,
                ),
            )
            warning_id = cur.lastrowid

            cur = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM warnings WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            total_warnings = (await cur.fetchone())["cnt"]

            triggered_mute = False
            mute_id: int | None = None
            mute_duration_hours = 0
            triggered_ban = False
            active_warnings = warning_number

            if warning_number >= warnings_before_mute and not member_already_muted:
                cur = await self.conn.execute(
                    "SELECT id FROM warnings WHERE guild_id = ? AND user_id = ? AND active = 1 ORDER BY id ASC",
                    (guild_id, user_id),
                )
                cycle_ids = [r["id"] for r in await cur.fetchall()]

                triggered_mute = True

                # Role mutes all use a fixed 24-hour duration.
                mute_duration_hours = 24

                mute_reason = f"Reached {warnings_before_mute} active warnings (latest: {reason})"
                cur = await self.conn.execute(
                    """
                    INSERT INTO mutes (
                        guild_id, user_id, username, moderator_id, reason, category,
                        duration_hours, severity, trigger_warning_ids, active, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        guild_id,
                        user_id,
                        username,
                        moderator_id,
                        mute_reason,
                        category,
                        24,
                        severity,
                        json.dumps(cycle_ids),
                        now,
                    ),
                )
                mute_id = cur.lastrowid

            cur = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM mutes WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            total_mutes = int((await cur.fetchone())["cnt"])

            await self.conn.commit()

        return {
            "duplicate": False,
            "warning_id": warning_id,
            "warning_number": warning_number,
            "active_warnings": active_warnings,
            "total_warnings": total_warnings,
            "triggered_mute": triggered_mute,
            "mute_id": mute_id,
            "mute_duration_hours": mute_duration_hours,
            "total_mutes": total_mutes,
            "triggered_ban": triggered_ban,
            "ban_id": None,
        }

    async def record_direct_mute(
        self,
        *,
        guild_id: int,
        user_id: int,
        username: str,
        moderator_id: int,
        reason: str,
        category: str,
        severity: int = 0,
    ) -> dict[str, Any]:
        """Record a direct/manual 24-hour role mute and its strike."""
        now = time.time()
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT INTO mutes (
                    guild_id, user_id, username, moderator_id, reason, category,
                    duration_hours, severity, trigger_warning_ids, active, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', 1, ?)
                """,
                (
                    guild_id,
                    user_id,
                    username,
                    moderator_id,
                    reason,
                    category,
                    24,
                    severity,
                    now,
                ),
            )
            mute_id = cur.lastrowid
            await self.conn.execute(
                "INSERT INTO mute_strikes (guild_id, user_id, mute_id, created_at, expires_at, active) "
                "VALUES (?, ?, ?, ?, NULL, 1)",
                (guild_id, user_id, mute_id, now),
            )
            cur = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM mutes WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            total_mutes = (await cur.fetchone())["cnt"]

            await self.conn.commit()
        return {
            "mute_id": mute_id,
            "total_mutes": total_mutes,
            "triggered_ban": False,
            "ban_id": None,
        }


    async def get_promotion_strikes(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM promotion_strikes WHERE guild_id = ? AND user_id = ? ORDER BY created_at DESC",
            (guild_id, user_id),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_warnings(
        self, guild_id: int, user_id: int, *, active_only: bool = False, now: float | None = None
    ) -> list[dict[str, Any]]:
        ts = now if now is not None else time.time()
        if active_only:
            cur = await self.conn.execute(
                """
                SELECT * FROM warnings
                WHERE guild_id = ? AND user_id = ? AND active = 1
                  AND (expires_at IS NULL OR expires_at > ?)
                ORDER BY created_at DESC
                """,
                (guild_id, user_id, ts),
            )
        else:
            cur = await self.conn.execute(
                """
                SELECT * FROM warnings
                WHERE guild_id = ? AND user_id = ?
                ORDER BY created_at DESC
                """,
                (guild_id, user_id),
            )
        rows = [dict(r) for r in await cur.fetchall()]
        for row in rows:
            if row.get("expires_at") is not None and row["expires_at"] <= ts:
                row["active"] = 0
        return rows

    async def clear_warnings(
        self, guild_id: int, user_id: int, *, active_only: bool = False
    ) -> int:
        """Deactivate warnings while preserving the permanent warning history."""
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE warnings SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1",
                (guild_id, user_id),
            )
            await self.conn.commit()
            return cur.rowcount

    async def get_mutes(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            """
            SELECT * FROM mutes
            WHERE guild_id = ? AND user_id = ?
            ORDER BY created_at DESC
            """,
            (guild_id, user_id),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def save_muted_member_roles(
        self,
        guild_id: int,
        user_id: int,
        role_ids: list[int],
        *,
        expires_at: float,
        reason: str = "",
        shown_reason: str = "",
        issuer_id: int | None = None,
    ) -> bool:
        """Save the pre-mute assignable roles once with this mute's expiry and reason.

        ``shown_reason`` is what the member is told; ``reason`` is for staff.
        """
        now = time.time()
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT active FROM muted_member_roles WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            existing = await cur.fetchone()
            if existing and existing["active"]:
                await self.conn.commit()
                return False
            if existing:
                await self.conn.execute(
                    """UPDATE muted_member_roles SET role_ids_json = ?, saved_at = ?, expires_at = ?,
                    muted_at = ?, unmute_at = ?, reason = ?, shown_reason = ?, issuer_id = ?, active = 1
                    WHERE guild_id = ? AND user_id = ?""",
                    (json.dumps(role_ids), now, expires_at, now, expires_at, reason[:500], shown_reason[:500],
                     issuer_id, guild_id, user_id),
                )
                inserted = True
            else:
                cur = await self.conn.execute(
                    """INSERT INTO muted_member_roles (
                    guild_id, user_id, role_ids_json, saved_at, expires_at,
                    muted_at, unmute_at, reason, shown_reason, issuer_id, active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)""",
                    (guild_id, user_id, json.dumps(role_ids), now, expires_at, now, expires_at, reason[:500],
                     shown_reason[:500], issuer_id),
                )
                inserted = cur.rowcount > 0
            await self.conn.commit()
            return inserted

    async def set_muted_member_expiry(
        self, guild_id: int, user_id: int, expires_at: float
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE muted_member_roles SET expires_at = ? WHERE guild_id = ? AND user_id = ?",
                (expires_at, guild_id, user_id),
            )
            await self.conn.commit()

    async def get_muted_member_expiry(
        self, guild_id: int, user_id: int
    ) -> float | None:
        cur = await self.conn.execute(
            "SELECT expires_at FROM muted_member_roles WHERE guild_id = ? AND user_id = ? AND active = 1",
            (guild_id, user_id),
        )
        row = await cur.fetchone()
        return float(row["expires_at"]) if row and row["expires_at"] is not None else None

    async def get_expired_muted_members(
        self, now: float | None = None
    ) -> list[dict[str, int]]:
        ts = now if now is not None else time.time()
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT guild_id, user_id FROM muted_member_roles WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
                (ts,),
            )
            return [dict(row) for row in await cur.fetchall()]

    async def get_muted_member_roles(
        self, guild_id: int, user_id: int
    ) -> list[int] | None:
        cur = await self.conn.execute(
            "SELECT role_ids_json FROM muted_member_roles WHERE guild_id = ? AND user_id = ? AND active = 1",
            (guild_id, user_id),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        try:
            return [int(role_id) for role_id in json.loads(row["role_ids_json"])]
        except (TypeError, ValueError, json.JSONDecodeError):
            return []

    async def clear_muted_member_roles(self, guild_id: int, user_id: int) -> None:
        """Mark the current role snapshot inactive while retaining its audit record."""
        async with self._lock:
            await self.conn.execute(
                "UPDATE muted_member_roles SET active = 0 WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            await self.conn.commit()
        self._announce("mute_changed", guild_id=guild_id, user_id=user_id)

    async def get_active_mute(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM muted_member_roles WHERE guild_id = ? AND user_id = ? AND active = 1",
            (guild_id, user_id),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    # -- the channel each muted member has to themselves --

    async def list_muted_people(self, guild_id: int) -> list[int]:
        """Everybody who is muted, or was and still has something to be put back."""
        cur = await self.conn.execute(
            "SELECT user_id FROM muted_member_roles WHERE guild_id = ? AND active = 1 "
            "UNION SELECT user_id FROM muted_rooms WHERE guild_id = ? "
            "UNION SELECT user_id FROM muted_hidden_channels WHERE guild_id = ?",
            (guild_id, guild_id, guild_id),
        )
        return [int(row["user_id"]) for row in await cur.fetchall()]

    async def get_muted_room(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM muted_rooms WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def save_muted_room(
        self, guild_id: int, user_id: int, channel_id: int, message_id: int | None = None
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                "INSERT OR REPLACE INTO muted_rooms (guild_id, user_id, channel_id, message_id) VALUES (?, ?, ?, ?)",
                (guild_id, user_id, channel_id, message_id),
            )
            await self.conn.commit()

    async def delete_muted_room(self, guild_id: int, user_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "DELETE FROM muted_rooms WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
            )
            await self.conn.commit()

    async def add_muted_hidden_channel(
        self, guild_id: int, user_id: int, channel_id: int, *, was_allowed: bool
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                "INSERT OR REPLACE INTO muted_hidden_channels (guild_id, user_id, channel_id, was_allowed) "
                "VALUES (?, ?, ?, ?)",
                (guild_id, user_id, channel_id, int(was_allowed)),
            )
            await self.conn.commit()

    async def list_muted_hidden_channels(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT channel_id, was_allowed FROM muted_hidden_channels WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        return [dict(row) for row in await cur.fetchall()]

    async def delete_muted_hidden_channel(self, guild_id: int, user_id: int, channel_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "DELETE FROM muted_hidden_channels WHERE guild_id = ? AND user_id = ? AND channel_id = ?",
                (guild_id, user_id, channel_id),
            )
            await self.conn.commit()

    async def end_active_mutes(self, guild_id: int, user_id: int) -> None:
        """Mark role mutes as ended while keeping them in the moderation history."""
        async with self._lock:
            await self.conn.execute(
                "UPDATE mutes SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1",
                (guild_id, user_id),
            )
            await self.conn.commit()

    async def get_bans(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            """
            SELECT * FROM bans
            WHERE guild_id = ? AND user_id = ?
            ORDER BY created_at DESC
            """,
            (guild_id, user_id),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_user_punishment_summary(
        self, guild_id: int, user_id: int, now: float | None = None
    ) -> dict[str, int]:
        ts = now if now is not None else time.time()
        cur = await self.conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM warnings
            WHERE guild_id = ? AND user_id = ? AND active = 1
              AND (expires_at IS NULL OR expires_at > ?)
            """,
            (guild_id, user_id, ts),
        )
        active_warnings = (await cur.fetchone())["cnt"]

        cur = await self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM warnings WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        total_warnings = (await cur.fetchone())["cnt"]

        cur = await self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM mutes WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        total_mutes = (await cur.fetchone())["cnt"]

        cur = await self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM bans WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        total_bans = (await cur.fetchone())["cnt"]

        cur = await self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM promotion_strikes WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        promotion_strikes = (await cur.fetchone())["cnt"]

        return {
            "active_warnings": active_warnings,
            "total_warnings": total_warnings,
            "total_mutes": total_mutes,
            "total_bans": total_bans,
            "promotion_strikes": promotion_strikes,
        }

    async def log_moderation_event(
        self,
        *,
        guild_id: int,
        user_id: int | None,
        username: str,
        action: str,
        category: str = "",
        reason: str = "",
        context_summary: str = "",
        severity: int = 0,
        confidence: float = 0.0,
        channel_id: int | None = None,
        message_id: int | None = None,
        evidence: str = "",
        dm_delivered: bool | None = None,
        log_type: str = "general",
        status: str = "completed",
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT INTO moderation_logs (
                    guild_id, user_id, username, action, category, reason,
                    context_summary, severity, confidence, channel_id,
                    message_id, evidence, dm_delivered, log_type, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    user_id,
                    username,
                    action,
                    category,
                    reason,
                    context_summary,
                    severity,
                    confidence,
                    channel_id,
                    message_id,
                    evidence,
                    None if dm_delivered is None else int(dm_delivered),
                    log_type,
                    status,
                    time.time(),
                ),
            )
            await self.conn.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def get_moderation_log(self, log_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM moderation_logs WHERE id = ?", (log_id,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def update_moderation_log_status(self, log_id: int, status: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE moderation_logs SET status = ? WHERE id = ?",
                (status, log_id),
            )
            await self.conn.commit()

    # ------------------------------------------------------------------
    # Tickets (Report & Support)
    # ------------------------------------------------------------------

    async def get_open_ticket(
        self, guild_id: int, opener_id: int, ticket_type: str
    ) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            """
            SELECT * FROM tickets
            WHERE guild_id = ? AND opener_id = ? AND ticket_type = ? AND status = 'open'
            ORDER BY id DESC LIMIT 1
            """,
            (guild_id, opener_id, ticket_type),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def get_ticket_by_channel(self, channel_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM tickets WHERE channel_id = ? ORDER BY id DESC LIMIT 1",
            (channel_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def create_ticket(
        self,
        *,
        guild_id: int,
        channel_id: int,
        opener_id: int,
        ticket_type: str,
        reported_user_id: int | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT INTO tickets (
                    guild_id, channel_id, opener_id, ticket_type,
                    reported_user_id, status, created_at
                ) VALUES (?, ?, ?, ?, ?, 'open', ?)
                """,
                (guild_id, channel_id, opener_id, ticket_type, reported_user_id, now),
            )
            tid = cur.lastrowid
            await self.conn.commit()
        cur = await self.conn.execute("SELECT * FROM tickets WHERE id = ?", (tid,))
        return dict(await cur.fetchone())

    async def claim_ticket(self, channel_id: int, staff_id: int) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                """
                UPDATE tickets SET claimed_by = ?
                WHERE channel_id = ? AND status = 'open' AND claimed_by IS NULL
                """,
                (staff_id, channel_id),
            )
            await self.conn.commit()
            return cur.rowcount > 0

    async def close_ticket(self, channel_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                """
                UPDATE tickets SET status = 'closed', closed_at = ?
                WHERE channel_id = ? AND status = 'open'
                """,
                (time.time(), channel_id),
            )
            await self.conn.commit()

    # ------------------------------------------------------------------
    # Topics, Search Cache/Budget, Schedules
    # ------------------------------------------------------------------

    async def save_topic_history(
        self,
        *,
        guild_id: int,
        category: str,
        motion: str,
        difficulty: str = "intermediate",
        format_name: str = "Oxford",
        background: str = "",
        args_for: list[str] | None = None,
        args_against: list[str] | None = None,
        key_terms: list[str] | None = None,
        sources: list[dict[str, Any]] | None = None,
        is_live: bool = False,
        sensitive: bool = False,
        source_type: str = "random",
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT INTO topics_history (
                    guild_id, category, motion, difficulty, format_name, background,
                    args_for_json, args_against_json, key_terms_json, sources_json,
                    is_live, sensitive, source_type, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    category,
                    motion,
                    difficulty,
                    format_name,
                    background,
                    json.dumps(args_for or []),
                    json.dumps(args_against or []),
                    json.dumps(key_terms or []),
                    json.dumps(sources or []),
                    int(is_live),
                    int(sensitive),
                    source_type,
                    time.time(),
                ),
            )
            await self.conn.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def get_recent_motions(self, guild_id: int, limit: int = 30) -> list[str]:
        cur = await self.conn.execute(
            "SELECT motion FROM topics_history WHERE guild_id = ? ORDER BY id DESC LIMIT ?",
            (guild_id, limit),
        )
        return [r["motion"] for r in await cur.fetchall()]

    async def get_topic_history_rows(self, guild_id: int, limit: int = 15) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM topics_history WHERE guild_id = ? ORDER BY id DESC LIMIT ?",
            (guild_id, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_topic_by_id(self, topic_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute("SELECT * FROM topics_history WHERE id = ?", (topic_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def create_topic_suggestion(
        self, guild_id: int, author_id: int, category: str, motion: str, reason: str
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT INTO topic_suggestions (guild_id, author_id, category, motion, reason, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                (guild_id, author_id, category, motion, reason, time.time()),
            )
            await self.conn.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def update_topic_suggestion(
        self, suggestion_id: int, status: str, reviewer_id: int
    ) -> dict[str, Any] | None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE topic_suggestions SET status = ?, reviewer_id = ? WHERE id = ?",
                (status, reviewer_id, suggestion_id),
            )
            await self.conn.commit()
            cur = await self.conn.execute(
                "SELECT * FROM topic_suggestions WHERE id = ?", (suggestion_id,)
            )
            row = await cur.fetchone()
            return dict(row) if row else None

    async def get_topic_schedule(self, guild_id: int, schedule_kind: str) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM topic_schedules WHERE guild_id = ? AND schedule_kind = ?",
            (guild_id, schedule_kind),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def upsert_topic_schedule(
        self,
        *,
        guild_id: int,
        schedule_kind: str,
        last_period_key: str,
        message_id: int,
        channel_id: int,
        thread_ids: dict[str, int] | None = None,
        archived: bool = False,
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                """
                INSERT INTO topic_schedules (
                    guild_id, schedule_kind, last_period_key, message_id, channel_id,
                    thread_ids_json, archived, posted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, schedule_kind) DO UPDATE SET
                    last_period_key = excluded.last_period_key,
                    message_id = excluded.message_id,
                    channel_id = excluded.channel_id,
                    thread_ids_json = excluded.thread_ids_json,
                    archived = excluded.archived,
                    posted_at = excluded.posted_at
                """,
                (
                    guild_id,
                    schedule_kind,
                    last_period_key,
                    message_id,
                    channel_id,
                    json.dumps(thread_ids or {}),
                    int(archived),
                    time.time(),
                ),
            )
            await self.conn.commit()

    async def get_search_cache(self, cache_key: str, max_age_seconds: int) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT response_json, created_at FROM search_cache WHERE cache_key = ?",
            (cache_key,),
        )
        row = await cur.fetchone()
        if not row or (time.time() - row["created_at"]) > max_age_seconds:
            return None
        return json.loads(row["response_json"])

    async def set_search_cache(self, cache_key: str, payload: dict[str, Any]) -> None:
        async with self._lock:
            await self.conn.execute(
                """
                INSERT INTO search_cache (cache_key, response_json, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    response_json = excluded.response_json,
                    created_at = excluded.created_at
                """,
                (cache_key, json.dumps(payload), time.time()),
            )
            await self.conn.commit()

    async def check_and_consume_search_quota(
        self,
        *,
        user_id: int,
        period_month: str,
        today_str: str,
        cooldown_seconds: int,
        daily_cap: int,
        is_scheduled: bool = False,
    ) -> tuple[bool, str]:
        """Apply the per-member search cooldown and daily cap, then record the use.

        Web search is keyless, so there is no paid monthly budget to protect --
        these limits exist only to stop one member spamming the endpoints.
        Scheduled daily/weekly posts bypass both.
        """
        now = time.time()
        async with self._lock:
            if not is_scheduled:
                cur = await self.conn.execute(
                    "SELECT * FROM search_usage WHERE period_month = ? AND user_id = ?",
                    (period_month, user_id),
                )
                row = await cur.fetchone()
                if row:
                    if cooldown_seconds > 0 and (now - row["last_search_at"]) < cooldown_seconds:
                        wait_s = int(cooldown_seconds - (now - row["last_search_at"])) + 1
                        return False, f"Search cooldown active ({wait_s}s remaining)."
                    day_cnt = row["daily_count"] if row["daily_date"] == today_str else 0
                    if day_cnt >= daily_cap:
                        return False, f"Daily web-search limit ({daily_cap}/day) reached."

            await self.conn.execute(
                """
                INSERT INTO search_usage (period_month, user_id, last_search_at, daily_date, daily_count, monthly_total)
                VALUES (?, ?, ?, ?, 1, 1)
                ON CONFLICT(period_month, user_id) DO UPDATE SET
                    last_search_at = excluded.last_search_at,
                    daily_count = CASE
                        WHEN search_usage.daily_date = excluded.daily_date THEN search_usage.daily_count + 1
                        ELSE 1
                    END,
                    daily_date = excluded.daily_date,
                    monthly_total = search_usage.monthly_total + 1
                """,
                (period_month, user_id, now, today_str),
            )
            await self.conn.commit()
            return True, "OK"

    # ------------------------------------------------------------------
    # Timers, Ballots, Tournaments, Matchmaking & Archives
    # ------------------------------------------------------------------

    async def create_or_update_timer(
        self,
        *,
        guild_id: int,
        channel_id: int,
        message_id: int | None,
        format_name: str,
        phase_name: str,
        seconds_left: int,
        paused: bool = False,
        side: str = "For",
    ) -> dict[str, Any]:
        now = time.time()
        ends_at = None if paused else now + seconds_left
        async with self._lock:
            await self.conn.execute("DELETE FROM debate_timers WHERE channel_id = ?", (channel_id,))
            cur = await self.conn.execute(
                """
                INSERT INTO debate_timers (
                    guild_id, channel_id, message_id, format_name, phase_name,
                    seconds_left, paused, side, ends_at, warned_30, warned_10, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?)
                """,
                (guild_id, channel_id, message_id, format_name, phase_name, seconds_left, int(paused), side, ends_at, now),
            )
            tid = cur.lastrowid
            await self.conn.commit()
            cur = await self.conn.execute("SELECT * FROM debate_timers WHERE id = ?", (tid,))
            return dict(await cur.fetchone())

    async def get_timer_by_channel(self, channel_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute("SELECT * FROM debate_timers WHERE channel_id = ?", (channel_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def list_active_timers(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM debate_timers WHERE paused = 0")
        return [dict(r) for r in await cur.fetchall()]

    async def delete_timer(self, timer_id: int) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM debate_timers WHERE id = ?", (timer_id,))
            await self.conn.commit()

    # ------------------------------------------------------------------
    # Daily news digest
    # ------------------------------------------------------------------

    async def get_recent_news(self, guild_id: int, *, within_days: int = 7) -> dict[str, str]:
        """The headline of every link posted recently, so a digest does not repeat itself."""
        cutoff = time.time() - within_days * 86400
        async with self._lock:
            cur = await self._conn.execute(
                "SELECT url, title FROM posted_news WHERE guild_id = ? AND posted_at >= ?",
                (guild_id, cutoff),
            )
            rows = await cur.fetchall()
        return {row[0]: row[1] or "" for row in rows}

    async def record_posted_news(
        self, guild_id: int, items: list[tuple[str, str, str]], *, keep_days: int = 30
    ) -> int:
        """Record posted stories as ``(url, topic, title)`` and prune old rows.

        Pruning happens here rather than on a timer so the table stays bounded
        without needing its own background task.
        """
        if not items:
            return 0
        now = time.time()
        async with self._lock:
            await self._conn.executemany(
                """INSERT OR REPLACE INTO posted_news
                   (guild_id, url, topic, title, posted_at)
                   VALUES (?, ?, ?, ?, ?)""",
                [(guild_id, url, topic, title[:300], now) for url, topic, title in items],
            )
            await self._conn.execute(
                "DELETE FROM posted_news WHERE guild_id = ? AND posted_at < ?",
                (guild_id, now - keep_days * 86400),
            )
            await self._conn.commit()
        return len(items)

    async def mark_timer_warned(self, timer_id: int, threshold: int) -> None:
        """Flag a timer's 30s/10s warning as sent so it is announced only once."""
        column = "warned_30" if threshold == 30 else "warned_10"
        async with self._lock:
            await self.conn.execute(
                f"UPDATE debate_timers SET {column} = 1 WHERE id = ?", (timer_id,)
            )
            await self.conn.commit()

    # ------------------------------------------------------------------
    # Tournaments
    # ------------------------------------------------------------------

    async def tournament_signup(self, tournament_id: int, user_id: int) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT OR IGNORE INTO tournament_participants (tournament_id, user_id) VALUES (?, ?)",
                (tournament_id, user_id),
            )
            await self.conn.commit()
            return cur.rowcount > 0

    async def tournament_withdraw(self, tournament_id: int, user_id: int) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                "DELETE FROM tournament_participants WHERE tournament_id = ? AND user_id = ?",
                (tournament_id, user_id),
            )
            await self.conn.commit()
            return cur.rowcount > 0

    async def list_tournament_participants(
        self, tournament_id: int, *, active_only: bool = False
    ) -> list[dict[str, Any]]:
        """Everybody in a tournament, best first.

        Who is out follows from the record: one loss ends a single
        elimination run, two end a double elimination one. Nothing ever set
        the ``eliminated`` column, so a beaten player was paired again.
        """
        cur = await self.conn.execute(
            """SELECT p.*, CASE t.format_type WHEN 'single_elim' THEN 1 WHEN 'double_elim' THEN 2 END AS allowed
            FROM tournament_participants p JOIN tournaments t ON t.id = p.tournament_id
            WHERE p.tournament_id = ?
            ORDER BY p.points DESC, p.wins DESC, p.losses ASC, p.seed = 0, p.seed ASC, p.user_id ASC""",
            (tournament_id,),
        )
        rows = []
        for row in await cur.fetchall():
            person = dict(row)
            allowed = person.pop("allowed")
            if allowed is not None and person["losses"] >= allowed:
                person["eliminated"] = 1
            if not (active_only and person["eliminated"]):
                rows.append(person)
        return rows

    async def list_tournament_matches(self, tournament_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            """SELECT * FROM tournament_matches WHERE tournament_id = ?
            ORDER BY round_number ASC, match_index ASC, id ASC""",
            (tournament_id,),
        )
        return [dict(row) for row in await cur.fetchall()]

    async def set_tournament_seeds(
        self, tournament_id: int, seeded_user_ids: list[int]
    ) -> int:
        """Write 1-based seeds in the given order."""
        async with self._lock:
            for seed_index, user_id in enumerate(seeded_user_ids, start=1):
                await self.conn.execute(
                    "UPDATE tournament_participants SET seed = ? WHERE tournament_id = ? AND user_id = ?",
                    (seed_index, tournament_id, user_id),
                )
            await self.conn.commit()
            return len(seeded_user_ids)

    async def set_tournament_round(
        self, tournament_id: int, round_number: int, *, status: str = "active"
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE tournaments SET status = ?, current_round = ? WHERE id = ?",
                (status, round_number, tournament_id),
            )
            await self.conn.commit()
        self._announce("tournament_round", tournament=await self.get_tournament(tournament_id))

    async def create_tournament_match(
        self,
        *,
        tournament_id: int,
        round_number: int,
        match_index: int,
        player1_id: int,
        player2_id: int | None,
        thread_id: int | None = None,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                """INSERT INTO tournament_matches (
                    tournament_id, round_number, match_index, player1_id, player2_id, thread_id
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                (tournament_id, round_number, match_index, player1_id, player2_id, thread_id),
            )
            await self.conn.commit()
            return int(cur.lastrowid)

    async def get_tournament_match(self, match_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM tournament_matches WHERE id = ?", (match_id,)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def record_tournament_match_result(
        self, *, match_id: int, tournament_id: int, winner_id: int, loser_id: int | None
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE tournament_matches SET winner_id = ?, status = 'finished' WHERE id = ?",
                (winner_id, match_id),
            )
            await self.conn.execute(
                """UPDATE tournament_participants SET wins = wins + 1, points = points + 1
                WHERE tournament_id = ? AND user_id = ?""",
                (tournament_id, winner_id),
            )
            if loser_id:
                await self.conn.execute(
                    """UPDATE tournament_participants SET losses = losses + 1
                    WHERE tournament_id = ? AND user_id = ?""",
                    (tournament_id, loser_id),
                )
            await self.conn.commit()
        self._announce(
            "tournament_match_reported", tournament=await self.get_tournament(tournament_id),
            match_id=match_id, winner_id=winner_id, loser_id=loser_id,
        )

    async def finish_tournament(self, tournament_id: int, winner_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE tournaments SET status = 'finished', winner_id = ? WHERE id = ?",
                (winner_id, tournament_id),
            )
            await self.conn.commit()
        self._announce("tournament_finished", tournament=await self.get_tournament(tournament_id))

    async def get_tournament(self, tournament_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute("SELECT * FROM tournaments WHERE id = ?", (tournament_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------------------
    # Matchmaking
    # ------------------------------------------------------------------

    async def matchmaking_join(
        self, guild_id: int, user_id: int, format_name: str
    ) -> int | None:
        """Atomically enqueue and pair. Returns the opponent's id, or None if queued.

        Pairing happens inside the write lock so two members joining at the same
        moment can never both be handed the same opponent.
        """
        async with self._lock:
            cur = await self.conn.execute(
                """SELECT user_id FROM matchmaking_queue
                WHERE guild_id = ? AND user_id != ? AND format_name = ?
                ORDER BY joined_at ASC LIMIT 1""",
                (guild_id, user_id, format_name),
            )
            row = await cur.fetchone()
            if row is not None:
                opponent_id = int(row["user_id"])
                await self.conn.execute(
                    "DELETE FROM matchmaking_queue WHERE guild_id = ? AND user_id IN (?, ?)",
                    (guild_id, user_id, opponent_id),
                )
                await self.conn.commit()
                return opponent_id

            await self.conn.execute(
                """INSERT INTO matchmaking_queue (guild_id, user_id, format_name, joined_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET
                    format_name = excluded.format_name,
                    joined_at = excluded.joined_at""",
                (guild_id, user_id, format_name, time.time()),
            )
            await self.conn.commit()
            return None

    async def matchmaking_leave(self, guild_id: int, user_id: int) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                "DELETE FROM matchmaking_queue WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            await self.conn.commit()
            return cur.rowcount > 0

    async def save_judge_ballot(
        self, debate_id: int, judge_id: int, for_score: int, against_score: int, winner_side: str, feedback: str
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT INTO judge_ballots (debate_id, judge_id, for_score, against_score, winner_side, feedback, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (debate_id, judge_id, for_score, against_score, winner_side, feedback, time.time()),
            )
            await self.conn.commit()
            ballot_id = cur.lastrowid
        self._announce(
            "judge_ballot_saved", debate_id=debate_id, judge_id=judge_id,
            for_score=for_score, against_score=against_score, winner_side=winner_side,
        )
        return ballot_id  # type: ignore[return-value]

    async def create_tournament(
        self, guild_id: int, name: str, format_type: str, debate_format: str
    ) -> dict[str, Any]:
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT INTO tournaments (guild_id, name, format_type, debate_format, status, current_round, created_at)
                VALUES (?, ?, ?, ?, 'open', 0, ?)
                """,
                (guild_id, name, format_type, debate_format, time.time()),
            )
            tid = cur.lastrowid
            await self.conn.commit()
            cur = await self.conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,))
            tournament = dict(await cur.fetchone())
        self._announce("tournament_created", tournament=tournament)
        return tournament

    async def get_active_tournament(self, guild_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM tournaments WHERE guild_id = ? AND status IN ('open', 'active') ORDER BY id DESC LIMIT 1",
            (guild_id,),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def save_debate_archive(
        self,
        *,
        guild_id: int,
        debate_id: int | None,
        topic: str,
        category: str,
        format_name: str,
        summary: str,
        winner_side: str,
        channel_id: int | None,
        thread_id: int | None,
    ) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT INTO debate_archives (
                    guild_id, debate_id, topic, category, format_name, summary,
                    winner_side, channel_id, thread_id, archived_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (guild_id, debate_id, topic, category, format_name, summary, winner_side, channel_id, thread_id, time.time()),
            )
            await self.conn.commit()
            return cur.lastrowid  # type: ignore[return-value]

    async def search_archives(self, guild_id: int, query: str, limit: int = 10) -> list[dict[str, Any]]:
        like = f"%{query}%"
        cur = await self.conn.execute(
            """
            SELECT * FROM debate_archives
            WHERE guild_id = ? AND (topic LIKE ? OR category LIKE ? OR summary LIKE ?)
            ORDER BY archived_at DESC LIMIT ?
            """,
            (guild_id, like, like, like, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def set_dm_reminders(self, guild_id: int, user_id: int, enabled: bool) -> None:
        async with self._lock:
            await self.conn.execute(
                """
                INSERT INTO user_preferences (guild_id, user_id, dm_reminders)
                VALUES (?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET dm_reminders = excluded.dm_reminders
                """,
                (guild_id, user_id, int(enabled)),
            )
            await self.conn.commit()

    async def get_dm_reminders(self, guild_id: int, user_id: int) -> bool:
        cur = await self.conn.execute(
            "SELECT dm_reminders FROM user_preferences WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        row = await cur.fetchone()
        return bool(row["dm_reminders"]) if row else True

    # ------------------------------------------------------------------
    # Debate message progression
    # ------------------------------------------------------------------

    async def has_rank_message(self, message_id: int) -> bool:
        cur = await self.conn.execute(
            "SELECT 1 FROM rank_messages WHERE message_id = ?", (message_id,)
        )
        return await cur.fetchone() is not None

    async def save_rank_message(
        self,
        *,
        message_id: int,
        user_id: int,
        channel_id: int,
        created_at: float,
        counted: bool,
        classified_at: float | None = None,
    ) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                """INSERT OR IGNORE INTO rank_messages
                (message_id, user_id, channel_id, created_at, counted, classified_at)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    message_id,
                    user_id,
                    channel_id,
                    created_at,
                    int(counted),
                    classified_at if classified_at is not None else time.time(),
                ),
            )
            await self.conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Voice participation
    # ------------------------------------------------------------------

    async def add_voice_seconds(
        self, guild_id: int, user_id: int, seconds: int, *, day: str,
        daily_cap_seconds: int = 0,
    ) -> int:
        """Credit voice time for one member, returning the seconds actually added.

        The cap is applied here rather than by the caller so that it holds even
        if crediting is triggered from more than one place.
        """
        if seconds <= 0:
            return 0
        async with self._lock:
            cur = await self._conn.execute(
                "SELECT seconds FROM voice_activity "
                "WHERE guild_id = ? AND user_id = ? AND day = ?",
                (guild_id, user_id, day),
            )
            row = await cur.fetchone()
            already = int(row["seconds"]) if row else 0
            if daily_cap_seconds and already >= daily_cap_seconds:
                return 0
            if daily_cap_seconds:
                seconds = min(seconds, daily_cap_seconds - already)
            await self._conn.execute(
                """INSERT INTO voice_activity (guild_id, user_id, day, seconds, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(guild_id, user_id, day) DO UPDATE SET
                       seconds = seconds + excluded.seconds,
                       updated_at = excluded.updated_at""",
                (guild_id, user_id, day, seconds, time.time()),
            )
            await self._conn.commit()
        return seconds

    async def get_voice_seconds(self, user_id: int) -> int:
        """Total voice seconds ever credited to a member."""
        cur = await self._conn.execute(
            "SELECT COALESCE(SUM(seconds), 0) AS total FROM voice_activity WHERE user_id = ?",
            (user_id,),
        )
        return int((await cur.fetchone())["total"])

    async def get_voice_seconds_on(self, guild_id: int, user_id: int, day: str) -> int:
        cur = await self._conn.execute(
            "SELECT seconds FROM voice_activity WHERE guild_id = ? AND user_id = ? AND day = ?",
            (guild_id, user_id, day),
        )
        row = await cur.fetchone()
        return int(row["seconds"]) if row else 0

    async def get_rank_score(self, user_id: int, *, seconds_per_point: int = 300) -> int:
        """The number ranks are judged on: messages plus voice participation.

        Both feed one score so a member who mostly talks and a member who
        mostly types progress on the same ladder.
        """
        messages = await self.get_debate_message_count(user_id)
        if seconds_per_point <= 0:
            return messages
        return messages + await self.get_voice_seconds(user_id) // seconds_per_point

    async def begin_rank_rebuild(self, guild_id: int) -> None:
        """Have every channel read again from its first message.

        Nothing is deleted here. Each message replaces its own old verdict as
        it is read again, so nobody's points drop to zero while a rebuild is
        running. Voice credit is not touched: there is nothing to read again.
        """
        async with self._lock:
            await self.conn.execute(
                """UPDATE rank_backfill_cursors
                SET after_message_id = 0, complete = 0, started_at = ? WHERE guild_id = ?""",
                (time.time(), guild_id),
            )
            await self.conn.commit()

    async def save_rank_page(
        self,
        guild_id: int,
        channel_id: int,
        rows: list[tuple[int, int, float, bool]],
        *,
        read_up_to: int,
        started_at: float,
        per_minute: int,
    ) -> None:
        """Save one page of history, ``(message, author, time, counts)``, oldest first.

        The rows and the bookmark are saved together, so stopping at any point
        neither skips a message nor counts one twice. ``started_at`` is set
        when the channel is being read from the beginning: messages that were
        judged before are then judged again. When it is 0 the bot is only
        catching up, and what is already stored stays as it is.
        """
        on_repeat = (
            "DO UPDATE SET counted = excluded.counted, classified_at = excluded.classified_at"
            if started_at else "DO NOTHING"
        )
        now = time.time()
        async with self._lock:
            try:
                marks = ",".join("?" for _ in rows)
                cur = await self.conn.execute(
                    f"SELECT message_id FROM deleted_rank_messages WHERE message_id IN ({marks})",
                    [row[0] for row in rows],
                )
                deleted = {int(row["message_id"]) for row in await cur.fetchall()}
                for message_id, user_id, created_at, counts in rows:
                    if message_id in deleted:
                        continue  # gone again between being read and being saved
                    if counts:
                        cur = await self.conn.execute(
                            """SELECT COUNT(*) AS n FROM rank_messages
                            WHERE user_id = ? AND counted = 1 AND created_at >= ?
                              AND created_at <= ? AND message_id < ?""",
                            (user_id, created_at - 60, created_at, message_id),
                        )
                        counts = int((await cur.fetchone())["n"]) < per_minute
                    await self.conn.execute(
                        f"""INSERT INTO rank_messages
                        (message_id, user_id, channel_id, created_at, counted, classified_at)
                        VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(message_id) {on_repeat}""",
                        (message_id, user_id, channel_id, created_at, int(counts), now),
                    )
                await self._save_rank_cursor(guild_id, channel_id, read_up_to, started_at, complete=False)
                await self.conn.commit()
            except BaseException:
                await self.conn.rollback()
                raise

    async def finish_rank_channel(
        self, guild_id: int, channel_id: int, *, read_up_to: int, started_at: float
    ) -> None:
        """Mark a channel as fully read.

        After a read from the beginning, a stored message that did not turn
        up again no longer exists on Discord, so it stops counting.
        """
        async with self._lock:
            if started_at:
                await self.conn.execute(
                    """DELETE FROM rank_messages WHERE channel_id = ? AND message_id <= ?
                    AND COALESCE(classified_at, 0) < ?""",
                    (channel_id, read_up_to, started_at),
                )
            await self._save_rank_cursor(guild_id, channel_id, read_up_to, 0.0, complete=True)
            await self.conn.commit()

    async def drop_rank_channels(self, channel_ids: list[int]) -> int:
        """Forget what was counted in channels that do not count any more."""
        async with self._lock:
            removed = 0
            for channel_id in channel_ids:
                cur = await self.conn.execute(
                    "DELETE FROM rank_messages WHERE channel_id = ?", (channel_id,)
                )
                removed += cur.rowcount
                await self.conn.execute(
                    "DELETE FROM rank_backfill_cursors WHERE channel_id = ?", (channel_id,)
                )
            await self.conn.commit()
            return removed

    async def latest_rank_message_ids(self) -> dict[int, int]:
        """The newest message the bot has judged in each channel."""
        cur = await self.conn.execute(
            "SELECT channel_id, MAX(message_id) AS newest FROM rank_messages GROUP BY channel_id"
        )
        return {int(row["channel_id"]): int(row["newest"]) for row in await cur.fetchall()}

    async def is_rank_rebuild_unfinished(self, guild_id: int) -> bool:
        """Whether a read from the beginning was cut short, by a restart for example."""
        cur = await self.conn.execute(
            """SELECT 1 FROM rank_backfill_cursors
            WHERE guild_id = ? AND complete = 0 AND started_at > 0 LIMIT 1""",
            (guild_id,),
        )
        return await cur.fetchone() is not None

    async def moderated_message_ids(self, message_ids: list[int]) -> set[int]:
        """Which of these messages the moderation acted on."""
        if not message_ids:
            return set()
        marks = ",".join("?" for _ in message_ids)
        cur = await self.conn.execute(
            f"""SELECT message_id FROM warnings WHERE message_id IN ({marks}) UNION
            SELECT message_id FROM moderation_logs WHERE message_id IN ({marks})
              AND action NOT IN ('allow', 'ai_api_fail_open')""",
            [*message_ids, *message_ids],
        )
        return {int(row["message_id"]) for row in await cur.fetchall()}

    async def count_all_rank_messages(self) -> tuple[int, int]:
        """(rows stored, rows counted) -- progress readout for a recount."""
        cur = await self.conn.execute(
            "SELECT COUNT(*) AS total, "
            "COALESCE(SUM(CASE WHEN counted = 1 THEN 1 ELSE 0 END), 0) AS counted "
            "FROM rank_messages"
        )
        row = await cur.fetchone()
        return int(row["total"]), int(row["counted"])

    async def get_debate_message_count(self, user_id: int) -> int:
        cur = await self.conn.execute(
            "SELECT COUNT(*) AS total FROM rank_messages WHERE user_id = ? AND counted = 1",
            (user_id,),
        )
        return int((await cur.fetchone())["total"])

    async def count_rank_messages_since(self, user_id: int, since: float) -> int:
        cur = await self.conn.execute(
            "SELECT COUNT(*) AS total FROM rank_messages WHERE user_id = ? AND counted = 1 AND created_at >= ?",
            (user_id, since),
        )
        return int((await cur.fetchone())["total"])

    async def count_rank_messages_in_window(self, user_id: int, start: float, end: float) -> int:
        cur = await self.conn.execute(
            "SELECT COUNT(*) AS total FROM rank_messages WHERE user_id = ? AND counted = 1 AND created_at >= ? AND created_at < ?",
            (user_id, start, end),
        )
        return int((await cur.fetchone())["total"])

    async def is_message_moderated(self, message_id: int) -> bool:
        cur = await self.conn.execute(
            "SELECT 1 FROM warnings WHERE message_id = ? UNION ALL "
            "SELECT 1 FROM moderation_logs WHERE message_id = ? AND action NOT IN ('allow', 'ai_api_fail_open') LIMIT 1",
            (message_id, message_id),
        )
        return await cur.fetchone() is not None

    async def replace_muted_member_roles(
        self, guild_id: int, user_id: int, role_ids: list[int]
    ) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE muted_member_roles SET role_ids_json = ? WHERE guild_id = ? AND user_id = ? AND active = 1",
                (json.dumps(role_ids), guild_id, user_id),
            )
            await self.conn.commit()
            return cur.rowcount > 0

    async def get_ticket_channel_ids(self, guild_id: int) -> set[int]:
        cur = await self.conn.execute(
            "SELECT channel_id FROM tickets WHERE guild_id = ? AND status = 'open'", (guild_id,)
        )
        return {int(row["channel_id"]) for row in await cur.fetchall()}

    async def list_rank_activity(
        self, *, since: float | None = None, until: float | None = None
    ) -> list[dict[str, Any]]:
        """Counted messages and credited voice for everyone who has either.

        This is get_rank_score for the whole server in one query, so a
        leaderboard can never disagree with the score that grants the roles.
        With ``since`` only what happened from that moment on is included, and
        with ``until`` only what happened before it. Voice is kept per UTC day,
        so for voice the two are the start of a day.
        """
        start, end = since or 0.0, until or 253402300799.0      # the end of the year 9999
        first_day, day_after = (
            datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%d") for moment in (start, end)
        )
        cur = await self.conn.execute(
            """SELECT user_id, SUM(messages) AS messages, SUM(seconds) AS voice_seconds FROM (
                SELECT user_id, COUNT(*) AS messages, 0 AS seconds FROM rank_messages
                 WHERE counted = 1 AND created_at >= ? AND created_at < ? GROUP BY user_id
                UNION ALL
                SELECT user_id, 0, SUM(seconds) FROM voice_activity
                 WHERE day >= ? AND day < ? GROUP BY user_id
            ) GROUP BY user_id""",
            (start, end, first_day, day_after),
        )
        return [dict(row) for row in await cur.fetchall()]

    async def get_daily_activity(self, user_id: int, *, since: float) -> dict[str, dict[str, int]]:
        """One member's counted messages and voice seconds per UTC day."""
        days: dict[str, dict[str, int]] = {}
        cur = await self.conn.execute(
            """SELECT date(created_at, 'unixepoch') AS day, COUNT(*) AS n FROM rank_messages
            WHERE user_id = ? AND counted = 1 AND created_at >= ? GROUP BY day""",
            (user_id, since),
        )
        for row in await cur.fetchall():
            days.setdefault(row["day"], {"messages": 0, "voice_seconds": 0})["messages"] = int(row["n"])
        cur = await self.conn.execute(
            """SELECT day, SUM(seconds) AS n FROM voice_activity
            WHERE user_id = ? AND day >= ? GROUP BY day""",
            (user_id, datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%d")),
        )
        for row in await cur.fetchall():
            days.setdefault(row["day"], {"messages": 0, "voice_seconds": 0})["voice_seconds"] = int(row["n"])
        return days

    async def remove_rank_message(self, message_id: int) -> bool:
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE rank_messages SET counted = 0 WHERE message_id = ? AND counted = 1",
                (message_id,),
            )
            await self.conn.commit()
            return cur.rowcount > 0

    async def record_deleted_rank_messages(self, message_ids: list[int]) -> int:
        """Stop counting messages that were deleted. Returns how many had been stored."""
        async with self._lock:
            now, removed = time.time(), 0
            for message_id in message_ids:
                await self.conn.execute(
                    "INSERT OR IGNORE INTO deleted_rank_messages (message_id, deleted_at) VALUES (?, ?)",
                    (message_id, now),
                )
                cur = await self.conn.execute(
                    "DELETE FROM rank_messages WHERE message_id = ?", (message_id,)
                )
                removed += cur.rowcount
            await self.conn.commit()
            return removed

    async def is_rank_message_deleted(self, message_id: int) -> bool:
        cur = await self.conn.execute(
            "SELECT 1 FROM deleted_rank_messages WHERE message_id = ?", (message_id,)
        )
        return await cur.fetchone() is not None

    async def get_rank_cursor(self, guild_id: int, channel_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM rank_backfill_cursors WHERE guild_id = ? AND channel_id = ?",
            (guild_id, channel_id),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def _save_rank_cursor(
        self, guild_id: int, channel_id: int, after_message_id: int, started_at: float, *, complete: bool
    ) -> None:
        await self.conn.execute(
            """INSERT INTO rank_backfill_cursors
            (guild_id, channel_id, after_message_id, complete, updated_at, started_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                after_message_id = excluded.after_message_id,
                complete = excluded.complete,
                updated_at = excluded.updated_at,
                started_at = excluded.started_at""",
            (guild_id, channel_id, after_message_id, int(complete), time.time(), started_at),
        )

    async def open_rank_channel(
        self, guild_id: int, channel_id: int, *, after_message_id: int, started_at: float
    ) -> None:
        """Bookmark where reading a channel starts, so that it can be resumed."""
        async with self._lock:
            await self._save_rank_cursor(
                guild_id, channel_id, after_message_id, started_at, complete=False
            )
            await self.conn.commit()

    async def migration_flag_exists(self, name: str) -> bool:
        cur = await self.conn.execute("SELECT 1 FROM migration_flags WHERE name = ?", (name,))
        return await cur.fetchone() is not None

    async def set_migration_flag(self, name: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "INSERT OR IGNORE INTO migration_flags (name, completed_at) VALUES (?, ?)",
                (name, time.time()),
            )
            await self.conn.commit()

    async def add_rank_role_backup(self, guild_id: int, user_id: int, role_ids: list[int]) -> None:
        if not role_ids:
            return
        async with self._lock:
            await self.conn.executemany(
                "INSERT OR IGNORE INTO rank_roles_backup (guild_id, user_id, role_id) VALUES (?, ?, ?)",
                [(guild_id, user_id, role_id) for role_id in role_ids],
            )
            await self.conn.commit()

    # ------------------------------------------------------------------
    # Warning, mute strike, ban, and permanent action history
    # ------------------------------------------------------------------

    async def count_active_mute_strikes(
        self, guild_id: int, user_id: int, now: float | None = None
    ) -> int:
        ts = time.time() if now is None else now
        async with self._lock:
            await self.conn.execute(
                "UPDATE mute_strikes SET active = 0 WHERE guild_id = ? AND user_id = ? "
                "AND active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
                (guild_id, user_id, ts),
            )
            cur = await self.conn.execute(
                "SELECT COUNT(*) AS total FROM mute_strikes WHERE guild_id = ? AND user_id = ? "
                "AND active = 1 AND (expires_at IS NULL OR expires_at > ?)",
                (guild_id, user_id, ts),
            )
            count = int((await cur.fetchone())["total"])
            await self.conn.commit()
            return count

    async def add_mute_strike(
        self, guild_id: int, user_id: int, mute_id: int | None, *, created_at: float | None = None
    ) -> int:
        ts = time.time() if created_at is None else created_at
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO mute_strikes (guild_id, user_id, mute_id, created_at, expires_at, active) "
                "VALUES (?, ?, ?, ?, NULL, 1)",
                (guild_id, user_id, mute_id, ts),
            )
            await self.conn.commit()
            return int(cur.lastrowid)

    async def end_mute_strikes(self, guild_id: int, user_id: int, *, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        async with self._lock:
            await self.conn.execute(
                "UPDATE mute_strikes SET expires_at = ?, active = 1 WHERE guild_id = ? AND user_id = ? "
                "AND active = 1 AND expires_at IS NULL",
                (ts + 86400, guild_id, user_id),
            )
            await self.conn.commit()

    async def clear_mute_strikes(self, guild_id: int, user_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE mute_strikes SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1",
                (guild_id, user_id),
            )
            await self.conn.commit()

    async def expire_mute_strikes(self, now: float | None = None) -> int:
        ts = time.time() if now is None else now
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE mute_strikes SET active = 0 WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
                (ts,),
            )
            await self.conn.commit()
            return cur.rowcount

    async def record_moderation_action(
        self,
        *,
        guild_id: int,
        user_id: int,
        action: str,
        reason: str = "",
        moderator_id: int | None = None,
        message_id: int | None = None,
        channel_id: int | None = None,
        source: str = "bot",
        created_at: float | None = None,
    ) -> int:
        ts = time.time() if created_at is None else created_at
        async with self._lock:
            cur = await self.conn.execute(
                """INSERT INTO moderation_events
                (guild_id, user_id, action, reason, moderator_id, message_id, channel_id, created_at, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (guild_id, user_id, action, reason[:1000], moderator_id, message_id, channel_id, ts, source),
            )
            await self.conn.commit()
            return int(cur.lastrowid)

    async def get_moderation_actions(self, guild_id: int, user_id: int, limit: int = 30) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM moderation_events WHERE guild_id = ? AND user_id = ? "
            "ORDER BY created_at DESC LIMIT ?",
            (guild_id, user_id, limit),
        )
        return [dict(row) for row in await cur.fetchall()]

    async def record_ban(
        self, *, guild_id: int, user_id: int, username: str, moderator_id: int,
        reason: str, source: str = "bot", message_id: int | None = None,
        channel_id: int | None = None, created_at: float | None = None,
    ) -> int:
        ts = time.time() if created_at is None else created_at
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO bans (guild_id, user_id, username, moderator_id, reason, mute_count, created_at) "
                "VALUES (?, ?, ?, ?, ?, 0, ?)",
                (guild_id, user_id, username, moderator_id, reason[:1000], ts),
            )
            ban_id = int(cur.lastrowid)
            await self.conn.execute(
                "INSERT INTO moderation_events "
                "(guild_id, user_id, action, reason, moderator_id, message_id, channel_id, created_at, source) "
                "VALUES (?, ?, 'ban', ?, ?, ?, ?, ?, ?)",
                (guild_id, user_id, reason[:1000], moderator_id, message_id, channel_id, ts, source),
            )
            await self.conn.commit()
            return ban_id

    async def record_unban(
        self, *, guild_id: int, user_id: int, moderator_id: int | None,
        reason: str = "", source: str = "bot", created_at: float | None = None,
    ) -> int:
        ts = time.time() if created_at is None else created_at
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO moderation_events (guild_id, user_id, action, reason, moderator_id, created_at, source) "
                "VALUES (?, ?, 'unban', ?, ?, ?, ?)",
                (guild_id, user_id, reason[:1000], moderator_id, ts, source),
            )
            await self.conn.execute(
                "UPDATE warnings SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1",
                (guild_id, user_id),
            )
            await self.conn.execute(
                "UPDATE mute_strikes SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1",
                (guild_id, user_id),
            )
            await self.conn.commit()
            return int(cur.lastrowid)

    async def record_unmute_action(
        self, *, guild_id: int, user_id: int, moderator_id: int | None,
        reason: str = "", source: str = "bot", created_at: float | None = None,
    ) -> int:
        ts = time.time() if created_at is None else created_at
        await self.end_mute_strikes(guild_id, user_id, now=ts)
        await self.clear_warnings(guild_id, user_id, active_only=True)
        await self.end_active_mutes(guild_id, user_id)
        return await self.record_moderation_action(
            guild_id=guild_id,
            user_id=user_id,
            action="unmute",
            reason=reason,
            moderator_id=moderator_id,
            source=source,
            created_at=ts,
        )

    # ------------------------------------------------------------------
    # Guide, personal voice rooms, and nickname moderation persistence
    # ------------------------------------------------------------------

    async def get_guide_messages(self, guild_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM guide_messages WHERE guild_id = ? ORDER BY ordinal", (guild_id,)
        )
        return [dict(row) for row in await cur.fetchall()]

    async def save_guide_messages(self, guild_id: int, channel_id: int, rows: list[dict[str, Any]]) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM guide_messages WHERE guild_id = ?", (guild_id,))
            await self.conn.executemany(
                "INSERT INTO guide_messages (guild_id, channel_id, ordinal, message_id, content_hash) VALUES (?, ?, ?, ?, ?)",
                [
                    (guild_id, channel_id, i, int(row["message_id"]), str(row["content_hash"]))
                    for i, row in enumerate(rows)
                ],
            )
            await self.conn.commit()

    async def get_voice_room(self, *, owner_id: int | None = None, channel_id: int | None = None) -> dict[str, Any] | None:
        if owner_id is not None:
            cur = await self.conn.execute("SELECT * FROM personal_voice_rooms WHERE owner_id = ?", (owner_id,))
        elif channel_id is not None:
            cur = await self.conn.execute("SELECT * FROM personal_voice_rooms WHERE channel_id = ?", (channel_id,))
        else:
            return None
        row = await cur.fetchone()
        return dict(row) if row else None

    async def get_voice_settings(self, owner_id: int, guild_id: int) -> dict[str, Any]:
        cur = await self.conn.execute(
            "SELECT * FROM personal_voice_settings WHERE owner_id = ? AND guild_id = ?",
            (owner_id, guild_id),
        )
        row = await cur.fetchone()
        if row:
            return dict(row)
        cur = await self.conn.execute(
            "SELECT * FROM personal_voice_rooms WHERE owner_id = ? AND guild_id = ?",
            (owner_id, guild_id),
        )
        row = await cur.fetchone()
        if row:
            return dict(row)
        return {
            "owner_id": owner_id, "guild_id": guild_id, "custom_name": None,
            "user_limit": 0, "locked": 0, "trusted_ids_json": "[]",
            "banned_ids_json": "[]", "muted_ids_json": "[]", "last_rename_at": None,
        }

    async def save_voice_settings(
        self, *, owner_id: int, guild_id: int, custom_name: str | None,
        user_limit: int, locked: bool, trusted_ids: list[int],
        banned_ids: list[int], muted_ids: list[int], last_rename_at: float | None,
    ) -> None:
        async with self._lock:
            await self.conn.execute(
                """INSERT INTO personal_voice_settings
                (owner_id, guild_id, custom_name, user_limit, locked, trusted_ids_json,
                 banned_ids_json, muted_ids_json, last_rename_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_id) DO UPDATE SET guild_id=excluded.guild_id,
                 custom_name=excluded.custom_name, user_limit=excluded.user_limit,
                 locked=excluded.locked, trusted_ids_json=excluded.trusted_ids_json,
                 banned_ids_json=excluded.banned_ids_json, muted_ids_json=excluded.muted_ids_json,
                 last_rename_at=excluded.last_rename_at""",
                (owner_id, guild_id, custom_name, user_limit, int(locked), json.dumps(trusted_ids),
                 json.dumps(banned_ids), json.dumps(muted_ids), last_rename_at),
            )
            await self.conn.commit()

    async def list_voice_rooms(self, guild_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM personal_voice_rooms WHERE guild_id = ? ORDER BY created_at", (guild_id,)
        )
        return [dict(row) for row in await cur.fetchall()]

    async def save_voice_room(self, *, owner_id: int, guild_id: int, channel_id: int,
                              custom_name: str | None, user_limit: int, locked: bool,
                              trusted_ids: list[int], banned_ids: list[int], muted_ids: list[int],
                              created_at: float, panel_message_id: int | None = None,
                              last_rename_at: float | None = None) -> None:
        async with self._lock:
            await self.conn.execute(
                """INSERT INTO personal_voice_rooms
                (owner_id, guild_id, channel_id, custom_name, user_limit, locked, trusted_ids_json,
                 banned_ids_json, muted_ids_json, created_at, panel_message_id, last_rename_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_id) DO UPDATE SET guild_id=excluded.guild_id, channel_id=excluded.channel_id,
                 custom_name=excluded.custom_name, user_limit=excluded.user_limit, locked=excluded.locked,
                 trusted_ids_json=excluded.trusted_ids_json, banned_ids_json=excluded.banned_ids_json,
                 muted_ids_json=excluded.muted_ids_json, created_at=excluded.created_at,
                 panel_message_id=excluded.panel_message_id, last_rename_at=excluded.last_rename_at""",
                (owner_id, guild_id, channel_id, custom_name, user_limit, int(locked),
                 json.dumps(trusted_ids), json.dumps(banned_ids), json.dumps(muted_ids),
                 created_at, panel_message_id, last_rename_at),
            )
            await self.conn.execute(
                """INSERT INTO personal_voice_settings
                (owner_id, guild_id, custom_name, user_limit, locked, trusted_ids_json,
                 banned_ids_json, muted_ids_json, last_rename_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_id) DO UPDATE SET guild_id=excluded.guild_id,
                 custom_name=excluded.custom_name, user_limit=excluded.user_limit,
                 locked=excluded.locked, trusted_ids_json=excluded.trusted_ids_json,
                 banned_ids_json=excluded.banned_ids_json, muted_ids_json=excluded.muted_ids_json,
                 last_rename_at=excluded.last_rename_at""",
                (owner_id, guild_id, custom_name, user_limit, int(locked), json.dumps(trusted_ids),
                 json.dumps(banned_ids), json.dumps(muted_ids), last_rename_at),
            )
            await self.conn.commit()

    async def update_voice_room(self, owner_id: int, **values: Any) -> None:
        allowed = {"channel_id", "custom_name", "user_limit", "locked", "trusted_ids_json",
                   "banned_ids_json", "muted_ids_json", "panel_message_id", "last_rename_at"}
        changes = {key: value for key, value in values.items() if key in allowed}
        if not changes:
            return
        assignments = ", ".join(f"{key} = ?" for key in changes)
        async with self._lock:
            await self.conn.execute(
                f"UPDATE personal_voice_rooms SET {assignments} WHERE owner_id = ?",
                (*changes.values(), owner_id),
            )
            cur = await self.conn.execute(
                "SELECT owner_id, guild_id, custom_name, user_limit, locked, trusted_ids_json, "
                "banned_ids_json, muted_ids_json, last_rename_at FROM personal_voice_rooms WHERE owner_id = ?",
                (owner_id,),
            )
            row = await cur.fetchone()
            if row:
                await self.conn.execute(
                    """INSERT INTO personal_voice_settings
                    (owner_id, guild_id, custom_name, user_limit, locked, trusted_ids_json,
                     banned_ids_json, muted_ids_json, last_rename_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(owner_id) DO UPDATE SET guild_id=excluded.guild_id,
                     custom_name=excluded.custom_name, user_limit=excluded.user_limit,
                     locked=excluded.locked, trusted_ids_json=excluded.trusted_ids_json,
                     banned_ids_json=excluded.banned_ids_json, muted_ids_json=excluded.muted_ids_json,
                     last_rename_at=excluded.last_rename_at""",
                    tuple(row[key] for key in (
                        "owner_id", "guild_id", "custom_name", "user_limit", "locked",
                        "trusted_ids_json", "banned_ids_json", "muted_ids_json", "last_rename_at",
                    )),
                )
            await self.conn.commit()

    async def delete_voice_room(self, *, owner_id: int | None = None, channel_id: int | None = None) -> None:
        async with self._lock:
            if owner_id is not None:
                await self.conn.execute(
                    "UPDATE personal_voice_rooms SET channel_id = ?, panel_message_id = NULL WHERE owner_id = ?",
                    (-owner_id, owner_id),
                )
            elif channel_id is not None:
                cur = await self.conn.execute(
                    "SELECT owner_id FROM personal_voice_rooms WHERE channel_id = ?", (channel_id,)
                )
                row = await cur.fetchone()
                if row:
                    owner = int(row["owner_id"])
                    await self.conn.execute(
                        "UPDATE personal_voice_rooms SET channel_id = ?, panel_message_id = NULL WHERE owner_id = ?",
                        (-owner, owner),
                    )
            await self.conn.commit()

    async def voice_room_cooldown_ready(self, guild_id: int, owner_id: int, seconds: int) -> bool:
        now = time.time()
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT created_at FROM voice_room_cooldowns WHERE guild_id = ? AND owner_id = ?",
                (guild_id, owner_id),
            )
            row = await cur.fetchone()
            if row and now - float(row["created_at"]) < seconds:
                return False
            await self.conn.execute(
                "INSERT INTO voice_room_cooldowns (guild_id, owner_id, created_at) VALUES (?, ?, ?) "
                "ON CONFLICT(guild_id, owner_id) DO UPDATE SET created_at=excluded.created_at",
                (guild_id, owner_id, now),
            )
            await self.conn.commit()
            return True

    async def record_voice_room_event(self, guild_id: int, channel_id: int, user_id: int, action: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO voice_room_events (guild_id, channel_id, user_id, action, created_at) VALUES (?, ?, ?, ?, ?)",
                (guild_id, channel_id, user_id, action, time.time()),
            )
            await self.conn.execute(
                "DELETE FROM voice_room_events WHERE guild_id = ? AND channel_id = ? AND id NOT IN "
                "(SELECT id FROM voice_room_events WHERE guild_id = ? AND channel_id = ? ORDER BY id DESC LIMIT 25)",
                (guild_id, channel_id, guild_id, channel_id),
            )
            await self.conn.commit()

    async def get_voice_room_events(self, guild_id: int, channel_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM voice_room_events WHERE guild_id = ? AND channel_id = ? ORDER BY id DESC LIMIT 25",
            (guild_id, channel_id),
        )
        return [dict(row) for row in await cur.fetchall()]

    async def get_nickname_record(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM nickname_changes WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def save_nickname_record(self, guild_id: int, user_id: int, **values: Any) -> None:
        allowed = {"original_nickname", "allowed_name", "last_changed_name"}
        values = {key: value for key, value in values.items() if key in allowed}
        if not values:
            return
        existing = await self.get_nickname_record(guild_id, user_id)
        merged = {key: (existing or {}).get(key) for key in allowed}
        merged.update(values)
        async with self._lock:
            await self.conn.execute(
                """INSERT INTO nickname_changes (guild_id, user_id, original_nickname, allowed_name, last_changed_name)
                VALUES (?, ?, ?, ?, ?) ON CONFLICT(guild_id, user_id) DO UPDATE SET
                original_nickname=excluded.original_nickname, allowed_name=excluded.allowed_name,
                last_changed_name=excluded.last_changed_name""",
                (guild_id, user_id, merged["original_nickname"], merged["allowed_name"], merged["last_changed_name"]),
            )
            await self.conn.commit()

    # ------------------------------------------------------------------
    # Channels and messages the bot looks after itself
    # ------------------------------------------------------------------

    async def get_server_objects(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM server_objects")
        return [dict(row) for row in await cur.fetchall()]

    async def set_server_object(self, guild_id: int, key: str, object_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO server_objects (guild_id, key, object_id, updated_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(guild_id, key) DO UPDATE SET object_id=excluded.object_id, "
                "updated_at=excluded.updated_at",
                (guild_id, key, object_id, time.time()),
            )
            await self.conn.commit()

    async def delete_server_object(self, guild_id: int, key: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "DELETE FROM server_objects WHERE guild_id = ? AND key = ?", (guild_id, key)
            )
            await self.conn.commit()

    async def clear_migration_flag(self, name: str) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM migration_flags WHERE name = ?", (name,))
            await self.conn.commit()

    # ------------------------------------------------------------------
    # /automate runs
    # ------------------------------------------------------------------

    async def start_automation_run(self, guild_id: int, job_id: str, started_by: int) -> int:
        async with self._lock:
            # A run left "running" by a crash is over; say so rather than let
            # it look as if two are going at once.
            await self.conn.execute(
                "UPDATE automation_runs SET status = 'interrupted', finished_at = ? "
                "WHERE guild_id = ? AND job_id = ? AND status = 'running'",
                (time.time(), guild_id, job_id),
            )
            cur = await self.conn.execute(
                "INSERT INTO automation_runs (guild_id, job_id, started_by, started_at) VALUES (?, ?, ?, ?)",
                (guild_id, job_id, started_by, time.time()),
            )
            await self.conn.commit()
            return int(cur.lastrowid)

    async def finish_automation_run(self, run_id: int, status: str) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE automation_runs SET status = ?, finished_at = ? WHERE id = ?",
                (status, time.time(), run_id),
            )
            await self.conn.commit()

    async def list_automation_runs(self, guild_id: int, job_id: str | None = None) -> list[dict[str, Any]]:
        """Runs, newest first."""
        if job_id is None:
            cur = await self.conn.execute(
                "SELECT * FROM automation_runs WHERE guild_id = ? ORDER BY id DESC", (guild_id,)
            )
        else:
            cur = await self.conn.execute(
                "SELECT * FROM automation_runs WHERE guild_id = ? AND job_id = ? ORDER BY id DESC",
                (guild_id, job_id),
            )
        return [dict(row) for row in await cur.fetchall()]

    async def add_automation_step(self, run_id: int, label: str, undo: dict[str, Any]) -> int:
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT INTO automation_steps (run_id, label, undo_json) VALUES (?, ?, ?)",
                (run_id, label, json.dumps(undo, ensure_ascii=False)),
            )
            await self.conn.commit()
            return int(cur.lastrowid)

    async def update_automation_step(self, step_id: int, undo: dict[str, Any]) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE automation_steps SET undo_json = ? WHERE id = ?",
                (json.dumps(undo, ensure_ascii=False), step_id),
            )
            await self.conn.commit()

    async def delete_automation_step(self, step_id: int) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM automation_steps WHERE id = ?", (step_id,))
            await self.conn.commit()

    async def mark_automation_step_undone(self, step_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE automation_steps SET undone = 1 WHERE id = ?", (step_id,)
            )
            await self.conn.commit()

    async def list_automation_steps(
        self, guild_id: int, job_id: str, *, include_undone: bool = False
    ) -> list[dict[str, Any]]:
        """Every change a job made in this server across all its runs, newest first."""
        cur = await self.conn.execute(
            "SELECT s.* FROM automation_steps s JOIN automation_runs r ON r.id = s.run_id "
            "WHERE r.guild_id = ? AND r.job_id = ? "
            + ("" if include_undone else "AND s.undone = 0 ")
            + "ORDER BY s.id DESC",
            (guild_id, job_id),
        )
        rows = []
        for row in await cur.fetchall():
            item = dict(row)
            item["undo"] = json.loads(item.pop("undo_json"))
            rows.append(item)
        return rows

    # ------------------------------------------------------------------
    # Invites
    # ------------------------------------------------------------------

    async def save_invite_snapshot(
        self, guild_id: int, invites: list[dict[str, Any]], taken_at: float | None = None
    ) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM invite_uses WHERE guild_id = ?", (guild_id,))
            await self.conn.executemany(
                "INSERT INTO invite_uses (guild_id, code, uses, max_uses, inviter_id, inviter_name, "
                "channel_id, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        guild_id, inv["code"], int(inv.get("uses") or 0), int(inv.get("max_uses") or 0),
                        inv.get("inviter_id"), inv.get("inviter_name"), inv.get("channel_id"),
                        inv.get("expires_at"),
                    )
                    for inv in invites
                ],
            )
            await self.conn.execute(
                "INSERT INTO invite_snapshots (guild_id, taken_at) VALUES (?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET taken_at = excluded.taken_at",
                (guild_id, taken_at if taken_at is not None else time.time()),
            )
            await self.conn.commit()

    async def get_invite_snapshot(self, guild_id: int) -> tuple[dict[str, dict[str, Any]], float | None]:
        cur = await self.conn.execute(
            "SELECT taken_at FROM invite_snapshots WHERE guild_id = ?", (guild_id,)
        )
        row = await cur.fetchone()
        if row is None:
            return {}, None
        cur = await self.conn.execute("SELECT * FROM invite_uses WHERE guild_id = ?", (guild_id,))
        return {r["code"]: dict(r) for r in await cur.fetchall()}, float(row["taken_at"])

    async def record_member_join(
        self,
        *,
        guild_id: int,
        user_id: int,
        user_name: str,
        joined_at: float,
        source: str,
        invite_code: str | None = None,
        inviter_id: int | None = None,
        inviter_name: str | None = None,
        invite_channel_id: int | None = None,
        candidates: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            # Someone still marked as present must have left while the bot was
            # offline: they could not be joining otherwise.
            await self.conn.execute(
                "UPDATE member_joins SET left_at = ? WHERE guild_id = ? AND user_id = ? AND left_at IS NULL",
                (joined_at, guild_id, user_id),
            )
            cur = await self.conn.execute(
                "INSERT INTO member_joins (guild_id, user_id, user_name, source, invite_code, inviter_id, "
                "inviter_name, invite_channel_id, candidates_json, joined_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    guild_id, user_id, user_name, source, invite_code, inviter_id, inviter_name,
                    invite_channel_id, json.dumps(candidates or []), joined_at,
                ),
            )
            await self.conn.commit()
            row_id = cur.lastrowid
        cur = await self.conn.execute("SELECT * FROM member_joins WHERE id = ?", (row_id,))
        return dict(await cur.fetchone())

    async def mark_member_left(self, guild_id: int, user_id: int, left_at: float | None = None) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE member_joins SET left_at = ? WHERE guild_id = ? AND user_id = ? AND left_at IS NULL",
                (left_at if left_at is not None else time.time(), guild_id, user_id),
            )
            await self.conn.commit()

    async def get_member_joins(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        """Every recorded visit, newest first."""
        cur = await self.conn.execute(
            "SELECT * FROM member_joins WHERE guild_id = ? AND user_id = ? ORDER BY id DESC",
            (guild_id, user_id),
        )
        return [dict(row) for row in await cur.fetchall()]

    async def get_invited_members(self, guild_id: int, inviter_id: int) -> list[dict[str, Any]]:
        """Members whose most recent join came from this person, newest first.

        Only the latest visit counts, so leaving and coming back five times
        through the same link is one member brought in, not five.
        """
        cur = await self.conn.execute(
            "SELECT * FROM member_joins WHERE id IN ("
            "  SELECT MAX(id) FROM member_joins WHERE guild_id = ? GROUP BY user_id"
            ") AND inviter_id = ? AND source = 'invite' ORDER BY id DESC",
            (guild_id, inviter_id),
        )
        return [dict(row) for row in await cur.fetchall()]

    async def get_top_inviters(self, guild_id: int, limit: int = 15) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT inviter_id, MAX(inviter_name) AS inviter_name, COUNT(*) AS total, "
            "SUM(CASE WHEN left_at IS NULL THEN 1 ELSE 0 END) AS still_here "
            "FROM member_joins WHERE id IN ("
            "  SELECT MAX(id) FROM member_joins WHERE guild_id = ? GROUP BY user_id"
            ") AND source = 'invite' AND inviter_id IS NOT NULL "
            "GROUP BY inviter_id ORDER BY total DESC, still_here DESC, inviter_id LIMIT ?",
            (guild_id, limit),
        )
        return [dict(row) for row in await cur.fetchall()]

    # ------------------------------------------------------------------
    # Room Host applications
    # ------------------------------------------------------------------

    async def create_host_application(
        self, *, guild_id: int, user_id: int, room_id: int, role_id: int, answers: list[str]
    ) -> int | None:
        """Open an application. None when one is already open for this room."""
        async with self._lock:
            try:
                cur = await self.conn.execute(
                    "INSERT INTO host_applications (guild_id, user_id, room_id, role_id, answers_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (guild_id, user_id, room_id, role_id, json.dumps(answers, ensure_ascii=False), time.time()),
                )
            except aiosqlite.IntegrityError:
                await self.conn.rollback()
                return None
            await self.conn.commit()
            return int(cur.lastrowid)

    async def update_host_application(self, application_id: int, **values: Any) -> None:
        allowed = {"thread_id", "message_id", "allowed"}
        values = {key: value for key, value in values.items() if key in allowed}
        if not values:
            return
        assignments = ", ".join(f"{key} = ?" for key in values)
        async with self._lock:
            await self.conn.execute(
                f"UPDATE host_applications SET {assignments} WHERE id = ?",
                (*values.values(), application_id),
            )
            await self.conn.commit()

    async def decide_host_application(self, application_id: int, status: str, decided_by: int | None) -> bool:
        """Close an open application. False when somebody already did."""
        async with self._lock:
            cur = await self.conn.execute(
                "UPDATE host_applications SET status = ?, decided_by = ?, decided_at = ? "
                "WHERE id = ? AND status = 'open'",
                (status, decided_by, time.time(), application_id),
            )
            await self.conn.commit()
            return cur.rowcount > 0

    async def reopen_host_application(self, application_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "UPDATE host_applications SET status = 'open', decided_by = NULL, decided_at = NULL WHERE id = ?",
                (application_id,),
            )
            await self.conn.commit()

    async def delete_host_application(self, application_id: int) -> None:
        async with self._lock:
            await self.conn.execute("DELETE FROM host_applications WHERE id = ?", (application_id,))
            await self.conn.commit()

    async def get_host_application(self, application_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute("SELECT * FROM host_applications WHERE id = ?", (application_id,))
        row = await cur.fetchone()
        if row is None:
            return None
        item = dict(row)
        item["answers"] = json.loads(item.pop("answers_json"))
        return item

    async def list_host_applications(self, guild_id: int, user_id: int) -> list[dict[str, Any]]:
        """This member's applications, newest first."""
        cur = await self.conn.execute(
            "SELECT * FROM host_applications WHERE guild_id = ? AND user_id = ? ORDER BY id DESC",
            (guild_id, user_id),
        )
        return [dict(row) for row in await cur.fetchall()]

    # ------------------------------------------------------------------
    # Room Host mutes
    # ------------------------------------------------------------------

    async def add_host_mute(self, guild_id: int, user_id: int, room_id: int, host_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "INSERT INTO host_mutes (guild_id, user_id, room_id, host_id, created_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(guild_id, user_id) DO UPDATE SET room_id=excluded.room_id, "
                "host_id=excluded.host_id, created_at=excluded.created_at",
                (guild_id, user_id, room_id, host_id, time.time()),
            )
            await self.conn.commit()

    async def get_host_mute(self, guild_id: int, user_id: int) -> dict[str, Any] | None:
        cur = await self.conn.execute(
            "SELECT * FROM host_mutes WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def list_host_mutes(self, guild_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM host_mutes WHERE guild_id = ?", (guild_id,))
        return [dict(row) for row in await cur.fetchall()]

    async def clear_host_mute(self, guild_id: int, user_id: int) -> None:
        async with self._lock:
            await self.conn.execute(
                "DELETE FROM host_mutes WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
            )
            await self.conn.commit()
