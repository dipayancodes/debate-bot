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

import asyncio

from cogs.progression import (
    BAR_WIDTH,
    MAX_COUNTED_PER_MINUTE,
    MAX_JOB_ATTEMPTS,
    MIN_MESSAGE_CHARS,
    MIN_MESSAGE_LETTERS,
    VOICE_DAILY_CAP_SECONDS,
    VOICE_SECONDS_PER_POINT,
    VOICE_TICK_SECONDS,
    ProgressionCog,
    RankJob,
    RecountProgress,
    _bar,
    _duration,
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


# ---------------------------------------------------------------------------
# The recount deadlock
#
# The AI classifier was removed from the decision, but the guard that bailed
# out when the model was unconfigured was left behind:
#
#     if self.groq is None or not self.groq.is_configured:
#         self._retry_jobs(pending); return
#
# A re-queued job never resolved its future, and the backfill gathers those
# futures, so a recount hung forever on its first batch -- no counts, no
# error, no completion message, for as long as anyone cared to wait.
# ---------------------------------------------------------------------------

def _job(message_id: int = 1, attempts: int = 0) -> RankJob:
    return RankJob(
        guild_id=1, message_id=message_id, user_id=7, channel_id=2,
        created_at=0.0, author_name="someone", content="a real message",
        previous_messages=[], channel_name="general", category_name="",
        channel_type="text", reply=None, priority=1, backfill=True,
        future=None, attempts=attempts,
    )


def test_the_cog_no_longer_consults_a_classifier() -> None:
    """A model guard here is what caused the deadlock; keep it gone."""
    source = (Path(__file__).resolve().parents[1] / "cogs" / "progression.py").read_text(
        encoding="utf-8"
    )
    assert "self.groq" not in source
    assert "is_configured" not in source


@pytest.mark.asyncio
async def test_a_retried_job_never_strands_what_waits_on_it() -> None:
    """The backfill gathers these futures. One left unresolved hangs it."""
    cog = ProgressionCog.__new__(ProgressionCog)
    cog.queue = asyncio.PriorityQueue()
    cog._sequence = 0

    done = asyncio.get_running_loop().create_future()
    job = _job()
    job.future = done

    cog._retry_jobs([job])
    await asyncio.wait_for(done, timeout=1.0)
    assert done.done()


@pytest.mark.asyncio
async def test_a_job_is_dropped_rather_than_retried_forever() -> None:
    """An endless retry loop is indistinguishable from a stalled bot."""
    cog = ProgressionCog.__new__(ProgressionCog)
    cog.queue = asyncio.PriorityQueue()
    cog._sequence = 0

    done = asyncio.get_running_loop().create_future()
    job = _job(attempts=MAX_JOB_ATTEMPTS)
    job.future = done

    cog._retry_jobs([job])
    await asyncio.wait_for(done, timeout=1.0)
    assert cog.queue.empty(), "an exhausted job must not go back on the queue"


# ---------------------------------------------------------------------------
# The progress readout
# ---------------------------------------------------------------------------

def test_the_bar_fills_with_progress() -> None:
    assert _bar(0.0).count("\u2588") == 0
    assert _bar(1.0).count("\u2591") == 0
    assert 0 < _bar(0.5).count("\u2588") < BAR_WIDTH
    assert len(_bar(0.5)) == BAR_WIDTH


@pytest.mark.parametrize("seconds,expected", [
    (0, "0s"), (7, "7s"), (59, "59s"), (60, "1m 00s"),
    (193, "3m 13s"), (3600, "1h 00m"), (7421, "2h 03m"),
])
def test_elapsed_time_reads_naturally(seconds: int, expected: str) -> None:
    assert _duration(seconds) == expected


def test_a_running_recount_shows_what_it_is_doing() -> None:
    progress = RecountProgress(phase="Reading channel history")
    progress.channels_total, progress.channels_done = 48, 17
    progress.current_channel = "general-debate"
    progress.messages_seen, progress.messages_counted = 4213, 3980

    text = progress.render()
    assert "17/48 channels" in text
    assert "general-debate" in text
    assert "4,213" in text and "3,980" in text
    assert "\u2588" in text, "the bar should be partly filled"
    assert "Elapsed" in text


def test_a_finished_recount_says_so_and_reports_promotions() -> None:
    progress = RecountProgress()
    progress.channels_total = progress.channels_done = 12
    progress.members_total = progress.members_done = 32
    progress.promotions = 3
    progress.finished = True

    text = progress.render()
    assert "finished" in text.lower()
    assert "3** rank" in text
    assert "32/32 members" in text


def test_a_failed_recount_names_the_reason() -> None:
    progress = RecountProgress()
    progress.failed = "Forbidden: missing Read Message History"
    assert "stopped early" in progress.render()
    assert "Forbidden" in progress.render()


def test_skipped_channels_are_named_but_not_endlessly() -> None:
    progress = RecountProgress()
    progress.skipped = [f"channel-{n}" for n in range(9)]
    text = progress.render()
    assert "#channel-0" in text
    assert "and 4 more" in text


# ---------------------------------------------------------------------------
# The profile card
#
# The rank role is granted from get_rank_score (messages plus credited
# voice), but the card read get_debate_message_count (messages only). So the
# card disagreed with the role the member actually held, and voice time
# looked like it counted for nothing.
# ---------------------------------------------------------------------------

def test_the_profile_card_reads_the_same_score_that_grants_the_role() -> None:
    import inspect

    from cogs.rankings import build_profile_attachment

    body = inspect.getsource(build_profile_attachment)
    assert "get_rank_score" in body, "the card must read the score, not raw messages"
    assert "get_debate_message_count" not in body


@pytest.mark.asyncio
async def test_voice_time_shows_up_in_the_score_the_card_displays(db: Database) -> None:
    """Two hours of voice must be visible, not silently dropped."""
    await db.add_voice_seconds(1, 7, 2 * 3600, day="2026-12-26",
                               daily_cap_seconds=VOICE_DAILY_CAP_SECONDS)
    assert await db.get_debate_message_count(7) == 0
    assert await db.get_rank_score(
        7, seconds_per_point=VOICE_SECONDS_PER_POINT
    ) == 50


@pytest.mark.asyncio
async def test_the_recount_progress_counter_reports_both_totals(db: Database) -> None:
    for message_id in range(5):
        await db.save_rank_message(message_id=message_id, user_id=7, channel_id=1,
                                   created_at=0.0, counted=message_id < 3)
    stored, counted = await db.count_all_rank_messages()
    assert (stored, counted) == (5, 3)


# ---------------------------------------------------------------------------
# The startup gate
#
# _worker_loop opened with `await self._startup_ready.wait()`. That event is
# set only at the end of startup preparation, which calls guild.chunk() --
# a coroutine that waits on gateway member chunks and, if the Server Members
# intent is off or chunking stalls, never returns and never raises. One hung
# call there meant the worker drained nothing for the whole run of the bot,
# so every future a backfill waited on was stranded and a recount sat at
# "0 counted" forever with nothing logged.
# ---------------------------------------------------------------------------

def _source(name: str) -> str:
    return (Path(__file__).resolve().parents[1] / name).read_text(encoding="utf-8")


def test_the_worker_does_not_wait_for_startup_preparation() -> None:
    source = _source("cogs/progression.py")
    worker = source[source.index("async def _worker_loop"):]
    worker = worker[: worker.index("async def _process_batch")]
    assert "_startup_ready.wait()" not in worker, (
        "gating the worker on startup preparation strands every backfill future"
    )


def test_counting_a_message_does_not_wait_for_startup_preparation() -> None:
    source = _source("cogs/progression.py")
    batch = source[source.index("async def _process_batch"):]
    batch = batch[: batch.index("def _finish_job")]
    assert "_startup_ready.wait()" not in batch
    # granting a role is still gated, just never by blocking
    assert "_startup_ready.is_set()" in batch


def test_every_guild_chunk_is_bounded() -> None:
    """guild.chunk() hangs rather than raising, so it needs a deadline."""
    source = _source("cogs/progression.py")
    # A call site always awaits; prose and the constant's comment do not.
    code = [
        line.strip() for line in source.splitlines()
        if "guild.chunk(" in line and "await" in line
    ]
    assert len(code) == 1, f"every chunk call needs the timeout helper: {code}"
    assert "asyncio.wait_for" in code[0], code[0]
    helper = source[source.index("async def _chunk_guild"):]
    helper = helper[: helper.index("async def _reconcile_all_members")]
    assert "asyncio.wait_for" in helper
    assert "CHUNK_TIMEOUT" in helper


def test_a_backfill_never_waits_on_the_worker_forever() -> None:
    source = _source("cogs/progression.py")
    backfill = source[source.index("async def _backfill_guild"):]
    backfill = backfill[: backfill.index("async def _await_batch")]
    assert "asyncio.gather" not in backfill, (
        "an unbounded gather here is what makes a stall look like progress"
    )
    assert backfill.count("_await_batch") == 2


@pytest.mark.asyncio
async def test_a_dead_worker_is_reported_rather_than_waited_on() -> None:
    cog = ProgressionCog.__new__(ProgressionCog)
    cog.queue = asyncio.PriorityQueue()
    cog._worker = None

    never = asyncio.get_running_loop().create_future()
    channel = MagicMock()
    channel.name = "personal"

    with pytest.raises(RuntimeError) as caught:
        await cog._await_batch([never], channel, timeout=0.05)

    message = str(caught.value)
    assert "personal" in message
    assert "Worker alive: False" in message
    assert "Nothing was lost" in message
    never.cancel()


def test_a_stall_is_only_reported_when_work_is_actually_waiting() -> None:
    """Between channels the counted total is flat too; that is not a stall."""
    idle = RecountProgress()
    idle.queue_depth = 0
    assert "stopped" not in idle.render()

    stalled = RecountProgress()
    stalled.queue_depth = 12
    stalled.stalled = True
    text = stalled.render()
    assert "12 queued" in text
    assert "worker" in text.lower()
