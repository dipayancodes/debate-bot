"""Leaderboards, seasons and tournament places: who is ahead, and by how much."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio

import utils.member_cards as member_cards
from database import SEASON_SECONDS, Database
from utils.progression import VOICE_SECONDS_PER_POINT
from utils.standings import BOARDS, load_people, load_standings, ranked, standing_of

GUILD = 1


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "standings.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


def _guild(*here: int, bots: tuple[int, ...] = (), missing: int = 0) -> Any:
    """A server with these people in it, and this many whom Discord has not told the bot about."""
    members = [SimpleNamespace(id=uid, bot=uid in bots) for uid in (*here, *bots)]

    async def chunk(cache: bool = True) -> None:
        return None

    return SimpleNamespace(
        id=GUILD, members=members, member_count=len(members) + missing, chunked=not missing, chunk=chunk,
    )


async def _wrote(db: Database, user_id: int, messages: int, *, at: float | None = None, counted: bool = True) -> None:
    for _ in range(messages):
        _wrote.last += 1  # type: ignore[attr-defined]
        await db.save_rank_message(
            message_id=_wrote.last, user_id=user_id, channel_id=5,  # type: ignore[attr-defined]
            created_at=at or time.time(), counted=counted,
        )


_wrote.last = 0  # type: ignore[attr-defined]


def _places(standings: list[Any]) -> list[tuple[int, int]]:
    return [(person.place, person.user_id) for person in standings]


# ---------------------------------------------------------------------------
# Points
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_leaderboard_uses_the_score_that_earns_the_ranks(db: Database) -> None:
    """It sorted by messages alone, so whoever mostly talks was far too low."""
    await _wrote(db, 10, 30)
    await _wrote(db, 20, 12)
    await db.add_voice_seconds(GUILD, 20, 2 * 3600, day="2026-12-01")
    standings = await load_standings(db, _guild(10, 20))
    assert _places(standings) == [(1, 20), (2, 10)]
    for person in standings:
        assert person.points == await db.get_rank_score(person.user_id, seconds_per_point=VOICE_SECONDS_PER_POINT)
    assert standings[0].points == 62 and standings[0].messages == 12 and standings[0].voice_seconds == 7200


@pytest.mark.asyncio
async def test_voice_from_several_days_is_added_up_before_it_becomes_points(db: Database) -> None:
    """Rounding each day down would cost a member a point a day."""
    for day in range(1, 6):
        await db.add_voice_seconds(GUILD, 10, VOICE_SECONDS_PER_POINT // 2, day=f"2026-12-{day:02d}")
    assert (await load_standings(db, _guild(10)))[0].points == 2


@pytest.mark.asyncio
async def test_messages_that_do_not_count_earn_nothing(db: Database) -> None:
    await _wrote(db, 10, 5, counted=False)
    assert await load_standings(db, _guild(10)) == []


@pytest.mark.asyncio
async def test_people_who_left_and_bots_take_no_place(db: Database) -> None:
    await _wrote(db, 99, 50)  # left
    await _wrote(db, 77, 40)  # a bot
    await _wrote(db, 10, 3)
    assert _places(await load_standings(db, _guild(10, bots=(77,)))) == [(1, 10)]


@pytest.mark.asyncio
async def test_nobody_is_dropped_while_the_member_list_is_incomplete(db: Database) -> None:
    """Without the list the bot cannot know who left, and must not guess that everybody did."""
    await _wrote(db, 10, 3)
    await _wrote(db, 20, 2)
    assert _places(await load_standings(db, _guild(10, missing=30))) == [(1, 10), (2, 20)]


@pytest.mark.asyncio
async def test_equal_scores_share_a_place(db: Database) -> None:
    for user_id, messages in ((10, 9), (20, 7), (30, 7), (40, 7), (50, 2)):
        await _wrote(db, user_id, messages)
    standings = await load_standings(db, _guild(10, 20, 30, 40, 50))
    assert [person.place for person in standings] == [1, 2, 2, 2, 5]
    assert standing_of(standings, 40).place == 2  # type: ignore[union-attr]
    assert standing_of(standings, 999) is None


@pytest.mark.asyncio
async def test_there_is_no_limit_on_how_many_are_ranked(db: Database) -> None:
    """The list ended at a hundred, so number 101 was told nothing at all."""
    people = range(1000, 1150)
    for user_id in people:
        await _wrote(db, user_id, 1)
    assert len(await load_standings(db, _guild(*people))) == 150


# ---------------------------------------------------------------------------
# The other boards
# ---------------------------------------------------------------------------


async def _debate(db: Database, first: int, second: int, winner: str, *, at: float | None = None) -> int:
    made = await db.create_debate(guild_id=GUILD, channel_id=2, topic="A motion", creator_id=first, mode="1v1")
    await db.join_debate(made["id"], first, "for")
    await db.join_debate(made["id"], second, "against")
    await db.start_debate(made["id"])
    await db.finish_debate(made["id"], forced_winner=winner)
    if at is not None:
        await db.conn.execute("UPDATE debates SET created_at = ? WHERE id = ?", (at, made["id"]))
        await db.conn.commit()
    return made["id"]


@pytest.mark.asyncio
async def test_each_board_ranks_by_the_number_it_prints(db: Database) -> None:
    """Wins and debates were sorted by one number and printed next to another."""
    await _wrote(db, 10, 50)
    await db.add_voice_seconds(GUILD, 20, 5400, day="2026-12-01")
    for _ in range(2):
        await _debate(db, 30, 40, "for")
    people = await load_people(db, _guild(10, 20, 30, 40))
    for name, board in BOARDS.items():
        shown = ranked(people, name)
        numbers = [board.score(person)[0] for person in shown]
        assert numbers == sorted(numbers, reverse=True) and all(number > 0 for number in numbers), name
    assert [BOARDS["wins"].value(person) for person in ranked(people, "wins")] == ["2"]
    assert [BOARDS["debates"].value(person) for person in ranked(people, "debates")] == ["2", "2"]
    assert [BOARDS["voice"].value(person) for person in ranked(people, "voice")] == ["1.5 h"]
    assert [BOARDS["messages"].value(person) for person in ranked(people, "messages")] == ["50"]


@pytest.mark.asyncio
async def test_with_equal_wins_the_one_who_lost_fewer_is_ahead(db: Database) -> None:
    """The tie went to whoever had joined more debates, which means more defeats."""
    await _debate(db, 10, 30, "for")
    await _debate(db, 20, 30, "for")
    await _debate(db, 20, 30, "against")
    await _debate(db, 20, 30, "draw")
    standings = await load_standings(db, _guild(10, 20, 30), "wins")
    assert _places(standings) == [(1, 10), (2, 20), (3, 30)]
    assert [(person.wins, person.losses) for person in standings] == [(1, 0), (1, 1), (1, 2)]


@pytest.mark.asyncio
async def test_past_debates_are_told_from_the_members_side(db: Database) -> None:
    now = time.time()
    await _debate(db, 10, 20, "for", at=now - 300)
    await _debate(db, 20, 10, "for", at=now - 200)
    await _debate(db, 10, 20, "draw", at=now - 100)
    open_debate = await db.create_debate(guild_id=GUILD, channel_id=2, topic="Open", creator_id=10, mode="1v1")
    await db.join_debate(open_debate["id"], 10, "for")
    debates = await db.list_member_debates(GUILD, 10)
    assert [(d["result"], d["side"], d["opponents"]) for d in debates] == [
        ("draw", "for", [20]), ("loss", "against", [20]), ("win", "for", [20]),
    ]


# ---------------------------------------------------------------------------
# Seasons
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_season_counts_only_what_was_earned_in_it(db: Database) -> None:
    """The season card showed the all-time list."""
    now = time.time()
    began = now - 10 * 86400
    await _wrote(db, 10, 90, at=began - 86400)
    await _wrote(db, 10, 2, at=now)
    await _wrote(db, 20, 5, at=now)
    await db.add_voice_seconds(GUILD, 10, 7200, day=datetime.fromtimestamp(began - 3 * 86400, timezone.utc).strftime("%Y-%m-%d"))
    await db.add_voice_seconds(GUILD, 20, 7200, day=datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d"))
    season = await load_standings(db, _guild(10, 20), since=began)
    assert [(person.user_id, person.points) for person in season] == [(20, 55), (10, 2)]
    assert (await load_standings(db, _guild(10, 20)))[0].user_id == 10


@pytest.mark.asyncio
async def test_a_season_that_is_over_hands_over_to_the_next(db: Database) -> None:
    first = await db.get_or_create_active_season(GUILD)
    assert first["name"] == "Season 1" and first["ends_at"] - first["started_at"] == SEASON_SECONDS
    assert await db.get_or_create_active_season(GUILD) == first

    ended = time.time() - 5
    await db.conn.execute(
        "UPDATE seasons SET started_at = ?, ends_at = ?", (ended - SEASON_SECONDS, ended)
    )
    second = await db.get_or_create_active_season(GUILD)
    assert (second["name"], second["season_number"]) == ("Season 2", 2)
    assert second["started_at"] == pytest.approx(ended), "no day may belong to neither season"
    assert await db.get_or_create_active_season(GUILD) == second


@pytest.mark.asyncio
async def test_seasons_nobody_asked_about_are_not_skipped(db: Database) -> None:
    await db.get_or_create_active_season(GUILD)
    ended = time.time() - 2.5 * SEASON_SECONDS
    await db.conn.execute("UPDATE seasons SET started_at = ?, ends_at = ?", (ended - SEASON_SECONDS, ended))
    season = await db.get_or_create_active_season(GUILD)
    assert season["season_number"] == 4
    assert season["started_at"] <= time.time() < season["ends_at"]


# ---------------------------------------------------------------------------
# Tournaments
# ---------------------------------------------------------------------------


async def _tournament(db: Database, kind: str, players: int = 4) -> int:
    made = await db.create_tournament(GUILD, "Winter Open", kind, "Oxford")
    for user_id in range(10, 10 + players):
        await db.tournament_signup(made["id"], user_id)
    return made["id"]


async def _beat(db: Database, tournament: int, winner: int, loser: int, round_number: int = 1) -> None:
    match = await db.create_tournament_match(
        tournament_id=tournament, round_number=round_number, match_index=1, player1_id=winner, player2_id=loser,
    )
    await db.record_tournament_match_result(
        match_id=match, tournament_id=tournament, winner_id=winner, loser_id=loser,
    )


async def _still_in(db: Database, tournament: int) -> set[int]:
    return {row["user_id"] for row in await db.list_tournament_participants(tournament, active_only=True)}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,after_one,after_two", [
    ("single_elim", {10, 12, 13}, {10, 12, 13}),
    ("double_elim", {10, 11, 12, 13}, {10, 12, 13}),
    ("round_robin", {10, 11, 12, 13}, {10, 11, 12, 13}),
    ("swiss", {10, 11, 12, 13}, {10, 11, 12, 13}),
])
async def test_who_is_out_follows_from_the_kind_of_tournament(
    db: Database, kind: str, after_one: set[int], after_two: set[int]
) -> None:
    """Nothing ever marked a beaten player, so they were paired again in the next round."""
    tournament = await _tournament(db, kind)
    assert await _still_in(db, tournament) == {10, 11, 12, 13}
    await _beat(db, tournament, 10, 11)
    assert await _still_in(db, tournament) == after_one
    await _beat(db, tournament, 12, 11, 2)
    assert await _still_in(db, tournament) == after_two
    everyone = await db.list_tournament_participants(tournament)
    assert len(everyone) == 4 and {row["user_id"] for row in everyone if row["eliminated"]} == {10, 11, 12, 13} - after_two


@pytest.mark.asyncio
async def test_standings_put_the_better_record_first(db: Database) -> None:
    tournament = await _tournament(db, "swiss")
    await db.set_tournament_seeds(tournament, [13, 12])
    await _beat(db, tournament, 10, 11)
    order = [row["user_id"] for row in await db.list_tournament_participants(tournament)]
    # the winner, then those without a defeat by seed, then the one who lost
    assert order == [10, 13, 12, 11]
    assert [row["round_number"] for row in await db.list_tournament_matches(tournament)] == [1]


# ---------------------------------------------------------------------------
# What reaches the cards
# ---------------------------------------------------------------------------


class _Member(SimpleNamespace):
    """Just enough of a member for the cards."""


def _role(role_id: int, name: str, *, color: int = 0, default: bool = False) -> Any:
    return SimpleNamespace(
        id=role_id, name=name, is_default=lambda: default,
        color=SimpleNamespace(value=color, to_rgb=lambda: ((color >> 16) & 255, (color >> 8) & 255, color & 255)),
    )


def _member(guild: Any, user_id: int, *, roles: tuple[Any, ...] = (), joined: int = 0, name: str = "") -> Any:
    async def read() -> bytes:
        raise ConnectionError

    asset = SimpleNamespace(url=f"avatar-{user_id}", read=read)
    asset.replace = lambda **_: asset
    member = _Member(
        id=user_id, bot=False, guild=guild, name=name or f"user{user_id}", display_name=name or f"User {user_id}",
        roles=[_role(1, "@everyone", default=True), *roles], display_avatar=asset, premium_since=None,
        joined_at=datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(hours=joined),
        created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
    )
    guild.members.append(member)
    guild.member_count = len(guild.members)
    return member


@pytest.fixture
def world(db: Database) -> Any:
    guild = _guild()
    guild.owner_id = 10
    guild.roles = [_role(500 + index, name) for index, (name, _, _) in enumerate(member_cards.PROGRESSION_RANKS)]
    guild.get_role = lambda role_id: next((role for role in guild.roles if role.id == role_id), None)
    guild.get_member = lambda user_id: next((m for m in guild.members if m.id == user_id), None)
    return SimpleNamespace(guild=guild, bot=SimpleNamespace(db=db, config=SimpleNamespace()))


@pytest.mark.asyncio
async def test_profile_rank_and_leaderboard_agree(db: Database, world: Any) -> None:
    asha, omar = _member(world.guild, 10), _member(world.guild, 20)
    await _wrote(db, 10, 40)
    await _wrote(db, 20, 10)
    await db.add_voice_seconds(GUILD, 20, 7200, day="2026-12-01")
    first = (await load_standings(db, world.guild))[0]
    profile, rank = await member_cards.profile_card(world.bot, omar), await member_cards.rank_card(world.bot, omar)
    assert first.user_id == 20
    assert rank.facts["points"] == first.points == 60
    assert profile.facts["place"] == rank.facts["place"] == 1 and profile.facts["members"] == 2
    assert (await member_cards.rank_card(world.bot, asha)).facts["place"] == 2
    assert profile.render is not rank.render


@pytest.mark.asyncio
async def test_a_member_without_points_has_no_place(db: Database, world: Any) -> None:
    newbie = _member(world.guild, 10)
    for build in (member_cards.profile_card, member_cards.rank_card):
        card = await build(world.bot, newbie)
        assert card.facts["place"] is None
        assert "file" in await card.payload()


@pytest.mark.asyncio
async def test_a_rank_that_was_given_by_hand_is_shown(db: Database, world: Any) -> None:
    member = _member(world.guild, 10, roles=(world.guild.roles[3],))
    await _wrote(db, 10, 4)
    assert (await member_cards.rank_card(world.bot, member)).facts["rank_index"] == 3


@pytest.mark.asyncio
async def test_stats_have_a_day_for_every_day(db: Database, world: Any) -> None:
    member = _member(world.guild, 10)
    await _wrote(db, 10, 3)
    await _wrote(db, 10, 2, at=time.time() - 3 * 86400)
    await _wrote(db, 10, 9, at=time.time() - 45 * 86400)
    await db.add_voice_seconds(GUILD, 10, 7200, day=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    await _debate(db, 10, 20, "for")
    await _debate(db, 20, 10, "for")
    facts = (await member_cards.stats_card(world.bot, member)).facts
    days = facts["days"]
    assert len(days) == 30 and all(later[0] - earlier[0] == timedelta(days=1) for earlier, later in zip(days, days[1:]))
    assert days[-1][0] == datetime.now(timezone.utc).date()
    assert [points for _, points in days if points] == [2, 53]
    assert (facts["wins"], facts["losses"], facts["argued_for"], facts["argued_against"]) == (1, 1, 1, 1)


@pytest.mark.asyncio
async def test_user_info_tells_the_order_of_arrival_and_skips_divider_roles(world: Any) -> None:
    guild = world.guild
    _member(guild, 10, joined=5)
    roles = (_role(2, "Judge", color=0x9B59B6), _role(3, "Ranks  ========================"), _role(4, "🜲"))
    early = _member(guild, 20, joined=1, roles=roles)
    card = await member_cards.user_info_card(early)
    assert card.facts["join_place"] == 1 and card.facts["members"] == 2
    assert card.facts["roles"] == [("🜲", None), ("Judge", (0x9B, 0x59, 0xB6))]
    assert (await member_cards.user_info_card(guild.members[0])).facts["notes"] == ["Server owner"]
    assert "file" in await card.payload()


@pytest.mark.asyncio
async def test_achievements_show_what_is_still_open(db: Database, world: Any) -> None:
    member = _member(world.guild, 10)
    await _debate(db, 10, 20, "for")
    await db.award_achievement(GUILD, 10, "founder", "Founder", "Was here first.")
    badges = (await member_cards.achievements_card(world.bot, member)).facts["badges"]
    assert [(badge.title, badge.earned_at is not None) for badge in badges] == [
        ("First Victory", True), ("On Fire", False), ("Regular Debater", False), ("Mind Changer", False),
        ("Champion", False), ("Founder", True),
    ]
    assert {badge.emblem for badge in badges[:5]} == {"gavels", "scales", "book", "globe", "crest"}


@pytest.mark.asyncio
async def test_history_is_divided_into_pages(db: Database, world: Any) -> None:
    member = _member(world.guild, 10)
    _member(world.guild, 20, name="Omar")
    now = time.time()
    for index in range(12):
        await _debate(db, 10, 20 if index % 2 else 99, "for", at=now - index * 86400)
    card, pages = await member_cards.history_card(world.bot, member, 2)
    assert pages == 3 and len(card.facts["debates"]) == 2
    beyond, _ = await member_cards.history_card(world.bot, member, 50)
    assert beyond.facts["page"] == 2
    first, _ = await member_cards.history_card(world.bot, member)
    assert [debate.opponents for debate in first.facts["debates"][:2]] == [["a former member"], ["Omar"]]


@pytest.mark.asyncio
async def test_head_to_head_compares_scores_not_messages(db: Database, world: Any) -> None:
    left, right = _member(world.guild, 10), _member(world.guild, 20)
    await _debate(db, 10, 20, "for")
    await _wrote(db, 10, 5)
    await db.add_voice_seconds(GUILD, 20, 7200, day="2026-12-01")
    facts = (await member_cards.head_to_head_card(world.bot, left, right)).facts
    assert (facts["left"].points, facts["right"].points) == (5, 50)
    assert (facts["left_wins"], facts["right_wins"], facts["drawn"]) == (1, 0, 0)


@pytest.mark.asyncio
async def test_the_season_card_lists_the_season(db: Database, world: Any) -> None:
    _member(world.guild, 10, name="Asha")
    season = await db.get_or_create_active_season(GUILD)
    await _wrote(db, 10, 40, at=season["started_at"] - 86400)
    await _wrote(db, 10, 4, at=season["started_at"] + 1)
    card = await member_cards.season_card(world.bot, world.guild)
    assert [(entry.name, entry.value) for entry in card.facts["leaders"]] == [("Asha", "4")]
