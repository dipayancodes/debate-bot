"""Tests for Phase 4: PNG image cards, rating history, head-to-head, achievements, and rankings cog."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
import pytest_asyncio
from PIL import Image

from bot import EXTENSIONS, DebateBot
from config import Config
from database import Database
from utils.image_cards import (
    get_rank_tier,
    render_head_to_head_card_sync,
    render_leaderboard_card_sync,
    render_profile_card_sync,
    render_simple_summary_card_sync,
)


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "cards_test.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


def _sample_avatar_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (128, 128), (212, 175, 55)).save(buf, format="PNG")
    return buf.getvalue()


def test_rank_tier_progression() -> None:
    assert get_rank_tier(800)[0] == "Newcomer"
    assert get_rank_tier(1000)[0] == "Debater"
    assert get_rank_tier(1150)[0] == "Advocate"
    assert get_rank_tier(1300)[0] == "Orator"
    assert get_rank_tier(1450)[0] == "Rhetorician"
    assert get_rank_tier(1600)[0] == "Strategist"
    assert get_rank_tier(1800)[0] == "Veteran"
    assert get_rank_tier(1950)[0] == "Grandmaster"


def test_png_cards_render_valid_images() -> None:
    av = _sample_avatar_bytes()

    profile_png = render_profile_card_sync(
        username="OratorAlice",
        avatar_bytes=av,
        stats={
            "elo": 1420,
            "wins": 7,
            "losses": 2,
            "draws": 1,
            "current_streak": 3,
            "best_streak": 4,
            "favorite_topic": "Philosophy",
            "favorite_format": "Oxford",
            "debates_joined": 10,
            "provisional_matches": 10,
        },
        rating_history=[1000, 1080, 1150, 1290, 1420],
        achievements=[{"title": "First Victory"}, {"title": "Silver Tongue"}],
    )
    assert profile_png.startswith(b"\x89PNG")
    with Image.open(io.BytesIO(profile_png)) as im:
        assert im.size == (960, 560)

    lb_png = render_leaderboard_card_sync(
        title="DEBATE LEADERBOARD",
        entries=[
            {"rank": 1, "name": "OratorAlice", "avatar_bytes": av, "elo": 1420, "wins": 7, "losses": 2, "draws": 1},
            {"rank": 2, "name": "Bob", "avatar_bytes": None, "elo": 1100, "wins": 3, "losses": 2, "draws": 0},
        ],
        page=0,
        total_pages=1,
    )
    assert lb_png.startswith(b"\x89PNG")

    h2h_png = render_head_to_head_card_sync(
        name_a="Alice",
        avatar_a=av,
        elo_a=1420,
        name_b="Bob",
        avatar_b=None,
        elo_b=1100,
        h2h={"a_wins": 3, "b_wins": 1, "draws": 0, "total": 4},
    )
    assert h2h_png.startswith(b"\x89PNG")

    ach_png = render_simple_summary_card_sync(
        title="ACHIEVEMENTS",
        subtitle="Unlocked: 2",
        rows=[("★ First Victory", "Won your first debate.")],
    )
    assert ach_png.startswith(b"\x89PNG")


@pytest.mark.asyncio
async def test_head_to_head_rating_history_and_achievements_in_db(db: Database) -> None:
    d = await db.create_debate(
        guild_id=1, channel_id=2, topic="Test", creator_id=10, mode="1v1"
    )
    await db.join_debate(d["id"], 10, "for")
    await db.join_debate(d["id"], 20, "against")
    await db.start_debate(d["id"])
    await db.start_voting(d["id"])
    await db.cast_debate_vote(d["id"], 30, "for")
    await db.finish_debate(d["id"])

    h2h = await db.get_head_to_head(1, 10, 20)
    assert h2h == {"a_wins": 1, "b_wins": 0, "draws": 0, "total": 1}

    hist = await db.get_rating_history(1, 10)
    assert len(hist) == 1 and hist[0] > 1000

    achs = await db.get_user_achievements(1, 10)
    assert any(a["code"] == "first_win" for a in achs)


@pytest.mark.asyncio
async def test_rankings_cog_commands_registered(tmp_path: Path) -> None:
    cfg = Config(token="dummy", db_path=tmp_path / "r.db")
    db = Database(cfg.db_path)
    await db.connect()
    bot = DebateBot(config=cfg, db=db)
    try:
        for ext in EXTENSIONS:
            await bot.load_extension(ext)
        names = {c.name for c in bot.tree.get_commands()}
        assert {"profile", "rank", "leaderboard", "achievements", "history", "stats", "season"} <= names
    finally:
        await bot.close()
