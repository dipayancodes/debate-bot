"""Who stands where. Every card, list and command takes its places from here.

There used to be several answers to this. The leaderboard sorted by messages
and left voice time out, a rank was given for messages and voice together, the
list of wins showed messages next to each name, and people who had left the
server kept their places. Now the score that earns a rank is the score that is
ranked, only people who are here take a place, and equal scores share one.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Callable, NamedTuple

import discord

from utils.cards.wording import count, hours
from utils.progression import VOICE_SECONDS_PER_POINT

if TYPE_CHECKING:
    from database import Database

log = logging.getLogger("debate_bot.standings")

MEMBER_LIST_TIMEOUT = 10.0


@dataclass(frozen=True, slots=True)
class Standing:
    """One member's numbers, and their place on the board that was asked for."""

    user_id: int
    place: int = 0
    messages: int = 0
    voice_seconds: int = 0
    wins: int = 0
    losses: int = 0
    draws: int = 0
    debates: int = 0

    @property
    def points(self) -> int:
        """The same sum as Database.get_rank_score, which decides the ranks."""
        return self.messages + self.voice_seconds // VOICE_SECONDS_PER_POINT


def _plural(number: int, word: str) -> str:
    return word if number == 1 else f"{word}s"


class Board(NamedTuple):
    """One way to rank the members."""

    label: str                                   # on its button
    title: str                                   # on the card
    score: Callable[[Standing], tuple[int, ...]]  # best first; equal scores share a place
    value: Callable[[Standing], str]             # what the card prints
    unit: Callable[[Standing], str]
    empty: str                                   # shown while nobody is on it


BOARDS: dict[str, Board] = {
    "points": Board(
        "Points", "Points, all time",
        lambda s: (s.points,), lambda s: count(s.points), lambda s: _plural(s.points, "point"),
        "Nobody has a point yet. Every real message earns one.",
    ),
    "messages": Board(
        "Messages", "Counted messages, all time",
        lambda s: (s.messages,), lambda s: count(s.messages), lambda s: _plural(s.messages, "message"),
        "Nobody has written a message that counts yet.",
    ),
    "voice": Board(
        "Voice", "Counted voice time, all time",
        lambda s: (s.voice_seconds // 60,), lambda s: hours(s.voice_seconds), lambda s: "in voice",
        "Nobody has spent time in voice yet.",
    ),
    "wins": Board(
        # Between equal wins, the one who lost fewer debates is ahead.
        "Wins", "Debates won",
        lambda s: (s.wins, -s.losses) if s.wins else (0,), lambda s: count(s.wins), lambda s: _plural(s.wins, "win"),
        "Nobody has won a debate yet.",
    ),
    "debates": Board(
        "Debates", "Debates taken part in",
        lambda s: (s.debates,), lambda s: count(s.debates), lambda s: _plural(s.debates, "debate"),
        "Nobody has taken part in a debate yet.",
    ),
}


async def present_members(guild: discord.Guild) -> set[int] | None:
    """Everybody who is in the server now, bots left out.

    None when Discord has not handed over the member list: it is better to
    list somebody who has left than to lose everybody who is here.
    """
    if not guild.chunked:
        try:
            await asyncio.wait_for(guild.chunk(cache=True), timeout=MEMBER_LIST_TIMEOUT)
        except (asyncio.TimeoutError, discord.HTTPException, discord.ClientException) as exc:
            log.warning("The member list of %s is not complete: %s", guild.id, exc or type(exc).__name__)
    expected = guild.member_count or 0
    if len(guild.members) < expected * 0.9:
        return None
    return {member.id for member in guild.members if not member.bot}


async def load_people(
    db: Database, guild: discord.Guild, *, since: float | None = None, until: float | None = None
) -> dict[int, Standing]:
    """The numbers of everyone who is here and has any, without places.

    ``since`` counts only what was earned from that moment on, ``until`` only
    what was earned before it. The debate record has no dates to go by, so it
    is always the whole record.
    """
    people: dict[int, Standing] = {}
    for row in await db.list_rank_activity(since=since, until=until):
        uid = int(row["user_id"])
        people[uid] = Standing(uid, messages=int(row["messages"]), voice_seconds=int(row["voice_seconds"]))
    for row in await db.list_debate_records(guild.id):
        uid = int(row["user_id"])
        people[uid] = replace(
            people.get(uid, Standing(uid)), wins=int(row["wins"]), losses=int(row["losses"]),
            draws=int(row["draws"]), debates=int(row["debates_joined"]),
        )
    here = await present_members(guild)
    return people if here is None else {uid: person for uid, person in people.items() if uid in here}


def ranked(people: dict[int, Standing], board: str = "points") -> list[Standing]:
    """Everyone who is on this board, best first, with their places."""
    score = BOARDS[board].score
    in_order = sorted(
        (person for person in people.values() if score(person)[0] > 0),
        key=lambda person: (score(person), person.points, -person.user_id), reverse=True,
    )
    placed: list[Standing] = []
    for index, person in enumerate(in_order):
        level = placed and score(placed[-1]) == score(person)
        placed.append(replace(person, place=placed[-1].place if level else index + 1))
    return placed


async def load_standings(
    db: Database, guild: discord.Guild, board: str = "points", *, since: float | None = None,
    until: float | None = None,
) -> list[Standing]:
    return ranked(await load_people(db, guild, since=since, until=until), board)


def standing_of(standings: list[Standing], user_id: int) -> Standing | None:
    return next((person for person in standings if person.user_id == user_id), None)
