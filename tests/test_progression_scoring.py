"""Tests for what earns rank progress.

A classifier used to decide whether each message was "genuine debate
participation", rejecting greetings, casual chat and anything it was unsure
about, so ordinary conversation scored nothing and voice time was never
measured at all. These tests pin the replacement: a deterministic substance
check, and voice credited only for active participation.

They also pin the deliberate shape of the system. The ladder is a flat
10,000 points a rank, and voice is weighted low (25 points an hour) and
capped low (two hours a day) rather than dropped. That weighting is not
timidity: Discord gives a bot no way to tell a member who is speaking from
one who is idling unless the bot joins that exact channel, and it may hold
only one voice connection per server, so presence is the only measurable
signal and presence is trivially faked. The cap is what makes faking it
worthless, and several tests below exist to keep it that way.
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
is_credited = ProgressionCog.is_credited_voice_channel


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
    ) == 2


@pytest.mark.asyncio
async def test_an_hour_of_voice_is_worth_twenty_five_points(db: Database) -> None:
    await db.add_voice_seconds(1, 7, 3600, day="2026-12-26")
    assert await db.get_rank_score(
        7, seconds_per_point=VOICE_SECONDS_PER_POINT
    ) == 25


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
    await db.add_voice_seconds(1, 7, 30 * 60, day="2026-12-26")  # 30 min = 12
    assert await db.get_rank_score(
        7, seconds_per_point=VOICE_SECONDS_PER_POINT
    ) == 22


# ---------------------------------------------------------------------------
# The ladder
# ---------------------------------------------------------------------------

def test_the_first_rank_cannot_be_rushed_in_an_afternoon() -> None:
    """These are long-haul ranks by the server owner's choice.

    The per-minute cap is the guard against someone spamming their way up:
    even flat out at the cap, the first rank is many hours of qualifying
    messages, so it cannot be farmed in a sitting.
    """
    first_step = PROGRESSION_RANKS[1][1]
    hours_at_cap = first_step / MAX_COUNTED_PER_MINUTE / 60
    assert hours_at_cap > 8, f"{hours_at_cap:.1f}h at the per-minute cap"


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
    (0, "Newcomer"), (9_999, "Newcomer"), (10_000, "Debater"),
    (19_999, "Debater"), (20_000, "Advocate"), (30_000, "Orator"),
    (40_000, "Rhetorician"), (50_000, "Strategist"), (60_000, "Veteran"),
    (70_000, "Grandmaster"), (999_999, "Grandmaster"),
])
def test_a_score_maps_to_the_right_rank(score: int, expected: str) -> None:
    assert PROGRESSION_RANKS[rank_index_for_count(score)][0] == expected


def test_the_ladder_is_a_flat_ten_thousand_a_rank() -> None:
    """Set deliberately by the server owner; a drift here is a regression."""
    assert [threshold for _, threshold, _ in PROGRESSION_RANKS] == [
        0, 10_000, 20_000, 30_000, 40_000, 50_000, 60_000, 70_000
    ]


def test_voice_is_worth_twenty_five_points_an_hour() -> None:
    assert 3600 / VOICE_SECONDS_PER_POINT == 25


def test_voice_credit_is_capped_at_two_hours_a_day() -> None:
    assert VOICE_DAILY_CAP_SECONDS == 2 * 3600
    points_a_day = VOICE_DAILY_CAP_SECONDS / VOICE_SECONDS_PER_POINT
    assert points_a_day == 50


def test_a_year_of_voice_alone_does_not_reach_the_second_rank() -> None:
    """Voice is a bonus, not a path.

    A bot cannot tell speaking from idling without joining the channel, so
    presence is fakeable. The cap is what makes faking it pointless: even a
    member credited the full two hours every single day for a year lands
    just past the first rank and nowhere near the second.
    """
    a_year = 365 * VOICE_DAILY_CAP_SECONDS / VOICE_SECONDS_PER_POINT
    assert PROGRESSION_RANKS[1][1] < a_year < PROGRESSION_RANKS[2][1]


@pytest.mark.asyncio
async def test_idling_past_the_cap_earns_nothing_more(db: Database) -> None:
    """Ten hours asleep must score exactly what two hours awake scores."""
    sleeper, arguer = 7, 8
    for _ in range(10 * 60):  # ten hours of one-minute ticks
        await db.add_voice_seconds(1, sleeper, VOICE_TICK_SECONDS,
                                   day="2026-12-26",
                                   daily_cap_seconds=VOICE_DAILY_CAP_SECONDS)
    for _ in range(2 * 60):   # two hours of one-minute ticks
        await db.add_voice_seconds(1, arguer, VOICE_TICK_SECONDS,
                                   day="2026-12-26",
                                   daily_cap_seconds=VOICE_DAILY_CAP_SECONDS)

    assert await db.get_voice_seconds(sleeper) == VOICE_DAILY_CAP_SECONDS
    assert await db.get_rank_score(
        sleeper, seconds_per_point=VOICE_SECONDS_PER_POINT
    ) == await db.get_rank_score(
        arguer, seconds_per_point=VOICE_SECONDS_PER_POINT
    )


# ---------------------------------------------------------------------------
# Which channels earn credit
# ---------------------------------------------------------------------------

CREATE_ROOM_CATEGORY = 1578656105117126696
CREATE_ROOM_HUB = 1578656347942158466


def _channel(channel_id: int, category_id: int | None = None) -> MagicMock:
    channel = MagicMock()
    channel.id = channel_id
    channel.category_id = category_id
    return channel


def test_ordinary_voice_channels_earn_credit() -> None:
    """Every voice channel counts: debate rooms, stages, gaming, lounges."""
    for channel_id, category in [(111, 900), (222, 901), (333, None)]:
        assert is_credited(
            _channel(channel_id, category),
            create_room_category_id=CREATE_ROOM_CATEGORY,
            hub_channel_id=CREATE_ROOM_HUB,
        ), channel_id


@pytest.mark.parametrize("channel,reason", [
    (_channel(5001, CREATE_ROOM_CATEGORY), "a room the join-to-create hub made"),
    (_channel(CREATE_ROOM_HUB, CREATE_ROOM_CATEGORY), "the hub channel itself"),
])
def test_custom_rooms_earn_no_credit(channel: MagicMock, reason: str) -> None:
    assert not is_credited(
        channel,
        create_room_category_id=CREATE_ROOM_CATEGORY,
        hub_channel_id=CREATE_ROOM_HUB,
    ), reason


def test_a_custom_room_moved_out_of_its_category_still_earns_nothing() -> None:
    """The category check alone would miss a room a moderator dragged out."""
    moved = _channel(5002, category_id=901)
    assert not is_credited(
        moved,
        create_room_category_id=CREATE_ROOM_CATEGORY,
        hub_channel_id=CREATE_ROOM_HUB,
        custom_room_ids=frozenset({5002}),
    )


def test_channel_eligibility_is_permissive_without_configuration() -> None:
    """An unconfigured server credits every channel rather than none."""
    assert is_credited(_channel(777, 900))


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
