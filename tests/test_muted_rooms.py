"""What a muted member can see: their own channel with a timer, and nothing else.

The server, the roles and the channels here are the library's own objects, so
who can see what is worked out exactly as it is for the live bot. Only Discord's
answers to requests are stood in for, by ``Http``.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import discord
import pytest
import pytest_asyncio

import cogs.muted_rooms as muted_rooms
from cogs.mute import MuteCog
from cogs.muted_rooms import MutedRoomsCog, length_of, notice, room_name, time_left
from config import Config
from database import Database
from utils import mod_actions

GUILD, BOT, OWNER, SAM, BOO, MOD = 1, 2, 3, 40, 41, 42
MUTED, MODERATOR, BOOSTER, DEBATER = 50, 51, 52, 53
CATEGORY, GENERAL, LOUNGE, TICKET, HUB = 60, 61, 62, 63, 64
VIEW, SEND = discord.Permissions(view_channel=True).value, discord.Permissions(send_messages=True).value


def rule(target: int, allow: int = 0, deny: int = 0) -> dict[str, Any]:
    kind = 1 if target in (SAM, BOO, MOD, BOT) else 0
    return {"id": str(target), "type": kind, "allow": str(allow), "deny": str(deny)}


class Http:
    """What Discord does with the requests this feature makes."""

    def __init__(self) -> None:
        self.state: Any = None
        self.channels: dict[int, dict[str, Any]] = {}
        self.messages: dict[int, dict[int, str]] = {}
        self.pings: list[Any] = []
        self.calls: list[str] = []
        self.refuse: str | None = None
        self.next_id = 1000

    def _note(self, call: str) -> None:
        self.calls.append(call)
        if self.refuse is not None and call.startswith(self.refuse):
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions")  # type: ignore[arg-type]

    def new_id(self) -> int:
        self.next_id += 1
        return self.next_id

    def add(self, channel_id: int, name: str, kind: int = 0, rules: Any = (), parent: int | None = None) -> dict[str, Any]:
        self.channels[channel_id] = {
            "id": str(channel_id), "type": kind, "name": name, "position": len(self.channels), "guild_id": str(GUILD),
            "parent_id": str(parent) if parent else None, "permission_overwrites": list(rules),
        }
        return self.channels[channel_id]

    def tell(self, channel_id: int) -> None:
        """The event Discord sends after a change."""
        self.state.parse_channel_update(self.channels[channel_id])

    async def edit_channel_permissions(self, channel_id: Any, target: Any, allow: str, deny: str, kind: int, *, reason: str) -> None:
        self._note(f"set {channel_id} {target}")
        raw = self.channels[int(channel_id)]
        raw["permission_overwrites"] = [o for o in raw["permission_overwrites"] if o["id"] != str(target)]
        raw["permission_overwrites"].append({"id": str(target), "type": int(kind), "allow": allow, "deny": deny})
        self.tell(int(channel_id))

    async def delete_channel_permissions(self, channel_id: int, target: int, *, reason: str) -> None:
        self._note(f"clear {channel_id} {target}")
        raw = self.channels[channel_id]
        raw["permission_overwrites"] = [o for o in raw["permission_overwrites"] if o["id"] != str(target)]
        self.tell(channel_id)

    async def create_channel(self, guild_id: int, kind: int, *, reason: str, **options: Any) -> dict[str, Any]:
        self._note(f"create {options['name']}")
        rules = [dict(o, id=str(o["id"]), allow=str(o["allow"]), deny=str(o["deny"])) for o in options["permission_overwrites"]]
        return self.add(self.new_id(), options["name"], kind, rules, options.get("parent_id"))

    async def edit_channel(self, channel_id: int, *, reason: str, **options: Any) -> dict[str, Any]:
        self._note(f"edit {channel_id}")
        rules = options["permission_overwrites"]
        self.channels[channel_id]["permission_overwrites"] = [
            dict(o, id=str(o["id"]), allow=str(o["allow"]), deny=str(o["deny"])) for o in rules
        ]
        self.tell(channel_id)
        return self.channels[channel_id]

    async def delete_channel(self, channel_id: int, *, reason: str) -> None:
        self._note(f"delete {channel_id}")
        self.state.parse_channel_delete(self.channels.pop(channel_id))

    async def get_all_guild_channels(self, guild_id: int) -> list[dict[str, Any]]:
        return list(self.channels.values())

    async def get_member(self, guild_id: int, member_id: int) -> dict[str, Any]:
        member = self.state._get_guild(GUILD).get_member(member_id)
        if member is None:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Member")  # type: ignore[arg-type]
        return person(member_id, member.name, [role.id for role in member.roles[1:]], nick=member.nick)

    async def edit_member(self, guild_id: int, user_id: int, *, reason: str, **fields: Any) -> dict[str, Any]:
        self._note(f"member {user_id} {fields}")
        return person(user_id, "sam", [])

    async def send_message(self, channel_id: int, *, params: Any) -> dict[str, Any]:
        self._note(f"send {channel_id}")
        payload = params.payload
        self.pings.append(payload["allowed_mentions"])
        message_id = self.new_id()
        self.messages.setdefault(channel_id, {})[message_id] = payload["content"]
        return self._message(channel_id, message_id)

    async def edit_message(self, channel_id: int, message_id: int, *, params: Any) -> dict[str, Any]:
        self._note(f"rewrite {channel_id}")
        if message_id not in self.messages.get(channel_id, {}):
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")  # type: ignore[arg-type]
        self.messages[channel_id][message_id] = params.payload["content"]
        return self._message(channel_id, message_id)

    def _message(self, channel_id: int, message_id: int) -> dict[str, Any]:
        return {
            "id": str(message_id), "channel_id": str(channel_id), "content": self.messages[channel_id][message_id],
            "author": person(BOT, "bot", [])["user"], "timestamp": "2026-12-30T00:00:00+00:00", "edited_timestamp": None,
            "tts": False, "mention_everyone": False, "mentions": [], "mention_roles": [], "attachments": [], "embeds": [],
            "pinned": False, "type": 0,
        }


def person(user_id: int, name: str, roles: list[int], nick: str | None = None) -> dict[str, Any]:
    return {
        "user": {"id": str(user_id), "username": name, "global_name": None, "discriminator": "0", "avatar": None},
        "nick": nick, "roles": [str(role) for role in roles], "joined_at": "2026-12-01T00:00:00+00:00",
        "deaf": False, "mute": False, "flags": 0,
    }


def role(role_id: int, name: str, position: int, permissions: int = 0) -> dict[str, Any]:
    return {
        "id": str(role_id), "name": name, "position": position, "permissions": str(permissions), "color": 0,
        "colors": {"primary_color": 0}, "hoist": False, "managed": role_id == BOOSTER, "mentionable": False, "flags": 0,
    }


class Server:
    """A small server with a general channel, a booster lounge and Sam's ticket."""

    def __init__(self, db: Database) -> None:
        self.http = http = Http()
        everyone = discord.Permissions(
            view_channel=True, send_messages=True, read_message_history=True, connect=True, add_reactions=True,
            create_public_threads=True, create_private_threads=True, send_messages_in_threads=True, use_application_commands=True,
        )
        http.add(CATEGORY, "Muted", 4, [rule(GUILD, deny=VIEW), rule(MUTED, deny=VIEW)])
        http.add(GENERAL, "general", 0, [rule(MUTED, deny=VIEW)])
        http.add(LOUNGE, "lounge", 0, [rule(GUILD, deny=VIEW), rule(BOOSTER, allow=VIEW)])
        http.add(TICKET, "sam-support", 0, [rule(GUILD, deny=VIEW), rule(SAM, allow=VIEW | SEND)])
        http.add(HUB, "server-hub", 20)
        self.client = discord.Client(intents=discord.Intents.all())
        state = http.state = self.client._connection
        state.http = http  # type: ignore[assignment]
        self.guild = discord.Guild(state=state, data={  # type: ignore[typeddict-item]
            "id": str(GUILD), "name": "Debate", "owner_id": str(OWNER), "member_count": 5, "unavailable": False,
            "roles": [
                role(GUILD, "@everyone", 0, everyone.value), role(MUTED, "Muted", 5), role(MODERATOR, "Moderator", 6),
                role(BOOSTER, "Server Booster", 1), role(DEBATER, "Debater", 3), role(90, "Bot", 9, 8),
            ],
            "channels": list(http.channels.values()), "emojis": [], "features": [],
            "members": [
                person(OWNER, "owner", []), person(BOT, "bot", [90]), person(MOD, "mia", [MODERATOR]),
                person(SAM, "sam", [DEBATER, BOOSTER], nick="Sam the Debater"), person(BOO, "boo", [BOOSTER]),
            ],
        })
        state._add_guild(self.guild)
        state.user = SimpleNamespace(id=BOT)  # type: ignore[assignment]
        self.db = db
        self.bot = SimpleNamespace(
            db=db, http=http, guilds=[self.guild], get_guild={GUILD: self.guild}.get, wait_until_ready=AsyncMock(),
            config=Config(token="x", guild_id=GUILD, muted_role_id=MUTED, muted_category_id=CATEGORY, role_ids={"moderator": MODERATOR}),
        )
        self.cog = MutedRoomsCog(self.bot)  # type: ignore[arg-type]

    def give_roles(self, user_id: int, *roles: int) -> None:
        self.http.state.parse_guild_member_update({**self._as_payload(user_id), "roles": [str(r) for r in roles], "guild_id": str(GUILD)})

    def _as_payload(self, user_id: int) -> dict[str, Any]:
        member = self.guild.get_member(user_id)
        assert member is not None
        return person(user_id, member.name, [], nick=member.nick)

    async def mute(self, user_id: int = SAM, *, roles: tuple[int, ...] = (MUTED, BOOSTER), hours: float = 24, reason: str = "Spam") -> None:
        await self.db.save_muted_member_roles(
            GUILD, user_id, [DEBATER], expires_at=time.time() + hours * 3600, reason="Manual role mute by mia: Spam", shown_reason=reason
        )
        self.give_roles(user_id, *roles)
        await self.look(user_id)

    async def unmute(self, user_id: int = SAM) -> None:
        self.give_roles(user_id, DEBATER, BOOSTER)
        await self.db.clear_muted_member_roles(GUILD, user_id)
        await self.look(user_id)

    async def look(self, *people: int) -> None:
        for user_id in people:
            self.cog.wake(GUILD, user_id)
        while self.cog._tasks:
            await asyncio.gather(*self.cog._tasks.values())

    def sees(self, user_id: int) -> list[str]:
        member = self.guild.get_member(user_id)
        assert member is not None
        return [c.name for c in self.guild.channels if not isinstance(c, discord.CategoryChannel) and c.permissions_for(member).view_channel]

    def room(self) -> discord.TextChannel:
        (channel,) = [c for c in self.guild.text_channels if c.name.startswith("🔇")]
        return channel

    def text(self) -> str:
        (content,) = self.http.messages[self.room().id].values()
        return content


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "muted.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


@pytest_asyncio.fixture
async def server(db: Database) -> Server:
    return Server(db)


# -- the words --------------------------------------------------------------------


@pytest.mark.parametrize(("seconds", "text"), [
    (86400, "24h 0m"), (86399, "24h 0m"), (85259, "23h 41m"), (3601, "1h 1m"), (3600, "1h 0m"), (3599, "1h 0m"),
    (2460, "41m"), (121, "3m"), (120, "2m 0s"), (111, "2m 0s"), (110, "1m 50s"), (61, "1m 10s"), (60, "1m 0s"), (50, "50s"), (0.4, "10s"),
])
def test_the_time_left_never_says_less_than_there_is(seconds: float, text: str) -> None:
    assert time_left(seconds) == text


@pytest.mark.parametrize(("seconds", "text"), [
    (86400, "24 hours"), (86399.6, "24 hours"), (3600, "1 hour"), (5400, "1 hour 30 minutes"), (60, "1 minute"), (5, "1 minute"),
])
def test_how_long_a_mute_is(seconds: float, text: str) -> None:
    assert length_of(seconds) == text


@pytest.mark.parametrize(("nick", "name"), [
    ("Sam the Debater", "🔇┊sam-the-debater"), ("ana / O'Neil", "🔇┊ana-o-neil"), ("हिन्दी", "🔇┊हिन्दी"), ("محمد", "🔇┊محمد"),
    ("Boo ✨", "🔇┊boo-✨"), ("꧁★꧂", "🔇┊user-name"), ("...", "🔇┊user-name"), ("a" * 200, "🔇┊" + "a" * 98),
])
def test_the_channel_is_named_after_the_person(nick: str, name: str) -> None:
    assert room_name(SimpleNamespace(display_name=nick, name="user.name", id=7)) == name  # type: ignore[arg-type]


def test_somebody_without_a_usable_name() -> None:
    assert room_name(SimpleNamespace(display_name="!!!", name="...", id=7)) == "🔇┊7"  # type: ignore[arg-type]


def test_the_message_says_how_long_why_and_what_is_left() -> None:
    mute = {"saved_at": 1000.0, "muted_at": 1000.0, "expires_at": 1000.0 + 86400, "shown_reason": "Same link\n\nin five channels"}
    text = notice("<@40>", mute, 1000.0 + 43200)
    assert "<@40>, you are muted for 24 hours" in text and "**Reason:** Same link in five channels" in text
    assert "# ⏳ 12h 0m left" in text and "▰" * 10 + "▱" * 10 in text and "<t:87400:F> (<t:87400:R>)" in text
    assert "you can't write in it" in text
    over = notice("<@40>", mute, 1000.0 + 86401)
    assert "Time is up" in over and "left" not in over
    assert "No reason was given." in notice("<@40>", {**mute, "shown_reason": ""}, 2000.0)
    assert "24h 0m left" in notice("<@40>", mute, 900.0)  # a clock that runs slow does not add time


# -- being muted -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_muted_member_sees_one_channel_and_cannot_write_in_it(server: Server) -> None:
    before = server.sees(SAM)
    assert {"general", "lounge", "sam-support"} <= set(before)
    await server.mute()
    room = server.room()
    assert room.name == "🔇┊sam-the-debater" and room.category_id == CATEGORY
    assert server.sees(SAM) == [room.name]
    can = room.permissions_for(server.guild.get_member(SAM))  # type: ignore[arg-type]
    assert can.read_message_history
    assert not any((
        can.send_messages, can.add_reactions, can.create_public_threads, can.create_private_threads,
        can.send_messages_in_threads, can.use_application_commands,
    ))
    text = server.text()
    assert "muted for 24 hours" in text and "**Reason:** Spam" in text and "⏳" in text and "mia" not in text
    assert [(ping["parse"], ping["users"]) for ping in server.http.pings] == [([], [SAM])]  # them, and nobody else


@pytest.mark.asyncio
async def test_two_muted_members_cannot_see_each_others_channel(server: Server) -> None:
    await server.mute(SAM)
    await server.mute(BOO, reason="Insults")
    rooms = {c.name for c in server.guild.text_channels if c.name.startswith("🔇")}
    assert rooms == {"🔇┊sam-the-debater", "🔇┊boo"}
    assert server.sees(SAM) == ["🔇┊sam-the-debater"] and server.sees(BOO) == ["🔇┊boo"]
    assert rooms <= set(server.sees(MOD))  # the people who can read the mute log


@pytest.mark.asyncio
async def test_the_end_of_a_mute_puts_everything_back_as_it_was(server: Server) -> None:
    def rules() -> dict[int, list[tuple[str, str, str]]]:
        return {i: sorted((o["id"], o["allow"], o["deny"]) for o in raw["permission_overwrites"]) for i, raw in server.http.channels.items() if i != HUB}

    before, saw = rules(), server.sees(SAM)
    await server.mute()
    assert rules()[TICKET] != before[TICKET] and rules()[LOUNGE] != before[LOUNGE]
    await server.unmute()
    assert rules() == before and server.sees(SAM) == saw
    assert await server.db.list_muted_people(GUILD) == [] and await server.db.get_muted_room(GUILD, SAM) is None


@pytest.mark.asyncio
async def test_what_somebody_else_changed_meanwhile_is_kept(server: Server) -> None:
    await server.mute()
    server.http.channels[TICKET]["permission_overwrites"] = [rule(GUILD, deny=VIEW), rule(SAM, allow=SEND)]  # staff took it away
    server.http.tell(TICKET)
    del server.http.channels[LOUNGE]
    server.http.state.parse_channel_delete({"id": str(LOUNGE), "guild_id": str(GUILD), "type": 0})
    await server.unmute()
    assert "sam-support" not in server.sees(SAM) and not [c for c in server.http.calls if c.startswith("clear 62")]


@pytest.mark.asyncio
async def test_a_channel_hidden_a_moment_ago_is_not_noted_as_hidden_before(server: Server) -> None:
    """Discord's event for the ticket arrives while the lounge is being hidden.

    The ticket was then written down a second time, as a channel Sam had never
    been let into, and he did not get it back.
    """
    await server.db.add_muted_hidden_channel(GUILD, SAM, TICKET, was_allowed=True)
    real = server.http.edit_channel_permissions

    async def with_a_late_event(channel_id: Any, *args: Any, **kwargs: Any) -> None:
        await real(channel_id, *args, **kwargs)
        if int(channel_id) == LOUNGE:
            await real(TICKET, SAM, str(SEND), str(VIEW), 1, reason="the look before this one")

    server.http.edit_channel_permissions = with_a_late_event  # type: ignore[method-assign]
    await server.mute()
    noted = {row["channel_id"]: row["was_allowed"] for row in await server.db.list_muted_hidden_channels(GUILD, SAM)}
    assert noted == {LOUNGE: 0, TICKET: 1}


@pytest.mark.asyncio
async def test_a_role_gained_while_muted_opens_nothing(server: Server) -> None:
    await server.mute()
    server.http.add(70, "debaters-only", 0, [rule(GUILD, deny=VIEW), rule(DEBATER, allow=VIEW)])
    server.http.state.parse_channel_create(server.http.channels[70])
    server.give_roles(SAM, MUTED, BOOSTER, DEBATER)
    await server.look(SAM)
    assert server.sees(SAM) == [server.room().name]


@pytest.mark.asyncio
async def test_a_muted_member_is_taken_out_of_voice(server: Server) -> None:
    server.http.add(71, "Talk", 2, [rule(MUTED, deny=VIEW)]).update(bitrate=64000, user_limit=0)
    server.http.state.parse_channel_create(server.http.channels[71])
    server.guild._voice_states[SAM] = discord.VoiceState(  # type: ignore[attr-defined]
        data={"session_id": "x", "channel_id": "71", "deaf": False, "mute": False, "self_deaf": False, "self_mute": False, "suppress": False},  # type: ignore[arg-type]
        channel=server.guild.get_channel(71),  # type: ignore[arg-type]
    )
    await server.mute()
    assert f"member {SAM} {{'channel_id': None}}" in server.http.calls


# -- the timer ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_message_is_only_rewritten_when_the_time_shown_changes(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = SimpleNamespace(now=time.time())
    monkeypatch.setattr(muted_rooms, "time", SimpleNamespace(time=lambda: clock.now, monotonic=time.monotonic))
    await server.mute()
    clock.now = (await server.db.get_active_mute(GUILD, SAM) or {})["expires_at"] - 86400
    first, shown = server.text(), []
    assert "24h 0m left" in first
    for _ in range(18):  # three minutes, looked at every ten seconds
        clock.now += 10
        await server.look(SAM)
        shown.append(server.text())
    assert sum(call.startswith("rewrite") for call in server.http.calls) == 3
    assert shown[-1] != first and "23h 57m left" in shown[-1]
    assert sum(call.startswith("send") for call in server.http.calls) == 1


@pytest.mark.asyncio
async def test_a_change_of_the_end_shows(server: Server) -> None:
    await server.mute()
    await server.db.set_muted_member_expiry(GUILD, SAM, time.time() + 1800)
    await server.look(SAM)
    assert "30m left" in server.text()


# -- keeping it that way --------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_second_look_changes_nothing(server: Server) -> None:
    await server.mute()
    calls = list(server.http.calls)
    for _ in range(3):
        await server.look(SAM)
    assert server.http.calls == calls


@pytest.mark.asyncio
async def test_being_told_many_times_at_once_makes_one_channel(server: Server) -> None:
    await server.db.save_muted_member_roles(GUILD, SAM, [], expires_at=time.time() + 60)
    server.give_roles(SAM, MUTED)
    await server.look(SAM, SAM, SAM)
    assert sum(call.startswith("create") for call in server.http.calls) == 1


@pytest.mark.asyncio
async def test_an_unmute_while_the_channel_is_being_made(server: Server) -> None:
    real = server.http.create_channel

    async def slow(*args: Any, **options: Any) -> dict[str, Any]:
        made = await real(*args, **options)
        server.give_roles(SAM, DEBATER, BOOSTER)
        await server.db.clear_muted_member_roles(GUILD, SAM)
        await server.cog.on_mute_changed({"guild_id": GUILD, "user_id": SAM})
        return made

    server.http.create_channel = slow  # type: ignore[method-assign]
    await server.mute()
    assert not [c for c in server.guild.text_channels if c.name.startswith("🔇")]
    assert await server.db.list_muted_people(GUILD) == [] and "general" in server.sees(SAM)


@pytest.mark.asyncio
async def test_after_a_restart_the_same_channel_and_message_go_on(server: Server) -> None:
    await server.mute()
    room = server.room().id
    server.cog = MutedRoomsCog(server.bot)  # type: ignore[arg-type]
    await server.look(SAM)
    assert server.room().id == room and sum(c.startswith(("send", "create")) for c in server.http.calls) == 2


@pytest.mark.asyncio
async def test_a_channel_or_message_deleted_by_hand_comes_back(server: Server) -> None:
    await server.mute()
    server.http.messages[server.room().id].clear()
    await server.db.set_muted_member_expiry(GUILD, SAM, time.time() + 1800)
    await server.look(SAM)
    assert "30m left" in server.text()
    old = server.room().id
    server.http.state.parse_channel_delete(server.http.channels.pop(old))
    await server.look(SAM)
    assert server.room().id != old and "30m left" in server.text()


@pytest.mark.asyncio
async def test_permissions_changed_by_hand_are_put_right(server: Server) -> None:
    await server.mute()
    room = server.room().id
    for rules in ([rule(GUILD, deny=VIEW)], [rule(SAM, allow=VIEW | SEND)]):  # synced with the category; allowed to write
        server.http.channels[room]["permission_overwrites"] = rules
        server.http.tell(room)
        await server.look(SAM)
        assert server.sees(SAM) == [server.room().name] and "🔇┊sam-the-debater" not in server.sees(BOO)
        assert not server.room().permissions_for(server.guild.get_member(SAM)).send_messages  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_leaving_removes_the_channel_and_coming_back_brings_it_back(server: Server) -> None:
    await server.mute()
    payload = server._as_payload(SAM)
    server.http.state.parse_guild_member_remove({"guild_id": str(GUILD), "user": payload["user"]})
    await server.look(SAM)
    assert not [c for c in server.guild.text_channels if c.name.startswith("🔇")]
    server.http.state.parse_guild_member_add({**payload, "guild_id": str(GUILD)})
    await server.look(SAM)
    assert not [c for c in server.guild.text_channels if c.name.startswith("🔇")]  # the role is not back yet
    server.give_roles(SAM, MUTED)
    await server.look(SAM)
    assert server.sees(SAM) == [server.room().name] and "**Reason:** Spam" in server.text()


@pytest.mark.asyncio
async def test_no_channel_before_the_role_is_there(server: Server) -> None:
    await server.db.save_muted_member_roles(GUILD, SAM, [], expires_at=time.time() + 60)
    await server.look(SAM)
    assert server.http.calls == []


@pytest.mark.asyncio
async def test_a_refusal_is_reported_once_and_tried_again_later(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    said = AsyncMock()
    monkeypatch.setattr(muted_rooms, "post_bot_log", said)
    server.http.refuse = "create"
    await server.mute()
    await server.cog._check_everyone(server.guild)
    await server.look()
    assert server.http.calls.count("create 🔇┊sam-the-debater") == 1  # waiting, not hammering
    await server.look(SAM)
    said.assert_awaited_once()
    started = time.monotonic()
    assert await server.cog.link_for(server.guild.get_member(SAM)) is None  # type: ignore[arg-type]
    assert time.monotonic() - started < 0.5  # nobody waits for a link that is not coming
    server.http.refuse = None
    server.cog._paused[(GUILD, SAM)] = 0.0
    await server.cog._check_everyone(server.guild)
    await server.look()
    assert server.sees(SAM) == [server.room().name] and not server.cog._paused


@pytest.mark.asyncio
async def test_a_missing_or_full_category(server: Server) -> None:
    server.http.state.parse_channel_delete(server.http.channels.pop(CATEGORY))
    await server.mute()
    made = server.room().category
    assert made is not None and made.name == "Muted" and made.id != CATEGORY
    assert not made.permissions_for(server.guild.default_role).view_channel
    for number in range(49):
        server.http.add(200 + number, f"x{number}", 0, [rule(GUILD, deny=VIEW)], parent=made.id)
        server.http.state.parse_channel_create(server.http.channels[200 + number])
    await server.mute(BOO)
    (second,) = [c for c in server.guild.text_channels if c.name == "🔇┊boo"]
    assert second.category is None and server.sees(BOO) == ["🔇┊boo"]


# -- every channel, also later ones ------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [0, 2, 4, 5, 13, 15])
async def test_a_new_channel_is_hidden_from_the_muted_role(server: Server, kind: int) -> None:
    raw = server.http.add(80, "new", kind)
    raw.update(bitrate=64000, user_limit=0) if kind in (2, 13) else None
    server.http.state.parse_channel_create(raw)
    channel = server.guild.get_channel(80)
    assert channel is not None and channel.permissions_for(server.guild.get_role(MUTED)).view_channel  # type: ignore[arg-type]
    await server.cog.on_guild_channel_create(channel)
    assert not channel.permissions_for(server.guild.get_role(MUTED)).view_channel  # type: ignore[arg-type]
    assert channel.permissions_for(server.guild.get_member(MOD)).view_channel  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_channel_opened_later_is_hidden_and_a_private_one_is_left_alone(server: Server) -> None:
    before = server.guild.get_channel(LOUNGE)
    assert before is not None
    await server.cog._hide_from_muted(before)
    assert server.http.calls == []
    before = SimpleNamespace(overwrites=dict(before.overwrites))
    server.http.channels[LOUNGE]["permission_overwrites"] = []
    server.http.tell(LOUNGE)
    await server.cog.on_guild_channel_update(before, server.guild.get_channel(LOUNGE))  # type: ignore[arg-type]
    assert server.http.calls == [f"set {LOUNGE} {MUTED}"]


@pytest.mark.asyncio
async def test_a_channel_allowed_for_the_muted_role_on_purpose_stays_open(server: Server) -> None:
    server.http.channels[GENERAL]["permission_overwrites"] = [rule(MUTED, allow=VIEW)]
    server.http.tell(GENERAL)
    await server.cog.on_ready()
    await server.mute()
    assert set(server.sees(SAM)) == {"general", server.room().name}


@pytest.mark.asyncio
async def test_a_kind_of_channel_the_library_does_not_know_is_hidden_too(server: Server) -> None:
    assert server.guild.get_channel(HUB) is None
    await server.cog.on_ready()
    assert server.http.channels[HUB]["permission_overwrites"] == [rule(MUTED, deny=VIEW)]
    await server.cog.on_ready()
    assert server.http.calls == [f"set {HUB} {MUTED}"]  # once is enough


@pytest.mark.asyncio
async def test_nobodys_name_is_ever_put_on_a_category(server: Server) -> None:
    """Channels made in a category copy its permissions, and that copy would stay after the mute."""
    server.http.channels[CATEGORY]["permission_overwrites"].append(rule(BOOSTER, allow=VIEW))
    server.http.tell(CATEGORY)
    await server.mute()
    assert not [o for o in server.http.channels[CATEGORY]["permission_overwrites"] if o["type"] == 1]


@pytest.mark.asyncio
async def test_other_servers_are_left_alone(server: Server) -> None:
    server.bot.config = Config(token="x", guild_id=999, muted_role_id=MUTED)
    server.http.channels[GENERAL]["permission_overwrites"] = []
    server.http.tell(GENERAL)
    await server.cog.on_ready()
    await server.mute()
    assert server.http.calls == []


# -- where the reason comes from -------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_end_of_a_mute_is_announced(db: Database) -> None:
    heard: list[tuple[str, dict[str, Any]]] = []
    db.on_event = lambda name, payload: heard.append((name, payload))
    await db.save_muted_member_roles(GUILD, SAM, [], expires_at=5.0)
    await db.clear_muted_member_roles(GUILD, SAM)
    assert heard == [("mute_changed", {"guild_id": GUILD, "user_id": SAM})]


@pytest.mark.asyncio
async def test_somebody_muted_before_the_update_still_reads_why(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    database = Database(path)
    await database.connect()
    for user_id, why in ((SAM, "Spam"), (BOO, "Muted role removed manually")):  # what the old version noted for a role given by hand
        await database.save_muted_member_roles(GUILD, user_id, [], expires_at=time.time() + 60, reason="Manual role mute by mia: Spam")
        await database.record_direct_mute(guild_id=GUILD, user_id=user_id, username="x", moderator_id=MOD, reason=why, category="x")
    await database.close()
    async with aiosqlite.connect(path) as raw:
        await raw.execute("ALTER TABLE muted_member_roles DROP COLUMN shown_reason")
        await raw.commit()
    for _ in range(2):
        database = Database(path)
        await database.connect()
        reasons = [(await database.get_active_mute(GUILD, user_id) or {})["shown_reason"] for user_id in (SAM, BOO)]
        await database.close()
        assert reasons == ["Spam", ""]


@pytest.mark.asyncio
async def test_the_direct_message_links_to_the_channel(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    await server.mute()
    member = MagicMock(spec=discord.Member)
    member.id, member.guild, member.send = SAM, server.guild, AsyncMock()
    server.bot.get_cog = lambda name: server.cog if name == "MutedRoomsCog" else None
    monkeypatch.setattr(mod_actions, "_member_explanation", AsyncMock(return_value="It was spam."))
    assert await mod_actions.send_role_mute_dm(member, bot=server.bot, reason="Spam")  # type: ignore[arg-type]
    text = member.send.await_args.args[0]
    assert f"https://discord.com/channels/{GUILD}/{server.room().id}" in text and "It was spam." in text
    await mod_actions.send_role_mute_dm(member, bot=server.bot, reason="")  # type: ignore[arg-type]
    assert "No reason was given." in member.send.await_args.args[0]  # nothing to explain, so nothing made up


@pytest.mark.asyncio
async def test_no_link_when_there_is_no_channel(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    member = MagicMock(spec=discord.Member)
    member.id, member.guild = SAM, server.guild
    server.bot.get_cog = lambda name: server.cog
    monkeypatch.setattr(muted_rooms, "LINK_WAIT_SECONDS", 1)
    assert await mod_actions.own_channel_link(server.bot, member) is None  # type: ignore[arg-type]
    assert await mod_actions.own_channel_link(None, member) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("given", "shown"), [("Racist jokes", "Racist jokes"), (None, "")])
async def test_the_reason_for_a_role_given_by_hand(server: Server, monkeypatch: pytest.MonkeyPatch, given: str | None, shown: str) -> None:
    """Without one the bot used to note "Muted role removed manually"."""
    entry = SimpleNamespace(target=SimpleNamespace(id=SAM), created_at=discord.utils.utcnow(), user=SimpleNamespace(id=MOD), reason=given)

    async def audit_logs(**_: Any) -> Any:
        yield entry

    dm = AsyncMock(return_value=True)
    monkeypatch.setattr("cogs.mute.send_role_mute_dm", dm)
    monkeypatch.setattr("cogs.mute.post_mod_log_embed", AsyncMock())
    monkeypatch.setattr(discord.Guild, "audit_logs", lambda self, **options: audit_logs(**options))
    server.bot.user, server.bot.dispatch = SimpleNamespace(id=BOT), MagicMock()
    cog = MuteCog(server.bot)  # type: ignore[arg-type]
    before = SimpleNamespace(roles=list(server.guild.get_member(SAM).roles))  # type: ignore[union-attr]
    server.give_roles(SAM, DEBATER, BOOSTER, MUTED)
    await cog.on_member_update(before, server.guild.get_member(SAM))  # type: ignore[arg-type]
    mute = await server.db.get_active_mute(GUILD, SAM)
    assert mute is not None and mute["shown_reason"] == shown and "removed" not in mute["reason"]
    assert dm.await_args is not None and dm.await_args.kwargs["reason"] == shown
    server.bot.dispatch.assert_called_once_with("mute_changed", {"guild_id": GUILD, "user_id": SAM})
