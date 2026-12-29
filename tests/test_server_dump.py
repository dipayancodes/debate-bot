"""Tests for /fetch, the administrator-only export of the whole server.

The promise is that nothing is missed. Two things could break it quietly: a
permission bit nobody has a name for, and a channel Discord leaves out of its
list because the bot cannot view it.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec

import discord
import pytest
from discord import app_commands
from discord.http import HTTPClient

from cogs.utility import UtilityCog
from utils.server_dump import (
    PERMISSION_NAMES,
    build_server_dump,
    collect_server_dump,
    dump_filename,
    permission_names,
    render_json,
)

GUILD_ID = "100000000000000001"
MOD, NEWCOMER = "100000000000000002", "100000000000000003"
CATEGORY = "100000000000000010"
MEMBER = "100000000000000099"
VIEW, SEND, CONNECT, SPEAK = 1 << 10, 1 << 11, 1 << 20, 1 << 21


def _role(role_id: str, name: str, position: int, permissions: int = 0, **extra: Any) -> dict[str, Any]:
    return {
        "id": role_id, "name": name, "position": position, "permissions": str(permissions),
        "color": 0, "colors": {"primary_color": 0, "secondary_color": None, "tertiary_color": None},
        "hoist": False, "mentionable": False, "managed": False, "flags": 0, **extra,
    }


def _overwrite(target: str, allow: int = 0, deny: int = 0, *, member: bool = False) -> dict[str, Any]:
    return {"id": target, "type": int(member), "allow": str(allow), "deny": str(deny)}


def _channel(number: int, name: str, kind: int, **extra: Any) -> dict[str, Any]:
    return {
        "id": str(100000000000000100 + number), "name": name, "type": kind, "position": number,
        "parent_id": CATEGORY, "guild_id": GUILD_ID, "flags": 0, "permission_overwrites": [], **extra,
    }


def _guild(**extra: Any) -> dict[str, Any]:
    return {
        "id": GUILD_ID, "name": "Test Server", "owner_id": MEMBER, "features": [],
        "roles": [
            _role(GUILD_ID, "@everyone", 0, VIEW | SEND),
            _role(NEWCOMER, "🌱┊Newcomer", 1),
            _role(MOD, "Moderator", 2, 1 << 3),
        ],
        **extra,
    }


CATEGORY_PAYLOAD = {
    "id": CATEGORY, "name": "🎙️ Voice", "type": 4, "position": 0, "parent_id": None,
    "permission_overwrites": [_overwrite(GUILD_ID, deny=VIEW)],
}


def _dump(*channels: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return build_server_dump(
        guild=extra.pop("guild", _guild()), channels=[CATEGORY_PAYLOAD, *channels], **extra
    )


# --- Permissions ------------------------------------------------------------

def test_every_permission_discord_documents_has_a_usable_name() -> None:
    # Bits 0-52 as of December 2026. 47 is unused.
    assert set(range(53)) - {47} <= set(PERMISSION_NAMES)
    for bit, name in PERMISSION_NAMES.items():
        assert discord.Permissions(**{name: True}).value == 1 << bit


def test_a_permission_newer_than_the_library_is_listed_not_dropped() -> None:
    assert permission_names(VIEW | 1 << 61) == ["view_channel", "unknown_permission_bit_61"]


def test_roles_run_from_the_top_with_their_permissions() -> None:
    roles = _dump(role_member_counts={MOD: 4}, member_count=32)["roles"]
    assert [r["name"] for r in roles] == ["Moderator", "🌱┊Newcomer", "@everyone"]
    assert [r["administrator"] for r in roles] == [True, False, False]
    assert roles[2]["permissions"] == ["view_channel", "send_messages"]
    assert [r["member_count"] for r in roles] == [4, 0, 32]


def test_a_channel_lists_what_each_role_and_member_is_allowed_and_denied() -> None:
    voice = _channel(1, "Debate Room 1", 2, permission_overwrites=[
        _overwrite(MEMBER, allow=SPEAK, member=True),
        _overwrite(GUILD_ID, deny=CONNECT),
        _overwrite(MOD, allow=CONNECT | SPEAK),
    ])
    rows = _dump(voice, member_name={MEMBER: "sam"}.get)["channels"][0]["permission_overwrites"]
    assert [(r["type"], r["name"], r["allow"], r["deny"]) for r in rows] == [
        ("role", "Moderator", ["connect", "speak"], []),
        ("role", "@everyone", [], ["connect"]),
        ("member", "sam", ["speak"], []),
    ]


def test_synced_means_the_same_permissions_as_the_category() -> None:
    synced = _channel(1, "a", 0, permission_overwrites=[_overwrite(GUILD_ID, deny=VIEW)])
    changed = _channel(2, "b", 0, permission_overwrites=[_overwrite(GUILD_ID, deny=VIEW | SEND)])
    outside = _channel(3, "c", 0, parent_id=None)
    flags = {c["name"]: c.get("permissions_synced_with_category") for c in _dump(synced, changed, outside)["channels"]}
    assert flags == {"a": True, "b": False, "c": None}


# --- Channels ---------------------------------------------------------------

def test_every_kind_of_channel_is_listed_with_its_own_settings() -> None:
    dump = _dump(
        _channel(1, "Main Stage", 13, bitrate=64000, user_limit=50),
        _channel(2, "Room", 2, bitrate=96000, user_limit=0, video_quality_mode=2),
        _channel(3, "📢┊news", 5, topic="Updates"),
        _channel(4, "motions", 15, flags=1 << 4, default_forum_layout=1, available_tags=[
            {"id": "7", "name": "Ethics", "moderated": True, "emoji_id": None, "emoji_name": "⚖️"},
        ]),
        _channel(5, "general", 0, rate_limit_per_user=10),
        _channel(6, "future", 99),
    )
    assert [(c["name"], c["type"]) for c in dump["channels"]] == [
        ("📢┊news", "news"), ("motions", "forum"), ("general", "text"), ("future", "unknown_type_99"),
        ("Main Stage", "stage_voice"), ("Room", "voice"),  # below the rest, as in the sidebar
    ]
    by_name = {c["name"]: c for c in dump["channels"]}
    assert by_name["general"]["slowmode_seconds"] == 10
    assert by_name["Room"]["video_quality"] == "full"
    assert by_name["motions"]["flags"] == ["require_tag"]
    assert by_name["motions"]["default_layout"] == "list_view"
    assert by_name["motions"]["tags"][0]["name"] == "Ethics"
    assert dump["categories"][0]["name"] == "🎙️ Voice"


def test_a_field_discord_adds_later_is_kept() -> None:
    channel = _dump(_channel(1, "a", 0, brand_new_setting=3))["channels"][0]
    assert channel["other"] == {"brand_new_setting": 3}


def test_open_threads_name_their_parent_and_tags() -> None:
    forum = _channel(1, "motions", 15, available_tags=[{"id": "7", "name": "Ethics"}])
    thread = {"id": "100000000000000200", "name": "Ban zoos?", "type": 11,
              "parent_id": forum["id"], "applied_tags": ["7"], "thread_metadata": {"locked": True}}
    entry = _dump(forum, threads=[thread])["threads"][0]
    assert (entry["parent_name"], entry["tags"], entry["locked"]) == ("motions", ["Ethics"], True)


# --- Reading the server -----------------------------------------------------

def _cached(channel_id: int, kind: discord.ChannelType = discord.ChannelType.text) -> SimpleNamespace:
    return SimpleNamespace(id=channel_id, type=kind, category_id=int(CATEGORY), position=9)


def _server(raw: list[dict[str, Any]], cached: list[SimpleNamespace], *, deleted: tuple[int, ...] = ()):
    # Specced on the real client, so a method the library drops fails here first.
    http = create_autospec(HTTPClient, instance=True)
    http.get_guild.side_effect = AsyncMock(return_value=_guild())
    http.get_all_guild_channels.side_effect = AsyncMock(return_value=[CATEGORY_PAYLOAD, *raw])
    http.get_active_threads.side_effect = AsyncMock(return_value={"threads": [], "members": []})
    http.get_role_member_counts.side_effect = AsyncMock(return_value={})
    guild = MagicMock(id=int(GUILD_ID), member_count=32, emojis=(), stickers=(), soundboard_sounds=())
    guild.channels = [_cached(int(CATEGORY), discord.ChannelType.category), *cached]
    guild.get_channel = lambda cid: None if cid in deleted else object()
    guild.get_member.return_value = None
    guild.fetch_member = AsyncMock(return_value=SimpleNamespace(name="sam"))
    return SimpleNamespace(http=http), guild


ADMIN = SimpleNamespace(id=int(MEMBER), name="owner")


@pytest.mark.asyncio
async def test_a_channel_discord_leaves_out_is_reported_as_hidden() -> None:
    seen = _channel(1, "general", 0)
    client, guild = _server([seen], [_cached(int(seen["id"])), _cached(555)])
    dump, hidden = await collect_server_dump(client, guild, ADMIN)
    assert [c.id for c in hidden] == [555]
    assert dump["complete"] is False
    entry = next(c for c in dump["channels"] if c["id"] == "555")
    assert (entry["name"], entry["hidden_from_bot"], entry["category_name"]) == (None, True, "🎙️ Voice")
    assert entry["permission_overwrites"] is None, "unknown must not read as 'none set'"


@pytest.mark.asyncio
async def test_a_channel_deleted_meanwhile_is_not_called_hidden() -> None:
    client, guild = _server([], [_cached(555)], deleted=(555,))
    dump, hidden = await collect_server_dump(client, guild, ADMIN)
    assert hidden == [] and dump["complete"] is True


@pytest.mark.asyncio
async def test_a_member_missing_from_the_cache_is_looked_up() -> None:
    private = _channel(1, "room", 2, permission_overwrites=[_overwrite(MEMBER, allow=VIEW, member=True)])
    client, guild = _server([private], [_cached(int(private["id"]))])
    dump, _ = await collect_server_dump(client, guild, ADMIN)
    assert dump["channels"][0]["permission_overwrites"][0]["name"] == "sam"


@pytest.mark.asyncio
@pytest.mark.parametrize("error,status,missing", [
    (discord.NotFound, 404, []),  # left the server: nothing more to find out
    (discord.HTTPException, 500, ["names of some members"]),
])
async def test_a_member_who_cannot_be_looked_up_is_kept_by_id(
    error: type[discord.HTTPException], status: int, missing: list[str]
) -> None:
    private = _channel(1, "room", 2, permission_overwrites=[_overwrite(MEMBER, allow=VIEW, member=True)])
    client, guild = _server([private], [_cached(int(private["id"]))])
    guild.fetch_member.side_effect = error(MagicMock(status=status, reason="x"), "x")
    dump, _ = await collect_server_dump(client, guild, ADMIN)
    row = dump["channels"][0]["permission_overwrites"][0]
    assert (row["id"], row["name"], row["allow"]) == (MEMBER, None, ["view_channel"])
    assert dump["missing"] == missing


@pytest.mark.asyncio
async def test_an_optional_part_that_fails_is_named_as_missing() -> None:
    client, guild = _server([], [])
    refused = discord.Forbidden(MagicMock(status=403, reason="Forbidden"), "Missing Permissions")
    client.http.get_role_member_counts.side_effect = AsyncMock(side_effect=refused)
    dump, _ = await collect_server_dump(client, guild, ADMIN)
    assert dump["complete"] is False
    assert dump["missing"] == ["number of members in each role"]
    assert dump["roles"][0]["member_count"] is None, "unknown must not read as zero"


# --- The file ---------------------------------------------------------------

def test_the_file_is_valid_json_with_exact_names_and_one_line_lists() -> None:
    dump = _dump(_channel(1, '📰┊"news" \\ updates', 0, permission_overwrites=[_overwrite(MOD, VIEW | SEND)]))
    text = render_json(dump)
    assert json.loads(text) == dump
    assert "📰┊" in text
    assert '"allow": ["view_channel", "send_messages"],' in text


def test_the_file_is_named_after_the_server_and_time() -> None:
    dump = _dump(guild=_guild(name="⚖️ My Debate Club!"))
    dump["fetched_at_utc"] = "2026-12-30T03:26:09+00:00"
    assert dump_filename(dump) == f"my-debate-club_{GUILD_ID}_2026-12-30_0326.json"


# --- The command ------------------------------------------------------------

def _interaction(client: Any, guild: Any, permissions: discord.Permissions) -> MagicMock:
    interaction = MagicMock(client=client, guild=guild, user=ADMIN, permissions=permissions, channel_id=1)
    interaction.filesize_limit = 10 * 1024 * 1024
    interaction.response.defer = AsyncMock()
    interaction.followup.send = AsyncMock()
    return interaction


def test_fetch_is_for_administrators_only() -> None:
    command = UtilityCog.fetch_cmd
    assert command.default_permissions == discord.Permissions(administrator=True)
    assert command.guild_only
    check = command.checks[0]
    everything_else = discord.Permissions.all()
    everything_else.administrator = False
    with pytest.raises(app_commands.MissingPermissions):
        check(_interaction(None, None, everything_else))
    assert check(_interaction(None, None, discord.Permissions(administrator=True)))


@pytest.mark.asyncio
async def test_fetch_posts_the_file_openly_where_it_was_used() -> None:
    seen = _channel(1, "general", 0)
    client, guild = _server([seen], [_cached(int(seen["id"])), _cached(555)])
    cog = UtilityCog(client)
    interaction = _interaction(client, guild, discord.Permissions(administrator=True))
    await UtilityCog.fetch_cmd.callback(cog, interaction)

    interaction.response.defer.assert_awaited_once_with()
    interaction.followup.send.assert_awaited_once()
    (text,), sent = interaction.followup.send.await_args
    assert not sent.get("ephemeral")
    assert "<#555>" in text and "View Channel" in text
    assert "all their permissions" not in text, "must not claim to be complete"
    assert json.loads(sent["file"].fp.read())["channels"][0]["name"] == "general"
