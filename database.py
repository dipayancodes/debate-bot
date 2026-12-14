"""Async SQLite persistence layer for debates, polls, stats, and moderation."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import aiosqlite


MODE_CAPACITY: dict[str, int | None] = {
    "1v1": 1,
    "2v2": 2,
    "open": None,
}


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

    async def connect(self) -> None:
        """Open the SQLite connection and ensure schema exists."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._create_schema()

    async def close(self) -> None:
        """Close the SQLite connection gracefully."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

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

                CREATE TABLE IF NOT EXISTS rating_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    elo INTEGER NOT NULL,
                    recorded_at REAL NOT NULL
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
            "muted_member_roles": {
                "expires_at": "REAL",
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
            "UPDATE muted_member_roles SET expires_at = saved_at + 86400 WHERE expires_at IS NULL"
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
        return await self.get_debate(debate_id)  # type: ignore[return-value]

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
        return await self.get_debate(debate_id)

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
                    await self._apply_match_result(
                        guild_id, uid, for_score, max(100, elo_map[uid] + for_delta)
                    )
                for uid in against_ids:
                    elo_deltas[uid] = against_delta
                    await self._apply_match_result(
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

        return await self.get_debate(debate_id), counts, elo_deltas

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
    ) -> None:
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
        await self.conn.execute(
            "INSERT INTO rating_history (guild_id, user_id, elo, recorded_at) VALUES (?, ?, ?, ?)",
            (guild_id, user_id, new_elo, now),
        )
        # Unlock automatic milestone achievements in DB
        cur = await self.conn.execute(
            "SELECT wins, best_streak, debates_joined, elo FROM user_stats WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        )
        st = await cur.fetchone()
        if st:
            milestones = [
                (st["wins"] >= 1, "first_win", "First Victory", "Won your first debate."),
                (st["best_streak"] >= 3, "streak_3", "On Fire", "Reached a 3-win streak."),
                (st["debates_joined"] >= 5, "veteran_5", "Regular Debater", "Joined 5 debates."),
                (st["elo"] >= 1400, "orator_tier", "Silver Tongue", "Reached 1400+ ELO."),
                (st["elo"] >= 1900, "grandmaster", "Grandmaster", "Reached 1900+ ELO."),
            ]
            for cond, code, title, desc in milestones:
                if cond:
                    await self.conn.execute(
                        """
                        INSERT OR IGNORE INTO user_achievements (guild_id, user_id, code, title, description, unlocked_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (guild_id, user_id, code, title, desc, now),
                    )

    async def get_rating_history(
        self, guild_id: int, user_id: int, limit: int = 20
    ) -> list[int]:
        cur = await self.conn.execute(
            """
            SELECT elo FROM rating_history
            WHERE guild_id = ? AND user_id = ?
            ORDER BY id DESC LIMIT ?
            """,
            (guild_id, user_id, limit),
        )
        rows = [r["elo"] for r in await cur.fetchall()]
        rows.reverse()
        return rows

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
            return cur.rowcount > 0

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
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT * FROM seasons WHERE guild_id = ? AND active = 1 ORDER BY id DESC LIMIT 1",
                (guild_id,),
            )
            row = await cur.fetchone()
            if row:
                return dict(row)
            now = time.time()
            cur = await self.conn.execute(
                """
                INSERT INTO seasons (guild_id, season_number, name, started_at, ends_at, active)
                VALUES (?, 1, 'Season 1', ?, ?, 1)
                """,
                (guild_id, now, now + 90 * 86400),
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

    async def get_leaderboard(
        self, guild_id: int, sort_by: str = "elo", limit: int = 100
    ) -> list[dict[str, Any]]:
        order_col = {
            "elo": "elo DESC, wins DESC",
            "wins": "wins DESC, elo DESC",
            "active": "debates_joined DESC, wins DESC",
        }.get(sort_by, "elo DESC, wins DESC")
        cur = await self.conn.execute(
            f"""
            SELECT * FROM user_stats
            WHERE guild_id = ? AND (debates_joined > 0 OR votes_cast > 0)
            ORDER BY {order_col}
            LIMIT ?
            """,
            (guild_id, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    # ------------------------------------------------------------------
    # Polls
    # ------------------------------------------------------------------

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
        mutes_before_ban: int = 3,
        first_mute_duration_hours: int = 24,
        max_mute_duration_hours: int = 48,
        warning_active_minutes: int = 60,
        issued_at: float | None = None,
    ) -> dict[str, Any]:
        """Atomically record a rolling-window warning and compute 3-warning mute / 3-mute ban escalation."""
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

            cur = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM mutes WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            total_mutes = (await cur.fetchone())["cnt"]

            triggered_mute = False
            mute_id: int | None = None
            mute_duration_hours = 0
            triggered_ban = False
            ban_id: int | None = None
            active_warnings = warning_number

            if warning_number >= warnings_before_mute:
                cur = await self.conn.execute(
                    "SELECT id FROM warnings WHERE guild_id = ? AND user_id = ? AND active = 1 ORDER BY id ASC",
                    (guild_id, user_id),
                )
                cycle_ids = [r["id"] for r in await cur.fetchall()]

                # Reset active warning counter while preserving full warning history
                await self.conn.execute(
                    "UPDATE warnings SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1",
                    (guild_id, user_id),
                )
                active_warnings = 0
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
                total_mutes += 1

                if total_mutes >= mutes_before_ban:
                    triggered_ban = True
                    ban_reason = (
                        f"Accumulated {total_mutes} mute punishments "
                        f"(latest: {reason})"
                    )
                    cur = await self.conn.execute(
                        """
                        INSERT INTO bans (
                            guild_id, user_id, username, moderator_id, reason, mute_count, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            guild_id,
                            user_id,
                            username,
                            moderator_id,
                            ban_reason,
                            total_mutes,
                            now,
                        ),
                    )
                    ban_id = cur.lastrowid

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
            "ban_id": ban_id,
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
        duration_hours: int,
        severity: int = 0,
        mutes_before_ban: int = 3,
    ) -> dict[str, Any]:
        """Record a direct/manual mute and evaluate 3-mute ban escalation."""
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
                    duration_hours,
                    severity,
                    now,
                ),
            )
            mute_id = cur.lastrowid

            cur = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM mutes WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            total_mutes = (await cur.fetchone())["cnt"]

            triggered_ban = False
            ban_id: int | None = None
            if total_mutes >= mutes_before_ban:
                triggered_ban = True
                cur = await self.conn.execute(
                    """
                    INSERT INTO bans (
                        guild_id, user_id, username, moderator_id, reason, mute_count, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        guild_id,
                        user_id,
                        username,
                        moderator_id,
                        f"Accumulated {total_mutes} mute punishments (latest: {reason})",
                        total_mutes,
                        now,
                    ),
                )
                ban_id = cur.lastrowid

            await self.conn.commit()
        return {
            "mute_id": mute_id,
            "total_mutes": total_mutes,
            "triggered_ban": triggered_ban,
            "ban_id": ban_id,
        }

    async def record_promotion_strike(
        self,
        *,
        guild_id: int,
        user_id: int,
        username: str,
        moderator_id: int,
        object_id: str,
        source_type: str,
        content_excerpt: str,
        event_key: str,
        mute_duration_hours: int = 48,
        mutes_before_ban: int = 3,
        reset_days: int | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Atomically record a server-promotion strike (1st = final warning, 2nd+ = mute, 3 mutes = ban)."""
        now = now_ts if now_ts is not None else time.time()
        async with self._lock:
            cur = await self.conn.execute(
                "INSERT OR IGNORE INTO processed_events (event_key, created_at) VALUES (?, ?)",
                (event_key, now),
            )
            if cur.rowcount == 0:
                await self.conn.commit()
                return {"duplicate": True}

            if reset_days is not None and reset_days > 0:
                cutoff = now - (reset_days * 86400)
                cur = await self.conn.execute(
                    "SELECT COUNT(*) AS cnt FROM promotion_strikes WHERE guild_id = ? AND user_id = ? AND created_at > ?",
                    (guild_id, user_id, cutoff),
                )
            else:
                cur = await self.conn.execute(
                    "SELECT COUNT(*) AS cnt FROM promotion_strikes WHERE guild_id = ? AND user_id = ?",
                    (guild_id, user_id),
                )
            prior_strikes = (await cur.fetchone())["cnt"]
            strike_number = prior_strikes + 1
            action_taken = "final_warning" if strike_number == 1 else "mute"

            cur = await self.conn.execute(
                """
                INSERT INTO promotion_strikes (
                    guild_id, user_id, username, strike_number, object_id,
                    source_type, content_excerpt, action_taken, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    user_id,
                    username,
                    strike_number,
                    object_id,
                    source_type,
                    content_excerpt[:300],
                    action_taken,
                    now,
                ),
            )
            strike_id = cur.lastrowid

            cur = await self.conn.execute(
                "SELECT COUNT(*) AS cnt FROM mutes WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            total_mutes = (await cur.fetchone())["cnt"]
            triggered_mute = strike_number >= 2
            triggered_ban = False
            mute_id: int | None = None
            ban_id: int | None = None

            if triggered_mute:
                cur = await self.conn.execute(
                    """
                    INSERT INTO mutes (
                        guild_id, user_id, username, moderator_id, reason, category,
                        duration_hours, severity, trigger_warning_ids, active, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'server_promotion', ?, 90, '[]', 1, ?)
                    """,
                    (
                        guild_id,
                        user_id,
                        username,
                        moderator_id,
                        f"Server promotion repeat offense (strike #{strike_number})",
                        24,
                        now,
                    ),
                )
                mute_id = cur.lastrowid
                total_mutes += 1

                if total_mutes >= mutes_before_ban:
                    triggered_ban = True
                    cur = await self.conn.execute(
                        """
                        INSERT INTO bans (
                            guild_id, user_id, username, moderator_id, reason, mute_count, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            guild_id,
                            user_id,
                            username,
                            moderator_id,
                            f"Accumulated {total_mutes} mutes (latest: server promotion strike #{strike_number})",
                            total_mutes,
                            now,
                        ),
                    )
                    ban_id = cur.lastrowid

            await self.conn.commit()

        return {
            "duplicate": False,
            "strike_id": strike_id,
            "strike_number": strike_number,
            "action_taken": action_taken,
            "triggered_mute": triggered_mute,
            "mute_duration_hours": 24 if triggered_mute else 0,
            "mute_id": mute_id,
            "total_mutes": total_mutes,
            "triggered_ban": triggered_ban,
            "ban_id": ban_id,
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
        return [dict(r) for r in await cur.fetchall()]

    async def clear_warnings(
        self, guild_id: int, user_id: int, *, active_only: bool = False
    ) -> int:
        async with self._lock:
            if active_only:
                cur = await self.conn.execute(
                    "UPDATE warnings SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1",
                    (guild_id, user_id),
                )
            else:
                cur = await self.conn.execute(
                    "DELETE FROM warnings WHERE guild_id = ? AND user_id = ?",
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
    ) -> bool:
        """Save pre-mute roles once and set/refresh the 24-hour expiry."""
        async with self._lock:
            cur = await self.conn.execute(
                """
                INSERT OR IGNORE INTO muted_member_roles (
                    guild_id, user_id, role_ids_json, saved_at, expires_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (guild_id, user_id, json.dumps(role_ids), time.time(), expires_at),
            )
            inserted = cur.rowcount > 0
            if not inserted:
                await self.conn.execute(
                    "UPDATE muted_member_roles SET expires_at = ? WHERE guild_id = ? AND user_id = ?",
                    (expires_at, guild_id, user_id),
                )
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
            "SELECT expires_at FROM muted_member_roles WHERE guild_id = ? AND user_id = ?",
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
                "SELECT guild_id, user_id FROM muted_member_roles WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (ts,),
            )
            return [dict(row) for row in await cur.fetchall()]

    async def get_muted_member_roles(
        self, guild_id: int, user_id: int
    ) -> list[int] | None:
        cur = await self.conn.execute(
            "SELECT role_ids_json FROM muted_member_roles WHERE guild_id = ? AND user_id = ?",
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
        async with self._lock:
            await self.conn.execute(
                "DELETE FROM muted_member_roles WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            )
            await self.conn.commit()

    async def end_active_mutes(self, guild_id: int, user_id: int) -> None:
        """Mark role mutes as ended while keeping them in the moderation history."""
        async with self._lock:
            await self.conn.execute(
                "UPDATE mutes SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1 AND category != 'manual_timeout'",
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

    async def check_and_consume_search_budget(
        self,
        *,
        user_id: int,
        period_month: str,
        today_str: str,
        cooldown_seconds: int,
        daily_cap: int,
        global_monthly_budget: int,
        is_scheduled: bool = False,
    ) -> tuple[bool, str]:
        now = time.time()
        async with self._lock:
            cur = await self.conn.execute(
                "SELECT COALESCE(SUM(monthly_total), 0) AS total FROM search_usage WHERE period_month = ?",
                (period_month,),
            )
            global_total = (await cur.fetchone())["total"]

            if not is_scheduled:
                # Reserve 50 credits for scheduled daily/weekly posts
                effective_member_cap = max(1, global_monthly_budget - 50)
                if global_total >= effective_member_cap:
                    return False, "Monthly member web-search budget reached; using AI knowledge."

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
            return cur.lastrowid  # type: ignore[return-value]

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
            return dict(await cur.fetchone())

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
