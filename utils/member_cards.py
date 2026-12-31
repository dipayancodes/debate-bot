"""Collects what the cards about members show. How they look is decided in utils/cards."""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import discord

from utils import cards
from utils.cards.history import PER_PAGE as DEBATES_PER_PAGE
from utils.cards.wording import ago, count, date, hours, ordinal
from utils.progression import (
    PROGRESSION_RANKS, VOICE_SECONDS_PER_POINT, progression_role, rank_index_for_count,
)
from utils.standings import Standing, load_people, present_members, ranked, standing_of

if TYPE_CHECKING:
    from bot import DebateBot

STATS_DAYS = 30
MONTH_PLACES = 10

# code, title on the card, what it takes, and which emblem of the crest it wears
ACHIEVEMENTS: tuple[tuple[str, str, str, str], ...] = (
    ("first_win", "First Victory", "Win your first debate", "gavels"),
    ("streak_3", "On Fire", "Win three debates in a row", "scales"),
    ("veteran_5", "Regular Debater", "Take part in five debates", "book"),
    ("mind_changer", "Mind Changer", "Change another person's mind", "globe"),
    ("tournament_champion", "Champion", "Win a server tournament", "crest"),
)

# "Ranks ==========": a role that only separates the others in the member list
_DIVIDER = re.compile(r"([^\w\s])\1{3,}")


async def rank_index_of(bot: DebateBot, member: discord.Member, points: int) -> int:
    """The rank a member holds: earned by points, or by role if that is higher.

    Ranks never go down, so somebody can hold more than their points say. A
    muted member's roles are put away for the time being and count as held.
    """
    stored = await bot.db.get_muted_member_roles(member.guild.id, member.id)
    held = set(stored) if stored is not None else {role.id for role in member.roles}
    best = rank_index_for_count(points)
    for index in range(best + 1, len(PROGRESSION_RANKS)):
        role = progression_role(member.guild, bot.config, index)
        if role is not None and role.id in held:
            best = index
    return best


async def _standing(bot: DebateBot, member: discord.Member) -> tuple[Standing, int]:
    """A member's numbers with their place by points, and how many have a place."""
    people = await load_people(bot.db, member.guild)
    placed = ranked(people)
    return standing_of(placed, member.id) or people.get(member.id, Standing(member.id)), len(placed)


def _names(member: discord.Member) -> dict[str, str]:
    return {"name": member.display_name, "username": member.name}


async def profile_card(bot: DebateBot, member: discord.Member) -> cards.Card:
    person, placed = await _standing(bot, member)
    rank_name = PROGRESSION_RANKS[await rank_index_of(bot, member, person.points)][0]
    return cards.Card(
        cards.render_profile_card,
        dict(
            **_names(member), avatar=await cards.avatar_of(member), rank_name=rank_name,
            place=person.place or None, members=placed, messages=person.messages,
            voice_seconds=person.voice_seconds, wins=person.wins, losses=person.losses, draws=person.draws,
            debates=person.debates,
        ),
        "profile.png", f"{member.display_name}, {rank_name}",
        [
            f"{ordinal(person.place)} of {placed:,}" if person.place else "No points yet",
            f"{count(person.messages)} counted messages, {hours(person.voice_seconds)} counted in voice",
            f"{person.wins} won, {person.losses} lost, {person.draws} drawn, {person.debates} debates joined",
        ],
    )


async def rank_card(bot: DebateBot, member: discord.Member) -> cards.Card:
    person, placed = await _standing(bot, member)
    index = await rank_index_of(bot, member, person.points)
    ladder = [(name, needed) for name, needed, _ in PROGRESSION_RANKS]
    lines = [f"{count(person.points)} points" + (f", {ordinal(person.place)} of {placed:,}" if person.place else "")]
    if index + 1 < len(ladder):
        name, needed = ladder[index + 1]
        lines.append(f"{count(max(0, needed - person.points))} more for {name}")
    else:
        lines.append("The highest rank there is")
    return cards.Card(
        cards.render_rank_card,
        dict(
            **_names(member), avatar=await cards.avatar_of(member, 128), points=person.points,
            place=person.place or None, members=placed, rank_index=index, ladder=ladder,
        ),
        "rank.png", f"{member.display_name}, {ladder[index][0]}", lines,
    )


async def stats_card(bot: DebateBot, member: discord.Member) -> cards.Card:
    record = await bot.db.get_user_stats(member.guild.id, member.id)
    argued = [debate["side"] for debate in await bot.db.list_member_debates(member.guild.id, member.id)]
    today = datetime.now(timezone.utc).date()
    first = today - timedelta(days=STATS_DAYS - 1)
    active = await bot.db.get_daily_activity(
        member.id, since=datetime(first.year, first.month, first.day, tzinfo=timezone.utc).timestamp()
    )
    days = []
    for offset in range(STATS_DAYS):
        day = first + timedelta(days=offset)
        found = active.get(day.isoformat(), {"messages": 0, "voice_seconds": 0})
        days.append((day, found["messages"] + found["voice_seconds"] // VOICE_SECONDS_PER_POINT))
    return cards.Card(
        cards.render_stats_card,
        dict(
            **_names(member), avatar=await cards.avatar_of(member, 256),
            wins=record["wins"], losses=record["losses"], draws=record["draws"],
            streak=record["current_streak"], best_streak=record["best_streak"],
            argued_for=argued.count("for"), argued_against=argued.count("against"), days=days,
        ),
        "stats.png", f"Statistics of {member.display_name}",
        [
            f"{record['wins']} won, {record['losses']} lost, {record['draws']} drawn",
            f"{record['current_streak']} wins in a row, best {record['best_streak']}",
            f"Argued for {argued.count('for')} times, against {argued.count('against')} times",
            f"{count(sum(points for _, points in days))} points in the last {STATS_DAYS} days",
        ],
    )


async def history_card(bot: DebateBot, member: discord.Member, page: int = 0) -> tuple[cards.Card, int]:
    """One page of a member's debates, and how many pages there are."""
    record = await bot.db.get_user_stats(member.guild.id, member.id)
    debates = await bot.db.list_member_debates(member.guild.id, member.id)
    pages = max(1, -(-len(debates) // DEBATES_PER_PAGE))
    page = max(0, min(page, pages - 1))

    def name_of(user_id: int) -> str:
        other = member.guild.get_member(user_id)
        return other.display_name if other else "a former member"

    shown = [
        cards.PastDebate(
            debate["topic"], debate["result"], debate["side"],
            [name_of(uid) for uid in debate["opponents"]], debate["created_at"],
        )
        for debate in debates[page * DEBATES_PER_PAGE:(page + 1) * DEBATES_PER_PAGE]
    ]
    card = cards.Card(
        cards.render_history_card,
        dict(
            **_names(member), avatar=await cards.avatar_of(member, 256), wins=record["wins"],
            losses=record["losses"], draws=record["draws"], debates=shown, page=page, pages=pages,
        ),
        "history.png", f"Debates of {member.display_name}",
        [f"{date(debate.started_at)}: {debate.topic} ({debate.result}, {debate.side})" for debate in shown]
        or ["No finished debates yet"],
    )
    return card, pages


async def achievements_card(bot: DebateBot, member: discord.Member) -> cards.Card:
    earned = {row["code"]: row for row in await bot.db.get_user_achievements(member.guild.id, member.id)}
    badges = [
        cards.Badge(title, how, emblem, earned.pop(code)["unlocked_at"] if code in earned else None)
        for code, title, how, emblem in ACHIEVEMENTS
    ]
    # Anything given out under another name still belongs on the wall
    badges += [cards.Badge(row["title"], row["description"], "scales", row["unlocked_at"]) for row in earned.values()]
    return cards.Card(
        cards.render_achievements_card,
        dict(**_names(member), avatar=await cards.avatar_of(member, 256), badges=badges),
        "achievements.png", f"Achievements of {member.display_name}",
        [f"{badge.title}: " + (f"earned on {date(badge.earned_at)}" if badge.earned_at else f"{badge.how} (not yet)")
         for badge in badges],
    )


async def rank_up_card(bot: DebateBot, member: discord.Member, index: int) -> cards.Card:
    """The rank a member has just reached."""
    person, _ = await _standing(bot, member)
    rank_name = PROGRESSION_RANKS[index][0]
    following = PROGRESSION_RANKS[index + 1][:2] if index + 1 < len(PROGRESSION_RANKS) else None
    lines = [f"{count(person.points)} points"]
    if following is not None:
        lines.append(f"{following[0]} starts at {count(following[1])} points")
    return cards.Card(
        cards.render_rank_up_card,
        dict(
            **_names(member), avatar=await cards.avatar_of(member), rank_name=rank_name, rank_index=index,
            ranks=len(PROGRESSION_RANKS), points=person.points, following=following,
        ),
        "rank_up.png", f"{member.display_name} is now {rank_name}", lines,
    )


async def unlocked_card(member: discord.Member, title: str, how: str, emblem: str) -> cards.Card:
    """An achievement a member has just received."""
    now = time.time()
    return cards.Card(
        cards.render_unlocked_card,
        dict(
            **_names(member), avatar=await cards.avatar_of(member, 128), title=title, how=how.rstrip("."),
            emblem=emblem, earned_at=now,
        ),
        "achievement.png", f"{title}: {member.display_name}", [how, date(now)],
    )


async def head_to_head_card(bot: DebateBot, left: discord.Member, right: discord.Member) -> cards.Card:
    people = await load_people(bot.db, left.guild)
    met = await bot.db.get_head_to_head(left.guild.id, left.id, right.id)
    pictures = await cards.avatars_of((left, right), 512)
    sides = []
    for member, picture in zip((left, right), pictures):
        person = people.get(member.id, Standing(member.id))
        sides.append(cards.Side(
            **_names(member), avatar=picture,
            rank_name=PROGRESSION_RANKS[await rank_index_of(bot, member, person.points)][0],
            points=person.points, messages=person.messages, voice_seconds=person.voice_seconds,
            wins=person.wins, losses=person.losses, draws=person.draws,
        ))
    return cards.Card(
        cards.render_head_to_head_card,
        dict(left=sides[0], right=sides[1], left_wins=met["a_wins"], right_wins=met["b_wins"], drawn=met["draws"]),
        "head_to_head.png", f"{left.display_name} against {right.display_name}",
        [f"{met['a_wins']} to {met['b_wins']}, {met['draws']} drawn, {met['total']} debates in all"]
        + [f"{side.name}: {side.rank_name}, {count(side.points)} points, {side.wins} won, {side.losses} lost" for side in sides],
    )


async def user_info_card(member: discord.Member) -> cards.Card:
    guild = member.guild
    here = await present_members(guild)
    join_place, members = None, 0
    if here is not None and member.id in here:
        members = len(here)
        arrivals = sorted(
            (other for other in guild.members if other.id in here),
            key=lambda other: (other.joined_at or discord.utils.utcnow(), other.id),
        )
        join_place = 1 + next(index for index, other in enumerate(arrivals) if other.id == member.id)
    notes = [note for note, applies in (("Server owner", member.id == guild.owner_id), ("Bot", member.bot)) if applies]
    roles = [
        (role.name, role.color.to_rgb() if role.color.value else None)
        for role in reversed(member.roles) if not role.is_default() and not _DIVIDER.search(role.name)
    ]
    lines = [f"@{member.name}, user ID {member.id}"]
    if member.joined_at:
        lines.append(f"Joined the server {date(member.joined_at)}, {ago(member.joined_at)}")
    lines.append(f"Joined Discord {date(member.created_at)}, {ago(member.created_at)}")
    lines.append("Roles: " + (", ".join(name for name, _ in roles) or "none"))
    return cards.Card(
        cards.render_user_info_card,
        dict(
            **_names(member), user_id=member.id, avatar=await cards.avatar_of(member), joined_at=member.joined_at,
            created_at=member.created_at, join_place=join_place, members=members,
            boosting_since=member.premium_since, notes=notes, roles=roles,
        ),
        "user_info.png", member.display_name, lines,
    )


async def server_info_card(guild: discord.Guild) -> cards.Card:
    owner = guild.owner
    if owner is None and guild.owner_id:
        try:
            owner = await guild.fetch_member(guild.owner_id)
        except discord.HTTPException:
            pass
    owner_name = owner.display_name if owner else "its owner"
    voice = len(guild.voice_channels) + len(guild.stage_channels)
    facts = dict(
        name=guild.name, owner=owner_name, created_at=guild.created_at, members=guild.member_count or 0,
        text_channels=len(guild.text_channels) + len(guild.forums), voice_channels=voice,
        roles=len(guild.roles) - 1, boosts=guild.premium_subscription_count or 0, boost_level=guild.premium_tier,
    )
    return cards.Card(
        cards.render_server_info_card, facts, "server_info.png", guild.name,
        [
            f"Founded {date(guild.created_at)} by {owner_name}",
            f"{facts['members']:,} members, {facts['roles']} roles",
            f"{facts['text_channels']} text channels, {voice} voice channels",
            f"{facts['boosts']} boosts, level {guild.premium_tier}",
        ],
    )


async def month_card(bot: DebateBot, guild: discord.Guild, start: datetime, end: datetime) -> cards.Card | None:
    """The leaderboard of one month: points earned in it. None if nobody earned any."""
    standings = ranked(await load_people(bot.db, guild, since=start.timestamp(), until=end.timestamp()))
    if not standings:
        return None
    first = standings[:MONTH_PLACES]
    people = [guild.get_member(person.user_id) for person in first]
    # The first three are shown large
    pictures = [*await cards.avatars_of(people[:3], 512), *await cards.avatars_of(people[3:])]
    entries = [
        cards.Entry(
            person.place, member.display_name if member else "Former member", member.name if member else "",
            picture, count(person.points), "point" if person.points == 1 else "points",
        )
        for person, member, picture in zip(first, people, pictures)
    ]
    return cards.Card(
        cards.render_leaderboard_card,
        dict(
            heading=f"{start:%B %Y}", title="Points of the month", entries=entries, you=None, page=0, pages=1,
            total=len(standings), empty="",
        ),
        "leaderboard.png", f"Leaderboard for {start:%B %Y}",
        [f"{ordinal(entry.place)}: {entry.name}, {entry.value} {entry.unit}" for entry in entries],
    )


async def season_card(bot: DebateBot, guild: discord.Guild) -> cards.Card:
    season = await bot.db.get_or_create_active_season(guild.id)
    # Counted from the day the season began. It used to show the all-time list.
    leaders = ranked(await load_people(bot.db, guild, since=season["started_at"]))[:5]
    people = [guild.get_member(person.user_id) for person in leaders]
    pictures = await cards.avatars_of(people)
    entries = [
        cards.Entry(
            person.place, member.display_name if member else "Former member", member.name if member else "",
            picture, count(person.points), "points",
        )
        for person, member, picture in zip(leaders, people, pictures)
    ]
    ends_at = season["ends_at"] or time.time()
    return cards.Card(
        cards.render_season_card,
        dict(name=season["name"], started_at=season["started_at"], ends_at=ends_at, leaders=entries),
        "season.png", season["name"],
        [f"{date(season['started_at'])} to {date(ends_at)}"]
        + [f"{ordinal(entry.place)}: {entry.name}, {entry.value} points" for entry in entries],
    )
