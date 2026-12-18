"""Tests for search quota/cache, topic forums, daily/weekly schedules, timers, tournaments & cogs."""

from __future__ import annotations

import re
from pathlib import Path


import pytest
import pytest_asyncio

from bot import EXTENSIONS, DebateBot
from cogs.arena import ChangeMyMindButton, TimerControlButton
from cogs.topics import DailyTopicButton, SuggestReviewButton, WeeklyTopicButton
from config import Config
from database import Database
from utils.search_and_ai import (
    ALL_TOPIC_CATEGORIES,
    resolve_topic_forum_name,

)


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "phase5_6.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


def test_all_25_topic_categories_map_to_forums() -> None:
    cfg = Config(token="dummy")
    assert len(ALL_TOPIC_CATEGORIES) == 25
    assert resolve_topic_forum_name("Politics", cfg) == "politics-and-government"
    assert resolve_topic_forum_name("Hinduism", cfg) == "religion-and-belief"
    assert resolve_topic_forum_name("Flat Earth", cfg) == "science-and-technology"
    assert resolve_topic_forum_name("Veganism", cfg) == "health-and-medicine"
    assert resolve_topic_forum_name("Feminism", cfg) == "society-and-culture"
    assert resolve_topic_forum_name("Random Unknown", cfg) == "open-topics"


@pytest.mark.asyncio
async def test_search_quota_cooldown_cap_and_scheduled_priority(db: Database) -> None:
    quota = dict(period_month="2026-12", today_str="2026-12-14", cooldown_seconds=0, daily_cap=2)

    ok1, _ = await db.check_and_consume_search_quota(user_id=1, **quota)
    ok2, _ = await db.check_and_consume_search_quota(user_id=1, **quota)
    ok3, msg3 = await db.check_and_consume_search_quota(user_id=1, **quota)
    assert ok1 and ok2 and not ok3
    assert "daily" in msg3.lower()

    # A new day resets the per-member count.
    next_day, _ = await db.check_and_consume_search_quota(
        user_id=1, period_month="2026-12", today_str="2026-12-15",
        cooldown_seconds=0, daily_cap=2,
    )
    assert next_day

    # The cooldown blocks a rapid second search.
    cool, msg = await db.check_and_consume_search_quota(
        user_id=1, period_month="2026-12", today_str="2026-12-15",
        cooldown_seconds=600, daily_cap=99,
    )
    assert not cool and "cooldown" in msg.lower()

    # Scheduled daily/weekly searches bypass both limits.
    sched_ok, _ = await db.check_and_consume_search_quota(
        user_id=1, period_month="2026-12", today_str="2026-12-15",
        cooldown_seconds=600, daily_cap=1, is_scheduled=True,
    )
    assert sched_ok


@pytest.mark.asyncio
async def test_search_cache_is_served_before_any_request(db: Database, monkeypatch) -> None:
    """A cached query must never reach the network or spend quota."""
    import hashlib

    import utils.search_and_ai as sai

    cfg = Config(token="dummy")
    query = "are phone bans working in schools"
    cache_key = hashlib.sha256(f"1:{query.strip().lower()}".encode("utf-8")).hexdigest()
    cached_payload = {
        "is_live": True,
        "retrieved_date": "2026-12-19",
        "articles": [{"title": "Cached", "url": "https://example.com/a", "snippet": "body"}],
        "note": "Live web search",
    }
    await db.set_search_cache(cache_key, cached_payload)

    called = False

    async def _boom(*args, **kwargs):  # pragma: no cover - must not run
        nonlocal called
        called = True
        raise AssertionError("cache hit still performed a live search")

    monkeypatch.setattr(sai, "run_search", _boom)
    result = await sai.search_web_cached(db, cfg, query, user_id=2)
    assert called is False
    assert result["articles"][0]["title"] == "Cached"


@pytest.mark.asyncio
async def test_failed_search_is_not_cached(db: Database, monkeypatch) -> None:
    """A transient failure must not be pinned in the cache for hours."""
    import utils.search_and_ai as sai
    from utils.web_search import SearchPayload

    cfg = Config(token="dummy")

    async def _empty(*args, **kwargs):
        return SearchPayload(False, "2026-12-19", [], "Web search unavailable")

    monkeypatch.setattr(sai, "run_search", _empty)
    first = await sai.search_web_cached(db, cfg, "some transient failure", user_id=3)
    assert first["is_live"] is False

    calls = 0

    async def _ok(*args, **kwargs):
        nonlocal calls
        calls += 1
        return SearchPayload(
            True, "2026-12-19",
            [{"title": "Recovered", "url": "https://example.com/b", "snippet": "x"}],
            "Live web search",
        )

    monkeypatch.setattr(sai, "run_search", _ok)
    second = await sai.search_web_cached(
        db, cfg, "some transient failure", user_id=3, is_scheduled=True
    )
    assert calls == 1 and second["articles"][0]["title"] == "Recovered"


@pytest.mark.asyncio
async def test_topic_schedules_timers_tournaments_and_archives_db(db: Database) -> None:
    await db.upsert_topic_schedule(
        guild_id=1,
        schedule_kind="daily",
        last_period_key="2026-12-14",
        message_id=100,
        channel_id=200,
        thread_ids={"discuss": 300},
    )
    sched = await db.get_topic_schedule(1, "daily")
    assert sched is not None and sched["last_period_key"] == "2026-12-14"

    t = await db.create_or_update_timer(
        guild_id=1,
        channel_id=50,
        message_id=51,
        format_name="Oxford",
        phase_name="Opening For",
        seconds_left=300,
    )
    assert t["seconds_left"] == 300
    assert len(await db.list_active_timers()) == 1

    tourney = await db.create_tournament(1, "Winter Open", "single_elim", "Oxford")
    assert tourney["status"] == "open"

    aid = await db.save_debate_archive(
        guild_id=1,
        debate_id=None,
        topic="AI Ethics",
        category="ai",
        format_name="Oxford",
        summary="Strong clash on open weights.",
        winner_side="for",
        channel_id=10,
        thread_id=20,
    )
    assert aid >= 1
    assert len(await db.search_archives(1, "Ethics")) == 1


@pytest.mark.asyncio
async def test_all_phase5_6_cogs_and_dynamic_buttons_load(tmp_path: Path) -> None:
    cfg = Config(token="dummy", db_path=tmp_path / "all.db")
    db = Database(cfg.db_path)
    await db.connect()
    bot = DebateBot(config=cfg, db=db)
    try:
        for ext in EXTENSIONS:
            await bot.load_extension(ext)
        cmds = {c.name for c in bot.tree.get_commands()}
        assert {
            "topic",
            "timer",
            "poi",
            "judge",
            "audience",
            "debate-tools",
            "tournament",
            "matchmaking",
            "practice",
            "changemymind",
            "devilsadvocate",
            "hottake",
            "fallacy",
            "trivia",
            "glossary",
            "resources",
            "formats",
            "archive",
            "setup",
            "settings",
        } <= cmds

        assert re.fullmatch(DailyTopicButton.__discord_ui_compiled_template__, "daily:discuss:15")  # type: ignore[attr-defined]
        assert re.fullmatch(WeeklyTopicButton.__discord_ui_compiled_template__, "weekly:for:16")  # type: ignore[attr-defined]
        assert re.fullmatch(SuggestReviewButton.__discord_ui_compiled_template__, "topicsug:approve:3")  # type: ignore[attr-defined]
        assert re.fullmatch(TimerControlButton.__discord_ui_compiled_template__, "timer:pause:999")  # type: ignore[attr-defined]
        assert re.fullmatch(ChangeMyMindButton.__discord_ui_compiled_template__, "cmm:credit:42:1")  # type: ignore[attr-defined]
    finally:
        await bot.close()
