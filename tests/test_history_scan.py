"""Reading the message history, so that every message ever written is counted once.

The scan once asked Discord for ``limit=100``. That is a total and not a page
size, so it read the first hundred messages of each channel, marked the
channel as finished, and the leaderboard was built on those.
"""

from __future__ import annotations

import asyncio
import random
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator

import discord
import pytest
import pytest_asyncio

import cogs.progression as progression
from cogs.progression import MAX_COUNTED_PER_MINUTE, ProgressionCog, RecountProgress, _same_text
from database import Database

GUILD, CHANNEL = 1, 500
START = datetime(2026, 11, 1, tzinfo=timezone.utc)
WORDS = "liberty duty reason evidence virtue policy market culture science history nation language ethics power".split()


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "history.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


def _refusal(kind: type[discord.HTTPException], status: int) -> discord.HTTPException:
    return kind(SimpleNamespace(status=status, reason="no"), "refused")  # type: ignore[arg-type]


class Channel:
    """A channel whose history behaves as Discord's does, limit and all."""

    def __init__(self, channel_id: int = CHANNEL) -> None:
        self.id, self.name = channel_id, f"channel-{channel_id}"
        self.messages: list[Any] = []
        self.requests = 0
        self.failures: deque[tuple[int, Exception]] = deque()  # (after how many messages, what)
        self.random = random.Random(channel_id)

    @property
    def last_message_id(self) -> int | None:
        return self.messages[-1].id if self.messages else None

    def write(self, user_id: int, content: str | None = None, *, minutes: float = 5, **more: Any) -> Any:
        when = (self.messages[-1].created_at if self.messages else START) + timedelta(minutes=minutes)
        text = content if content is not None else " ".join(
            [str(self.random.random()), *self.random.sample(WORDS, 5)]
        )
        message = SimpleNamespace(**{
            # As on Discord, no two messages have the same ID, whatever channel they are in
            "id": discord.utils.time_snowflake(when) + (self.id % 1000 << 12) + len(self.messages) % 4096,
            "created_at": when, "content": text,
            "author": SimpleNamespace(id=user_id, bot=False), "channel": self, "webhook_id": None,
            "type": discord.MessageType.default, **more,
        })
        self.messages.append(message)
        return message

    async def history(self, *, limit: int | None = 100, after: Any = None, oldest_first: bool = False) -> AsyncIterator[Any]:
        assert oldest_first
        self.requests += 1
        start = after.id if after else 0
        for index, message in enumerate([m for m in self.messages if m.id > start][:limit]):
            if self.failures and self.failures[0][0] <= index:
                raise self.failures.popleft()[1]
            yield message
        if self.failures and self.failures[0][0] == 0:
            raise self.failures.popleft()[1]


def _cog(db: Database, monkeypatch: pytest.MonkeyPatch, *channels: Channel, excluded: tuple[Channel, ...] = ()) -> tuple[ProgressionCog, Any]:
    guild = SimpleNamespace(id=GUILD, text_channels=[*channels, *excluded], threads=[], forums=[], members=[])
    cog = ProgressionCog(SimpleNamespace(db=db, config=SimpleNamespace()))

    async def rankable(_: Any) -> list[Channel]:
        return list(channels)

    async def loaded(_: Any) -> bool:
        return True

    async def no_wait(_: float) -> None:
        await real_sleep(0)

    real_sleep = asyncio.sleep
    monkeypatch.setattr(cog, "_backfill_channels", rankable)
    monkeypatch.setattr(cog, "_chunk_guild", loaded)
    monkeypatch.setattr(progression.asyncio, "sleep", no_wait)
    return cog, guild


async def _scan(cog: ProgressionCog, guild: Any, **how: Any) -> RecountProgress:
    progress = RecountProgress()
    await asyncio.wait_for(cog._run_scan(guild, progress, **how), timeout=30)
    return progress


async def _counted(db: Database) -> dict[int, int]:
    return {int(row["user_id"]): int(row["messages"]) for row in await db.list_rank_activity()}


# ---------------------------------------------------------------------------
# Who is told about a new rank
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_rank_reached_while_the_bot_was_off_is_announced_and_a_recount_is_not(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    channel = Channel()
    channel.write(10)
    cog, guild = _cog(db, monkeypatch, channel)
    guild.members = [SimpleNamespace(id=10, bot=False, roles=[], guild=guild)]
    announced: list[bool] = []

    async def reconcile(_: Any, *, announce: bool) -> None:
        announced.append(announce)

    monkeypatch.setattr(cog, "_reconcile_member", reconcile)
    monkeypatch.setattr(cog, "_rank_index_of", lambda _: 0)
    await _scan(cog, guild, rebuild=True)
    assert announced == [False]

    channel.write(10)       # written while the bot was away
    await _scan(cog, guild)
    assert announced == [False, True]
    await _scan(cog, guild)
    assert announced == [False, True]       # nothing new, nobody is looked at


# ---------------------------------------------------------------------------
# Everything is read
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_channel_is_read_to_its_end(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fault behind the wrong leaderboard: only the first hundred were read."""
    channel = Channel()
    for author, messages in ((10, 100), (20, 430)):
        for _ in range(messages):
            channel.write(author)
    cog, guild = _cog(db, monkeypatch, channel)
    progress = await _scan(cog, guild, rebuild=True)
    assert await _counted(db) == {10: 100, 20: 430}
    assert progress.finished and progress.messages_seen == 530 and progress.messages_counted == 530


@pytest.mark.asyncio
async def test_channels_an_older_version_called_finished_are_read_again(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    for _ in range(250):
        channel.write(10)
    for message in channel.messages[:100]:
        await db.save_rank_message(message_id=message.id, user_id=10, channel_id=CHANNEL,
                                   created_at=message.created_at.timestamp(), counted=True, classified_at=1.0)
    await db.finish_rank_channel(GUILD, CHANNEL, read_up_to=channel.messages[99].id, started_at=0.0)
    cog, guild = _cog(db, monkeypatch, channel)
    flag = f"{progression.FULL_HISTORY_FLAG}_{GUILD}"
    assert not await db.migration_flag_exists(flag)
    await _scan(cog, guild, rebuild=True)
    assert await _counted(db) == {10: 250}
    assert await db.migration_flag_exists(flag), "the next start must not read everything again"


@pytest.mark.asyncio
async def test_the_first_start_after_the_update_rebuilds_and_later_ones_do_not(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    for _ in range(120):
        channel.write(10)
    cog, guild = _cog(db, monkeypatch, channel)
    shown: list[RecountProgress] = []

    async def prepared(_: Any) -> None:
        return None

    async def follow(progress: RecountProgress, *_: Any) -> None:
        shown.append(progress)

    monkeypatch.setattr(cog, "_prepare_roles", prepared)
    monkeypatch.setattr(cog, "_follow", follow)
    await cog._start_counting(guild, {})
    await asyncio.sleep(0)
    assert await _counted(db) == {10: 120} and len(shown) == 1, "the owner can see this one in the bot log"

    channel.requests = 0
    await cog._start_counting(guild, await db.latest_rank_message_ids())
    await asyncio.sleep(0)
    assert channel.requests == 0 and len(shown) == 1, "an ordinary start is quiet and asks for nothing"


# ---------------------------------------------------------------------------
# The rules are those of a new message
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_history_is_judged_like_a_new_message(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    channel.write(10, "that is a fair point")
    for skipped in ("lol", "🔥🔥🔥🔥🔥🔥🔥🔥", "https://example.com/an/article", "/rank please", "That is a fair point"):
        channel.write(10, skipped)
    channel.write(10, "that is a fair point", minutes=60 * 25)  # a day later it is a new remark
    channel.write(10, "somebody pinned a message", type=discord.MessageType.pins_add)
    channel.write(30, author=SimpleNamespace(id=30, bot=True))
    channel.write(40, webhook_id=9)
    removed = channel.write(10)
    await db.conn.execute(
        "INSERT INTO moderation_logs (guild_id, user_id, action, reason, message_id, created_at) "
        "VALUES (1, 10, 'delete', '', ?, 0)", (removed.id,))
    await db.conn.commit()
    cog, guild = _cog(db, monkeypatch, channel)
    await _scan(cog, guild, rebuild=True)
    assert await _counted(db) == {10: 2}


@pytest.mark.asyncio
async def test_a_burst_counts_as_far_as_the_limit_per_minute(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    for _ in range(40):
        channel.write(10, minutes=1 / 60)
    channel.write(10, minutes=2)
    channel.write(20, minutes=0)
    cog, guild = _cog(db, monkeypatch, channel)
    for _ in range(2):  # reading it again comes to the same result
        await _scan(cog, guild, rebuild=True)
        assert await _counted(db) == {10: MAX_COUNTED_PER_MINUTE + 1, 20: 1}


@pytest.mark.asyncio
async def test_a_remark_in_another_channel_months_earlier_is_not_a_repeat(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """Channels are read one after the other, so times jump back and forth."""
    recent: deque[tuple[float, str]] = deque()
    march, january = 90 * 86400.0, 5 * 86400.0
    assert not ProgressionCog._repeats(recent, "good morning everyone", march)
    assert not ProgressionCog._repeats(recent, "good morning everyone", january)
    assert ProgressionCog._repeats(recent, "good morning everyone!", january + 60)


@pytest.mark.parametrize("first,second,same", [
    ("good morning everyone", "good morning everyone!", True),
    ("i agree with the motion", "i agree with the motion", True),
    ("i agree with the motion", "i oppose the motion", False),
    ("yes i think that is right", "yes i think that is right because the evidence shows it", False),
    ("the market will decide this", "the state must decide this", False),
])
def test_what_counts_as_the_same_text(first: str, second: str, same: bool) -> None:
    assert _same_text(first, second) is same and _same_text(second, first) is same


# ---------------------------------------------------------------------------
# Counting again
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_points_never_dip_while_everything_is_read_again(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    for _ in range(350):
        channel.write(10)
    cog, guild = _cog(db, monkeypatch, channel)
    await _scan(cog, guild, rebuild=True)
    seen: list[int] = []
    save = db.save_rank_page

    async def watched(*args: Any, **kwargs: Any) -> None:
        seen.append((await _counted(db))[10])
        await save(*args, **kwargs)
        seen.append((await _counted(db))[10])

    monkeypatch.setattr(db, "save_rank_page", watched)
    await _scan(cog, guild, rebuild=True)
    assert len(seen) == 8 and set(seen) == {350}


@pytest.mark.asyncio
async def test_what_is_gone_from_discord_stops_counting(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel, staff = Channel(), Channel(900)
    for _ in range(5):
        channel.write(10)
    old = dict(user_id=10, created_at=5.0, counted=True, classified_at=1.0)
    await db.save_rank_message(message_id=1, channel_id=CHANNEL, **old)          # deleted while nobody looked
    await db.save_rank_message(message_id=2, channel_id=staff.id, **old)         # its channel no longer counts
    await db.save_rank_message(message_id=3, channel_id=12345, **old)            # its channel was deleted
    cog, guild = _cog(db, monkeypatch, channel, excluded=(staff,))
    await _scan(cog, guild, rebuild=True)
    assert await _counted(db) == {10: 6}, "points from a channel that was deleted are kept"


@pytest.mark.asyncio
async def test_a_message_deleted_while_its_page_is_read_stays_deleted(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    for _ in range(3):
        channel.write(10)
    assert await db.record_deleted_rank_messages([channel.messages[1].id, 4242]) == 0
    cog, guild = _cog(db, monkeypatch, channel)
    await _scan(cog, guild, rebuild=True)
    assert await _counted(db) == {10: 2}
    assert await db.record_deleted_rank_messages([m.id for m in channel.messages]) == 2
    assert await _counted(db) == {}


# ---------------------------------------------------------------------------
# Interruptions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_messages_written_while_the_bot_was_off_are_collected(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    for _ in range(150):
        channel.write(10)
    cog, guild = _cog(db, monkeypatch, channel)
    await _scan(cog, guild, rebuild=True)
    live = channel.write(20)  # the bot saw this one arrive
    await db.save_rank_message(message_id=live.id, user_id=20, channel_id=CHANNEL,
                               created_at=live.created_at.timestamp(), counted=True)
    resume_from = await db.latest_rank_message_ids()
    for _ in range(130):
        channel.write(30)  # and none of these
    after = channel.write(40)  # this one came in while the bot was starting
    await db.save_rank_message(message_id=after.id, user_id=40, channel_id=CHANNEL,
                               created_at=after.created_at.timestamp(), counted=True)
    progress = await _scan(cog, guild, resume_from=resume_from)
    assert await _counted(db) == {10: 150, 20: 1, 30: 130, 40: 1}
    assert progress.messages_seen == 131, "nothing that was counted already is read again"


@pytest.mark.asyncio
async def test_a_scan_that_was_cut_off_carries_on_where_it_stopped(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    for _ in range(450):
        channel.write(10)
    channel.failures.append((330, asyncio.CancelledError()))
    cog, guild = _cog(db, monkeypatch, channel)
    progress = RecountProgress()
    with pytest.raises(asyncio.CancelledError):
        await cog._run_scan(guild, progress, rebuild=True)
    assert "carries on" in progress.failed and progress.ended.is_set()
    assert await _counted(db) == {10: 300}
    assert await db.is_rank_rebuild_unfinished(GUILD)

    again = await _scan(cog, guild)
    assert again.messages_seen == 150
    assert await _counted(db) == {10: 450} and not await db.is_rank_rebuild_unfinished(GUILD)


@pytest.mark.asyncio
async def test_one_channel_in_trouble_does_not_cost_the_others_their_turn(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole scan used to stop at the first error."""
    shaky, closed, deleted, fine = (Channel(500 + index) for index in range(4))
    for channel in (shaky, closed, deleted, fine):
        for _ in range(120):
            channel.write(channel.id)
    shaky.failures.append((110, _refusal(discord.DiscordServerError, 503)))
    closed.failures.append((0, _refusal(discord.Forbidden, 403)))
    deleted.failures.append((0, _refusal(discord.NotFound, 404)))
    cog, guild = _cog(db, monkeypatch, shaky, closed, deleted, fine)
    progress = await _scan(cog, guild, rebuild=True)
    assert await _counted(db) == {500: 120, 503: 120}
    assert progress.finished and progress.channels_done == 4 and progress.skipped == ["channel-501"]


@pytest.mark.asyncio
async def test_a_channel_that_keeps_failing_is_given_up_and_named(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    channel.write(10)
    channel.failures.extend([(0, OSError("line dropped"))] * 5)
    cog, guild = _cog(db, monkeypatch, channel)
    progress = await _scan(cog, guild, rebuild=True)
    assert progress.finished and progress.skipped == [channel.name]
    assert channel.requests == progression.MAX_CHANNEL_ATTEMPTS
    assert await db.is_rank_rebuild_unfinished(GUILD), "the next start tries it again"


@pytest.mark.asyncio
async def test_losing_the_connection_remembers_where_it_was_lost(db: Database) -> None:
    cog = ProgressionCog(SimpleNamespace(db=db, config=SimpleNamespace(), guilds=[]))
    await db.save_rank_message(message_id=11, user_id=1, channel_id=CHANNEL, created_at=1.0, counted=True)
    await cog.on_ready()
    assert cog._resume_from is None
    await cog.on_disconnect()
    await db.save_rank_message(message_id=12, user_id=1, channel_id=CHANNEL, created_at=1.0, counted=True)
    await cog.on_disconnect()
    assert cog._resume_from == {CHANNEL: 11}, "the first drop counts, not the last"
    await cog.on_resumed()
    assert cog._resume_from is None, "Discord sends what was missed when a connection is resumed"


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------


class Interaction:
    """A command that was used: what it answered, and every edit after that."""

    def __init__(self, guild: Any) -> None:
        self.guild, self.shown, self.expired = guild, [], False
        self.response = self

    async def send_message(self, text: str, *, ephemeral: bool = False) -> None:
        self.shown.append(text)

    async def edit_original_response(self, *, content: str) -> None:
        if self.expired:
            raise _refusal(discord.NotFound, 404)
        self.shown.append(content)


@pytest.mark.asyncio
async def test_the_recount_command_reports_until_it_is_done(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    for _ in range(230):
        channel.write(10)
    cog, guild = _cog(db, monkeypatch, channel)
    used = Interaction(guild)
    await asyncio.wait_for(cog.rank_recount.callback(cog, used), timeout=30)  # type: ignore[arg-type]
    assert "finished" in used.shown[-1] and "230" in used.shown[-1]
    assert cog._scan is None


@pytest.mark.asyncio
async def test_a_second_recount_shows_the_one_that_is_running(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    cog, guild = _cog(db, monkeypatch, Channel())
    running = RecountProgress(phase="Reading channel history")
    running.channels_total, running.channels_done = 68, 12
    cog._scan = running
    used = Interaction(guild)
    task = asyncio.create_task(cog.rank_recount.callback(cog, used))  # type: ignore[arg-type]
    for _ in range(20):
        await asyncio.sleep(0)
    assert "12/68" in used.shown[-1]
    running.end()
    await asyncio.wait_for(task, timeout=5)
    assert "finished" in used.shown[-1] and not cog._tasks, "no second scan was started"


@pytest.mark.asyncio
async def test_two_recounts_at_the_same_moment_are_one(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    channel = Channel()
    for _ in range(30):
        channel.write(10)
    cog, guild = _cog(db, monkeypatch, channel)
    uses = [Interaction(guild), Interaction(guild)]
    await asyncio.wait_for(asyncio.gather(*(cog.rank_recount.callback(cog, use) for use in uses)), timeout=30)  # type: ignore[arg-type]
    assert channel.requests == 1
    assert all("finished" in use.shown[-1] for use in uses)


@pytest.mark.asyncio
async def test_after_the_reply_expires_one_message_in_the_log_goes_on(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """It used to post a new message every minute, for hours."""
    class LogMessage:
        texts: list[str] = []

        async def edit(self, *, embed: discord.Embed) -> "LogMessage":
            self.texts.append(embed.description or "")
            return self

    class Log:
        sent = 0

        async def send(self, *, embed: discord.Embed) -> LogMessage:
            Log.sent += 1
            return LogMessage()

    async def log_channel(*_: Any) -> Log:
        return Log()

    monkeypatch.setattr(progression, "resolve_log_channel", log_channel)
    monkeypatch.setattr(progression, "PROGRESS_LOG_INTERVAL", 0.01)
    cog, guild = _cog(db, monkeypatch)
    used = Interaction(guild)
    used.expired = True
    progress = RecountProgress()
    task = asyncio.create_task(cog._follow(progress, guild, used))  # type: ignore[arg-type]
    await asyncio.wait({task}, timeout=0.2)
    progress.end()
    await asyncio.wait_for(task, timeout=5)
    assert Log.sent == 1 and len(LogMessage.texts) > 2 and "finished" in LogMessage.texts[-1]
