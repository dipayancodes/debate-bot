"""Tests for Phase 5 & 6: Tavily budget/cache, topic forums, daily/weekly schedules, timers, tournaments & cogs."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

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
    search_web_with_budget,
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
async def test_search_budget_caps_and_scheduled_priority(db: Database) -> None:
    # Member daily cap = 2, global monthly = 60 (reserved = 50 -> member cap = 10)
    ok1, _ = await db.check_and_consume_search_budget(
        user_id=1,
        period_month="2026-12",
        today_str="2026-12-14",
        cooldown_seconds=0,
        daily_cap=2,
        global_monthly_budget=60,
    )
    ok2, _ = await db.check_and_consume_search_budget(
        user_id=1,
        period_month="2026-12",
        today_str="2026-12-14",
        cooldown_seconds=0,
        daily_cap=2,
        global_monthly_budget=60,
    )
    ok3, msg3 = await db.check_and_consume_search_budget(
        user_id=1,
        period_month="2026-12",
        today_str="2026-12-14",
        cooldown_seconds=0,
        daily_cap=2,
        global_monthly_budget=60,
    )
    assert ok1 and ok2 and not ok3
    assert "daily" in msg3.lower()

    # Scheduled daily/weekly topic search still succeeds even when member cap is hit
    sched_ok, _ = await db.check_and_consume_search_budget(
        user_id=0,
        period_month="2026-12",
        today_str="2026-12-14",
        cooldown_seconds=60,
        daily_cap=2,
        global_monthly_budget=60,
        is_scheduled=True,
    )
    assert sched_ok

    # Search cache hit works without Tavily key
    cfg = Config(token="dummy", tavily_api_key="")
    await db.set_search_cache(
        "f60c0d7d8e0b2e373a8a5f5f5e5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c5c",
        {"is_live": True, "articles": []},
    )
    res = await search_web_with_budget(db, cfg, "uncached query", user_id=2)
    assert res["is_live"] is False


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
            "ai",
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
