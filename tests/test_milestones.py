"""New ranks and achievements in #member-milestones, and the monthly leaderboard."""

from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio
from PIL import Image

from cogs.milestones import ACHIEVEMENT_ROLES, MilestonesCog
from cogs.rankings import RankingsCog, month_before
from config import Config
from database import Database
from utils import cards
from utils.progression import PROGRESSION_RANKS
from utils.role_catalog import ROLE_CATALOG

GUILD, MILESTONES, LEADERBOARD, MUTED = 1, 20, 21, 90


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "milestones.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


@pytest.fixture(autouse=True)
def no_pictures(monkeypatch: pytest.MonkeyPatch) -> None:
    async def nothing(*_: Any, **__: Any) -> None:
        return None

    async def nobody(people: Any, *_: Any, **__: Any) -> list[None]:
        return [None for _ in people]

    monkeypatch.setattr(cards, "avatar_of", nothing)
    monkeypatch.setattr(cards, "avatars_of", nobody)


def _role(number: int, name: str) -> SimpleNamespace:
    return SimpleNamespace(id=number, name=name)


class Server:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.members: dict[int, MagicMock] = {}
        self.channels: dict[int, MagicMock] = {}
        for number in (MILESTONES, LEADERBOARD):
            channel = MagicMock(spec=discord.TextChannel)
            channel.send = AsyncMock()
            self.channels[number] = channel
        self.guild = MagicMock(spec=discord.Guild)
        self.guild.id, self.guild.chunked, self.guild.roles = GUILD, True, [_role(MUTED, "Muted")]
        self.guild.get_channel.side_effect = self.channels.get
        self.guild.get_member.side_effect = self.members.get
        self.guild.get_role.side_effect = {MUTED: self.guild.roles[0]}.get
        self.bot = MagicMock()
        self.bot.db, self.bot.guilds = db, [self.guild]
        self.bot.get_guild.side_effect = {GUILD: self.guild}.get
        self.bot.config = Config(
            token="dummy", member_milestones_channel_id=MILESTONES, muted_role_id=MUTED,
            channel_ids={"leaderboard": LEADERBOARD},
        )
        self.cog = MilestonesCog(self.bot)

    def member(self, number: int, name: str, *roles: SimpleNamespace) -> MagicMock:
        member = MagicMock(spec=discord.Member)
        member.id, member.bot, member.mention, member.guild = number, False, f"<@{number}>", self.guild
        member.display_name, member.name, member.roles = name, name.casefold(), list(roles)
        self.members[number] = member
        self.guild.members, self.guild.member_count = list(self.members.values()), len(self.members)
        return member

    def posts(self, channel: int = MILESTONES) -> list[Any]:
        return [call for call in self.channels[channel].send.await_args_list]


def _picture(call: Any) -> tuple[int, int]:
    file = call.kwargs["file"]
    assert isinstance(file, discord.File) and file.description
    with Image.open(io.BytesIO(file.fp.read())) as image:
        return image.size


# --------------------------------------------------------------------------
# Ranks
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_new_rank_is_posted_with_a_ping_and_a_card(db: Database) -> None:
    server = Server(db)
    asha = server.member(5, "Asha")
    await server.cog.on_rank_reached(asha, 2)
    (post,) = server.posts()
    assert post.args[0] == f"<@5> ranked up! You are now **{PROGRESSION_RANKS[2][0]}**."
    pings = post.kwargs["allowed_mentions"]
    assert pings.users == [asha] and not pings.roles and not pings.everyone
    assert _picture(post) == (1100, 580)

    await server.cog.on_rank_reached(asha, 2)       # the role was taken away and came back
    assert len(server.posts()) == 1
    await server.cog.on_rank_reached(asha, 3)
    assert len(server.posts()) == 2


@pytest.mark.parametrize("index", range(len(PROGRESSION_RANKS)))
def test_the_rank_card_can_be_drawn_for_every_rank(index: int) -> None:
    following = PROGRESSION_RANKS[index + 1][:2] if index + 1 < len(PROGRESSION_RANKS) else None
    png = cards.render_rank_up_card(
        name="Maximilian von Habsburg-Lothringen", avatar=None, rank_name=PROGRESSION_RANKS[index][0],
        rank_index=index, ranks=len(PROGRESSION_RANKS), points=PROGRESSION_RANKS[index][1], following=following,
    )
    assert png.startswith(b"\x89PNG")


# --------------------------------------------------------------------------
# Achievements
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_database_tells_about_every_new_achievement_once(db: Database) -> None:
    told: list[tuple[str, dict[str, Any]]] = []
    db.on_event = lambda name, payload: told.append((name, payload))
    for _ in range(2):
        await db.finish_debate(await _debate(db), forced_winner="for")
    unlocked = [payload for name, payload in told if name == "achievement_unlocked"]
    assert [(one["user_id"], one["code"]) for one in unlocked] == [(5, "first_win")]
    names = [name for name, _ in told]
    assert names.index("achievement_unlocked") > names.index("debate_finished")

    assert await db.award_achievement(GUILD, 5, "mind_changer", "Mind Changer", "Persuaded someone.")
    assert not await db.award_achievement(GUILD, 5, "mind_changer", "Mind Changer", "Persuaded someone.")
    assert [payload["code"] for name, payload in told if name == "achievement_unlocked"] == ["first_win", "mind_changer"]


async def _debate(db: Database) -> int:
    """A debate between members 5 and 6, on their way to a result."""
    cur = await db.conn.execute(
        "INSERT INTO debates (guild_id, channel_id, creator_id, topic, status, created_at) VALUES (?, 2, 5, 'Cats', 'active', 1)",
        (GUILD,),
    )
    for user, side in ((5, "for"), (6, "against")):
        await db.conn.execute(
            "INSERT INTO debate_participants (debate_id, user_id, side, joined_at) VALUES (?, ?, ?, 1)",
            (cur.lastrowid, user, side),
        )
    await db.conn.commit()
    return int(cur.lastrowid)


@pytest.mark.asyncio
async def test_an_achievement_is_posted_with_a_ping_and_a_card(db: Database) -> None:
    server = Server(db)
    server.member(5, "Asha")
    unlocked = dict(guild_id=GUILD, user_id=5, code="first_win", title="First Victory", description="Won your first debate.")
    await server.cog.on_achievement_unlocked(unlocked)
    (post,) = server.posts()
    assert post.args[0] == "<@5> got the achievement **First Victory**!"
    assert _picture(post) == (1100, 640)


@pytest.mark.asyncio
async def test_somebody_who_left_is_not_congratulated(db: Database) -> None:
    server = Server(db)
    await server.cog.on_achievement_unlocked(dict(guild_id=GUILD, user_id=99, code="x", title="X", description="X"))
    assert server.posts() == []


@pytest.mark.asyncio
async def test_an_achievement_role_given_by_the_team_is_posted(db: Database) -> None:
    server = Server(db)
    before = server.member(5, "Asha", _role(1, "Debater"))
    after = server.member(5, "Asha", _role(1, "Debater"), _role(2, "Best Argument"), _role(3, "Movie Night"))
    await server.cog.on_member_update(before, after)
    (post,) = server.posts()
    assert post.args[0] == "<@5> got the role **Best Argument**!"
    await server.cog.on_member_update(after, before)        # taken away again: nothing to celebrate
    assert len(server.posts()) == 1


@pytest.mark.asyncio
async def test_an_achievement_and_its_role_are_one_post(db: Database) -> None:
    server = Server(db)
    before, after = server.member(5, "Asha"), server.member(5, "Asha", _role(2, "Tournament Champion"))
    await server.cog.on_achievement_unlocked(
        dict(guild_id=GUILD, user_id=5, code="tournament_champion", title="Tournament Champion", description="Won a server tournament.")
    )
    await server.cog.on_member_update(before, after)
    assert len(server.posts()) == 1


@pytest.mark.asyncio
async def test_roles_that_come_back_after_a_mute_are_not_new(db: Database) -> None:
    server = Server(db)
    before = server.member(5, "Asha", _role(MUTED, "Muted"))
    before.roles = [server.guild.roles[0]]
    after = server.member(5, "Asha", _role(2, "Founding Member"))
    await server.cog.on_member_update(before, after)
    assert server.posts() == []


@pytest.mark.asyncio
async def test_a_role_somebody_already_has_is_not_posted_with_the_next_one(db: Database) -> None:
    server = Server(db)
    before = server.member(5, "Asha", _role(2, "Founding Member"))
    after = server.member(5, "Asha", _role(2, "Founding Member"), _role(3, "Movie Night"))
    await server.cog.on_member_update(before, after)
    helper, promoted = server.member(6, "Helper"), server.member(6, "Helper", _role(2, "Founding Member"))
    promoted.bot = True
    await server.cog.on_member_update(helper, promoted)
    assert server.posts() == []


@pytest.mark.asyncio
async def test_a_channel_that_refuses_the_post_breaks_nothing(db: Database) -> None:
    server = Server(db)
    server.channels[MILESTONES].send.side_effect = discord.HTTPException(MagicMock(status=403), "Missing Permissions")
    await server.cog.on_rank_reached(server.member(5, "Asha"), 2)
    server.channels.clear()
    await server.cog.on_rank_reached(server.member(6, "Bo"), 2)


def test_every_achievement_role_of_the_server_is_known() -> None:
    assert set(ACHIEVEMENT_ROLES) == {role.name for role in ROLE_CATALOG if role.category == "Achievements"}


@pytest.mark.parametrize("title,facts", ACHIEVEMENT_ROLES.items())
def test_the_achievement_card_can_be_drawn(title: str, facts: tuple[str, str, str]) -> None:
    png = cards.render_unlocked_card(name="阿莎", avatar=None, title=title, how=facts[1], emblem=facts[2], earned_at=1.0)
    assert png.startswith(b"\x89PNG")


# --------------------------------------------------------------------------
# The leaderboard of a month
# --------------------------------------------------------------------------

NEW_YEAR = datetime(2027, 1, 1, 0, 0, 30, tzinfo=timezone.utc)


async def _wrote(db: Database, user: int, number: int, at: datetime) -> None:
    for index in range(number):
        await db.save_rank_message(
            message_id=int(at.timestamp() * 1000) + user * 1000 + index, user_id=user, channel_id=5,
            created_at=at.timestamp(), counted=True,
        )


@pytest.mark.parametrize("now,start,end", [
    (NEW_YEAR, (2026, 12, 1), (2027, 1, 1)),
    (datetime(2027, 3, 31, 23, 59, tzinfo=timezone.utc), (2027, 2, 1), (2027, 3, 1)),
    (datetime(2028, 3, 1, tzinfo=timezone.utc), (2028, 2, 1), (2028, 3, 1)),
    # Half past four in the morning in India is still the month before in UTC
    (datetime(2027, 2, 1, 4, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))), (2026, 12, 1), (2027, 1, 1)),
])
def test_the_month_that_is_over(now: datetime, start: tuple, end: tuple) -> None:
    assert month_before(now) == (datetime(*start, tzinfo=timezone.utc), datetime(*end, tzinfo=timezone.utc))


@pytest.mark.asyncio
async def test_the_leaderboard_of_a_month_is_posted_once_and_pings_nobody(db: Database) -> None:
    server = Server(db)
    for number, name in ((5, "Asha"), (6, "Bo"), (7, "Cem")):
        server.member(number, name)
    await _wrote(db, 5, 3, datetime(2026, 12, 1, tzinfo=timezone.utc))
    await _wrote(db, 5, 40, datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc))     # before December
    await _wrote(db, 6, 5, datetime(2026, 12, 31, 23, 59, 59, tzinfo=timezone.utc))
    await _wrote(db, 7, 60, datetime(2027, 1, 1, tzinfo=timezone.utc))                    # after it
    await db.add_voice_seconds(GUILD, 5, 3600, day="2026-12-31", daily_cap_seconds=7200)
    await db.add_voice_seconds(GUILD, 6, 7200, day="2027-01-01", daily_cap_seconds=7200)

    cog = RankingsCog(server.bot)
    assert await cog.post_month(server.guild, NEW_YEAR) is True
    (post,) = server.posts(LEADERBOARD)
    assert post.args[0].startswith("**Leaderboard for December 2026**")
    assert "<@" not in post.args[0]
    pings = post.kwargs["allowed_mentions"]
    assert not pings.users and not pings.roles and not pings.everyone
    words = post.kwargs["file"].description.splitlines()
    assert words[0] == "Leaderboard for December 2026"
    assert [line.split(",")[0] for line in words[1:]] == ["1st: Asha", "2nd: Bo"]
    assert _picture(post) == (1100, 700)

    assert await cog.post_month(server.guild, NEW_YEAR + timedelta(days=2)) is False
    assert await RankingsCog(server.bot).post_month(server.guild, NEW_YEAR) is False       # also after a restart
    assert await cog.post_month(server.guild, datetime(2027, 2, 1, tzinfo=timezone.utc)) is True
    assert "January 2027" in server.posts(LEADERBOARD)[-1].args[0]


@pytest.mark.asyncio
async def test_a_month_without_points_is_passed_over(db: Database) -> None:
    server = Server(db)
    server.member(5, "Asha")
    assert await RankingsCog(server.bot).post_month(server.guild, NEW_YEAR) is False
    assert server.posts(LEADERBOARD) == []


@pytest.mark.asyncio
async def test_an_old_month_is_not_dug_up(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(db)
    cog = RankingsCog(server.bot)
    cog.post_month = AsyncMock()  # type: ignore[method-assign]

    async def at(day: int) -> int:
        cog.post_month.reset_mock()
        clock = MagicMock(wraps=datetime)
        clock.now.return_value = datetime(2027, 1, day, 12, tzinfo=timezone.utc)
        monkeypatch.setattr("cogs.rankings.datetime", clock)
        await RankingsCog.monthly_loop.coro(cog)
        return cog.post_month.await_count

    assert [await at(day) for day in (1, 10, 11, 31)] == [1, 1, 0, 0]


@pytest.mark.asyncio
async def test_a_failed_post_is_tried_again_an_hour_later(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(db)
    cog = RankingsCog(server.bot)
    cog.post_month = AsyncMock(side_effect=RuntimeError("Discord is down"))  # type: ignore[method-assign]
    clock = MagicMock(wraps=datetime)
    monkeypatch.setattr("cogs.rankings.datetime", clock)
    for minutes, tries in ((0, 1), (1, 1), (59, 1), (61, 2)):
        clock.now.return_value = NEW_YEAR + timedelta(minutes=minutes)
        await RankingsCog.monthly_loop.coro(cog)
        assert cog.post_month.await_count == tries, minutes
