"""Tests for what earns rank progress.

A classifier used to decide whether each message was "genuine debate
participation", rejecting greetings, casual chat and anything it was unsure
about. Ordinary conversation therefore scored nothing, voice time was never
measured at all, and the first rank sat at 10,000 counted messages. These
tests pin the replacement: a deterministic substance check, voice credited
for active participation, and a ladder that can actually be climbed.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import discord
import pytest
import pytest_asyncio

from cogs.progression import (
    MAX_COUNTED_PER_MINUTE,
    MIN_MESSAGE_CHARS,
    MIN_MESSAGE_LETTERS,
    VOICE_DAILY_CAP_SECONDS,
    VOICE_SECONDS_PER_POINT,
    VOICE_TICK_SECONDS,
    ProgressionCog,
)
from database import Database
from utils.progression import PROGRESSION_RANKS, rank_index_for_count

prefilter = ProgressionCog._prefilter
is_active = ProgressionCog.is_actively_in_voice


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "rank.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


# ---------------------------------------------------------------------------
# What counts as a message
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "that's true",
    "ok thanks mate",
    "I disagree with the premise",
    "yeah i was in vc earlier",
    "good point about the economy",
    "anyone up for a round later",
    "no i think the opposite actually",
])
def test_ordinary_conversation_counts(text: str) -> None:
    """The old classifier rejected all of this as "casual chat"."""
    assert prefilter(text) is not None, text


@pytest.mark.parametrize("text", [
    "lol", "ok", "yes", "no", "same", "",
    "\N{GRINNING FACE}\N{GRINNING FACE}",
    "<:pepe:123456789012345678>",
    "/rank", "!help", ".ping", "?s",
])
def test_filler_and_commands_do_not_count(text: str) -> None:
    assert prefilter(text) is None, text


@pytest.mark.parametrize("text", [
    "https://example.com",
    "www.example.com/some/page",
    "discord.gg/abcdef",
    "https://www.bbc.co.uk/news/articles/c123",
])
def test_a_bare_link_does_not_count(text: str) -> None:
    """Regression: the URL pattern matched only the "https://" prefix, so the
    rest of the address counted as letters and cleared the floor. It never
    showed while a classifier rejected link-only messages."""
    assert prefilter(text) is None, text


@pytest.mark.parametrize("text", [
    "check this out https://example.com",
    "my source is www.bbc.co.uk and it says otherwise",
])
def test_a_link_inside_a_real_message_still_counts(text: str) -> None:
    assert prefilter(text) is not None, text


def test_the_floors_are_low_enough_to_be_fair() -> None:
    """High floors are how the old system silently scored nothing."""
    assert MIN_MESSAGE_CHARS <= 10
    assert MIN_MESSAGE_LETTERS <= 8


def test_scoring_needs_no_model_call() -> None:
    """The decision must be deterministic: a member should be able to predict
    whether a message counts, and it should cost nothing to work out."""
    assert prefilter("I think that argument fails") == prefilter(
        "I think that argument fails"
    )


# ---------------------------------------------------------------------------
# Voice participation
# ---------------------------------------------------------------------------

def _member(*, in_voice: bool = True, self_mute: bool = False,
            self_deaf: bool = False, mute: bool = False, deaf: bool = False,
            others: int = 1, in_afk: bool = False,
            others_deafened: bool = False) -> MagicMock:
    member = MagicMock(spec=discord.Member)
    member.id, member.bot = 1, False
    guild = MagicMock()
    guild.afk_channel = MagicMock(id=5 if in_afk else 99)
    member.guild = guild
    if not in_voice:
        member.voice = None
        return member
    channel = MagicMock()
    channel.id = 5
    peers = []
    for index in range(others):
        peer = MagicMock()
        peer.id, peer.bot = 100 + index, False
        peer.voice = MagicMock(self_deaf=others_deafened, deaf=False)
        peers.append(peer)
    channel.members = [member, *peers]
    member.voice = MagicMock(channel=channel, self_mute=self_mute,
                             self_deaf=self_deaf, mute=mute, deaf=deaf)
    return member


def test_talking_with_someone_else_is_credited() -> None:
    assert is_active(_member())
    assert is_active(_member(others=3))


@pytest.mark.parametrize("kwargs,reason", [
    ({"others": 0}, "alone in the channel is not participation"),
    ({"self_mute": True}, "muted members are not talking"),
    ({"self_deaf": True}, "deafened members are not listening"),
    ({"mute": True}, "server-muted by a moderator"),
    ({"deaf": True}, "server-deafened"),
    ({"in_afk": True}, "parked in the AFK channel"),
    ({"in_voice": False}, "not in a voice channel"),
    ({"others_deafened": True}, "the only other person is deafened"),
])
def test_idle_time_is_not_credited(kwargs: dict, reason: str) -> None:
    assert not is_active(_member(**kwargs)), reason


@pytest.mark.asyncio
async def test_voice_time_converts_to_score(db: Database) -> None:
    day = "2026-12-26"
    for _ in range(5):  # five ticks of one minute
        await db.add_voice_seconds(1, 7, VOICE_TICK_SECONDS, day=day)
    assert await db.get_voice_seconds(7) == 5 * VOICE_TICK_SECONDS
    assert await db.get_rank_score(
        7, seconds_per_point=VOICE_SECONDS_PER_POINT
    ) == 1


@pytest.mark.asyncio
async def test_an_hour_of_voice_is_worth_twelve_points(db: Database) -> None:
    await db.add_voice_seconds(1, 7, 3600, day="2026-12-26")
    assert await db.get_rank_score(
        7, seconds_per_point=VOICE_SECONDS_PER_POINT
    ) == 12


@pytest.mark.asyncio
async def test_a_room_left_open_overnight_cannot_farm_a_rank(db: Database) -> None:
    """The daily cap is the backstop behind the active-participation checks."""
    day = "2026-12-26"
    credited = 0
    for _ in range(24 * 60):  # a full day of ticks
        credited += await db.add_voice_seconds(
            1, 7, VOICE_TICK_SECONDS, day=day,
            daily_cap_seconds=VOICE_DAILY_CAP_SECONDS,
        )
    assert credited == VOICE_DAILY_CAP_SECONDS
    assert await db.get_voice_seconds(7) == VOICE_DAILY_CAP_SECONDS


@pytest.mark.asyncio
async def test_the_cap_resets_each_day(db: Database) -> None:
    await db.add_voice_seconds(1, 7, 99_999, day="2026-12-26",
                               daily_cap_seconds=VOICE_DAILY_CAP_SECONDS)
    added = await db.add_voice_seconds(1, 7, 600, day="2026-12-27",
                                       daily_cap_seconds=VOICE_DAILY_CAP_SECONDS)
    assert added == 600


@pytest.mark.asyncio
async def test_messages_and_voice_feed_one_score(db: Database) -> None:
    """Someone who mostly talks and someone who mostly types climb together."""
    for message_id in range(10):
        await db.save_rank_message(message_id=message_id, user_id=7,
                                   channel_id=1, created_at=0.0, counted=True)
    await db.add_voice_seconds(1, 7, 30 * 60, day="2026-12-26")  # 30 min = 6
    assert await db.get_rank_score(
        7, seconds_per_point=VOICE_SECONDS_PER_POINT
    ) == 16


# ---------------------------------------------------------------------------
# The ladder
# ---------------------------------------------------------------------------

def test_the_first_rank_is_actually_reachable() -> None:
    """At the per-minute cap the old first rank was ~14 hours of nonstop
    qualifying argument, so nobody in a small server ever left Newcomer."""
    first_step = PROGRESSION_RANKS[1][1]
    assert first_step <= 500
    hours_at_cap = first_step / MAX_COUNTED_PER_MINUTE / 60
    assert hours_at_cap < 1


def test_the_ladder_rises_and_starts_at_zero() -> None:
    thresholds = [threshold for _name, threshold, _attr in PROGRESSION_RANKS]
    assert thresholds[0] == 0
    assert thresholds == sorted(thresholds)
    assert len(set(thresholds)) == len(thresholds)


def test_each_rank_costs_more_than_the_one_before() -> None:
    """A flat ladder makes the last rank as easy as the first."""
    steps = [
        PROGRESSION_RANKS[i + 1][1] - PROGRESSION_RANKS[i][1]
        for i in range(1, len(PROGRESSION_RANKS) - 1)
    ]
    assert steps == sorted(steps), steps


@pytest.mark.parametrize("score,expected", [
    (0, "Newcomer"), (249, "Newcomer"), (250, "Debater"), (749, "Debater"),
    (750, "Advocate"), (16_000, "Grandmaster"), (999_999, "Grandmaster"),
])
def test_a_score_maps_to_the_right_rank(score: int, expected: str) -> None:
    assert PROGRESSION_RANKS[rank_index_for_count(score)][0] == expected


def test_voice_alone_can_carry_a_member_to_the_first_rank() -> None:
    """Someone who only ever talks should still progress."""
    hours = PROGRESSION_RANKS[1][1] * VOICE_SECONDS_PER_POINT / 3600
    assert 5 < hours < 40, f"{hours:.1f} hours to the first rank on voice alone"


# ---------------------------------------------------------------------------
# Recount
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_recount_clears_messages_but_keeps_voice(db: Database) -> None:
    """Voice was never scored by the old rules, so it has nothing to recount."""
    for message_id in range(5):
        await db.save_rank_message(message_id=message_id, user_id=7,
                                   channel_id=1, created_at=0.0, counted=True)
    await db.add_voice_seconds(1, 7, 1800, day="2026-12-26")

    removed = await db.reset_rank_messages(1)

    assert removed == 5
    assert await db.get_debate_message_count(7) == 0
    assert await db.get_voice_seconds(7) == 1800
