"""Tests for Room Host applications and for mutes that belong to one room."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio

from cogs.home_turf import MAX_OPEN, WAIT_AFTER_NO_SECONDS, HomeTurfCog, Room, is_reviewer, split_name
from database import Database

GUILD, USER = 1, 7
ROOMS = {601: 501, 602: 502, 603: 503}
ROLE_IDS = {"community-manager": 21, "head-moderator": 22, "muted": 23, "restricted-access": 24}


@pytest_asyncio.fixture
async def cog(tmp_path):
    db = Database(tmp_path / "t.db")
    await db.connect()
    config = SimpleNamespace(home_turf_rooms=ROOMS, role_ids=ROLE_IDS, guild_id=GUILD)
    yield HomeTurfCog(SimpleNamespace(db=db, config=config))  # type: ignore[arg-type]
    await db.close()


def _member(*roles: int, admin: bool = False, mute_everywhere: bool = False, user_id: int = USER) -> Any:
    member = MagicMock(spec=discord.Member)
    member.id, member.guild = user_id, SimpleNamespace(id=GUILD)
    member.roles = [SimpleNamespace(id=role) for role in roles]
    member.get_role = lambda role_id: role_id if role_id in roles else None
    member.guild_permissions = discord.Permissions(administrator=admin, mute_members=mute_everywhere)
    member.is_timed_out.return_value = False
    member.edit = AsyncMock()
    return member


def _room(number: int) -> Room:
    return Room(number, ROOMS[number], f"🌊┊Room {number}")


async def _apply(cog: HomeTurfCog, number: int) -> int:
    application = await cog.bot.db.create_host_application(
        guild_id=GUILD, user_id=USER, room_id=number, role_id=ROOMS[number], answers=["a"] * 5
    )
    assert application is not None
    return application


@pytest.mark.asyncio
async def test_who_can_apply(cog) -> None:
    assert await cog.why_not(_member(), _room(601)) is None
    assert "already host" in await cog.why_not(_member(501), _room(601))
    assert "muted or restricted" in await cog.why_not(_member(23), _room(601))
    assert "muted or restricted" in await cog.why_not(_member(24), _room(601))
    assert "not open" in await cog.why_not(_member(), None)


@pytest.mark.asyncio
async def test_one_application_per_room_and_two_at_a_time(cog) -> None:
    await _apply(cog, 601)
    assert "already applied" in await cog.why_not(_member(), _room(601))
    assert await cog.why_not(_member(), _room(602)) is None
    await _apply(cog, 602)
    assert MAX_OPEN == 2 and "two applications open" in await cog.why_not(_member(), _room(603))


@pytest.mark.asyncio
async def test_a_no_closes_that_room_for_a_week_and_no_other(cog) -> None:
    application = await _apply(cog, 601)
    assert await cog.bot.db.decide_host_application(application, "rejected", 1)
    assert "again <t:" in await cog.why_not(_member(), _room(601))
    assert await cog.why_not(_member(), _room(602)) is None
    await cog.bot.db.conn.execute(
        "UPDATE host_applications SET decided_at = ?", (time.time() - WAIT_AFTER_NO_SECONDS - 1,)
    )
    assert await cog.why_not(_member(), _room(601)) is None


@pytest.mark.asyncio
async def test_an_application_can_be_decided_only_once(cog) -> None:
    application = await _apply(cog, 601)
    assert await cog.bot.db.decide_host_application(application, "accepted", 1)
    assert not await cog.bot.db.decide_host_application(application, "rejected", 2)
    assert (await cog.bot.db.get_host_application(application))["status"] == "accepted"


def test_reviewers_are_admins_community_manager_and_head_moderator() -> None:
    bot = SimpleNamespace(config=SimpleNamespace(role_ids=ROLE_IDS))
    assert is_reviewer(_member(admin=True), bot) and is_reviewer(_member(21), bot) and is_reviewer(_member(22), bot)
    assert not is_reviewer(_member(23), bot) and not is_reviewer(_member(), bot)
    # A role missing from the settings must not match members who have no such role.
    assert not is_reviewer(_member(5), SimpleNamespace(config=SimpleNamespace(role_ids={})))


def test_room_names_split_into_emoji_and_label() -> None:
    assert split_name("🧑‍⚖️┊Objection!") == ("🧑‍⚖️", "Objection!")
    assert split_name("No emoji here") == (None, "No emoji here")


def _mute(host: Any, target: Any, muted: bool = True) -> Any:
    return SimpleNamespace(
        action=discord.AuditLogAction.member_update, after=SimpleNamespace(mute=muted), target=target, user=host,
        guild=SimpleNamespace(id=GUILD),
    )


def _state(channel: int | None) -> Any:
    return SimpleNamespace(channel=SimpleNamespace(id=channel) if channel else None)


@pytest.mark.asyncio
async def test_a_hosts_mute_ends_when_the_member_moves_on(cog) -> None:
    target = _member(user_id=8)
    target.voice = _state(601)
    await cog.on_audit_log_entry_create(_mute(_member(501), target))
    await cog.on_voice_state_update(target, _state(601), _state(601))  # muted, still in the room
    await cog.on_voice_state_update(target, _state(601), _state(None))  # hung up: Discord allows no change now
    target.edit.assert_not_awaited()
    await cog.on_voice_state_update(target, _state(None), _state(999))
    target.edit.assert_awaited_once()
    assert target.edit.await_args.kwargs["mute"] is False
    await cog.on_voice_state_update(target, _state(999), _state(998))
    assert target.edit.await_count == 1 and await cog.bot.db.get_host_mute(GUILD, 8) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("host", "where"),
    [
        (_member(501, mute_everywhere=True), 601),  # a moderator who also hosts
        (_member(), 601),                           # no host role
        (_member(501), 999),                        # muted in some other kind of room
        (_member(501), 602),                        # another host's room
    ],
)
async def test_any_other_mute_is_left_alone(cog, host, where) -> None:
    target = _member(user_id=8)
    target.voice = _state(where)
    await cog.on_audit_log_entry_create(_mute(host, target))
    await cog.on_voice_state_update(target, _state(where), _state(998))
    target.edit.assert_not_awaited()


@pytest.mark.asyncio
async def test_unmuting_by_hand_is_remembered(cog) -> None:
    target = _member(user_id=8)
    target.voice = _state(601)
    await cog.on_audit_log_entry_create(_mute(_member(501), target))
    await cog.on_audit_log_entry_create(_mute(_member(501), target, muted=False))
    await cog.on_voice_state_update(target, _state(601), _state(998))
    target.edit.assert_not_awaited()
