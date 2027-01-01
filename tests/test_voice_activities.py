"""Everybody can use Activities in every voice chat, now and later, but not in the Study Room and AFK.

The server here is the library's own object, so what a member may do is worked
out exactly as it is for the live bot. ``Http`` stands in for Discord's answers.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import discord
import pytest
import pytest_asyncio
from dotenv import dotenv_values

from automations import newest_job
from automations.voice_activities import JOB, build
from bot import EXTENSIONS
from cogs.personal_rooms import PersonalRoomsCog
from cogs.voice_activities import VoiceActivitiesCog, allow_activities, is_on
from config import Config, load_config
from database import Database
from utils.automation import Context, Outcome, Rest, bits, plan_job, run_steps, undo_steps
from utils.registry import ObjectRegistry

GUILD, BOT, OWNER, SAM, MUTED = 1, 2, 3, 40, 50
TEXT, VOICE, CATEGORY, STAGE = 0, 2, 4, 13
CHATS, LOUNGE, MUSIC, STUDY, AFK = 100, 101, 102, 103, 104
DUOS, DUO_1, DUO_2 = 110, 111, 112
EVENTS, NEWS, MATCH, MAIN_STAGE = 120, 121, 122, 123
CUSTOM, HUB, SAMS_ROOM = 130, 131, 132
LOOSE = 140
EMPTY = 150
ACTIVITIES, EXTERNAL = bits("use_embedded_activities"), bits("use_external_apps")
OPEN = {LOUNGE, MUSIC, DUO_1, DUO_2, MATCH, HUB, SAMS_ROOM, LOOSE}
CONFIG = Config(
    token="x", guild_id=GUILD, no_activities_channel_ids=(STUDY,), create_room_category_id=CUSTOM,
    create_room_hub_channel_id=HUB, muted_role_id=MUTED,
)


Layout = dict[int, list[tuple[int, int, int]]]  # channel -> who, what they may, what they may not


def apart_from_activities(layout: Layout) -> Layout:
    other = ~(ACTIVITIES | EXTERNAL)
    return {
        number: [(who, allow & other, deny & other) for who, allow, deny in rules if (allow | deny) & other]
        for number, rules in layout.items()
    }


def rule(target: int, allow: int = 0, deny: int = 0) -> dict[str, Any]:
    return {"id": str(target), "type": int(target == SAM), "allow": str(allow), "deny": str(deny)}


def refusal(kind: type[discord.HTTPException], status: int) -> discord.HTTPException:
    return kind(SimpleNamespace(status=status, reason="no"), "no")  # type: ignore[arg-type]


class Http:
    """The server as Discord has it, and the few requests this feature makes."""

    def __init__(self) -> None:
        self.state: Any = None
        self.channels: dict[int, dict[str, Any]] = {}
        self.calls: list[str] = []
        self.error: discord.HTTPException | None = None
        hidden = rule(MUTED, deny=bits("view_channel"))
        # As on the live server: in some rooms somebody has already tried "Use Activities" alone.
        self.add(CHATS, "Voice channels", CATEGORY, None, hidden)
        self.add(LOUNGE, "Lounge", VOICE, CHATS, hidden, rule(GUILD, ACTIVITIES))
        self.add(MUSIC, "Music Room", VOICE, CHATS, hidden, rule(GUILD, ACTIVITIES))
        self.add(STUDY, "Study Room", VOICE, CHATS, hidden)
        self.add(AFK, "AFK", VOICE, CHATS, hidden, rule(GUILD, deny=bits("speak")))
        self.add(DUOS, "Duo rooms", CATEGORY, None, hidden)
        self.add(DUO_1, "Duo 1", VOICE, DUOS, hidden)
        self.add(DUO_2, "Duo 2", VOICE, DUOS, hidden)
        self.add(EVENTS, "Tournaments", CATEGORY, None, hidden)
        self.add(NEWS, "tournament-news", TEXT, EVENTS, hidden)
        self.add(MATCH, "Match Room", VOICE, EVENTS, hidden, rule(GUILD, deny=bits("speak")))
        self.add(MAIN_STAGE, "Main Stage", STAGE, EVENTS, hidden)
        self.add(CUSTOM, "Create your own Room", CATEGORY, None, hidden)
        self.add(HUB, "Join to Create", VOICE, CUSTOM, hidden)
        self.add(SAMS_ROOM, "Sam's VC", VOICE, CUSTOM, hidden, rule(GUILD, deny=bits("connect")), rule(SAM, bits("connect")))
        self.add(LOOSE, "Old room", VOICE, None, hidden)
        self.add(EMPTY, "Muted", CATEGORY, None, hidden)

    def add(self, number: int, name: str, kind: int, parent: int | None, *rules: dict[str, Any]) -> dict[str, Any]:
        self.channels[number] = {
            "id": str(number), "type": kind, "name": name, "position": len(self.channels), "guild_id": str(GUILD),
            "parent_id": str(parent) if parent else None, "permission_overwrites": [dict(item) for item in rules],
            "bitrate": 64000, "user_limit": 0,
        }
        return self.channels[number]

    def layout(self) -> Layout:
        return {
            number: sorted((int(o["id"]), int(o["allow"]), int(o["deny"])) for o in raw["permission_overwrites"])
            for number, raw in self.channels.items()
        }

    async def request(self, route: discord.http.Route, **kwargs: Any) -> Any:
        """What /automate asks for."""
        if route.url.endswith("/roles"):
            return [role(GUILD, "@everyone", EVERYONE), role(MUTED, "Muted", 0)]
        if route.url.endswith("/channels"):
            return [dict(raw) for raw in self.channels.values()]
        number = int(route.url.rpartition("/")[2])
        self.calls.append(f"{route.method} {number}")
        if number not in self.channels:
            raise refusal(discord.NotFound, 404)
        self.channels[number].update(kwargs["json"])
        self.state.parse_channel_update(self.channels[number])
        return dict(self.channels[number])

    async def edit_channel_permissions(self, number: Any, target: Any, allow: str, deny: str, kind: int, *, reason: str) -> None:
        """What the cogs ask for."""
        self.calls.append(f"set {number} {target}")
        if self.error is not None:
            raise self.error
        raw = self.channels[int(number)]
        raw["permission_overwrites"] = [o for o in raw["permission_overwrites"] if o["id"] != str(target)]
        raw["permission_overwrites"].append({"id": str(target), "type": int(kind), "allow": allow, "deny": deny})
        self.state.parse_channel_update(raw)


EVERYONE = bits("view_channel connect speak send_messages use_application_commands use_embedded_activities")


def role(number: int, name: str, permissions: int) -> dict[str, Any]:
    return {
        "id": str(number), "name": name, "position": 0 if number == GUILD else 5, "permissions": str(permissions), "color": 0,
        "colors": {"primary_color": 0}, "hoist": False, "managed": False, "mentionable": False, "flags": 0,
    }


def person(number: int, name: str) -> dict[str, Any]:
    return {
        "user": {"id": str(number), "username": name, "global_name": None, "discriminator": "0", "avatar": None},
        "nick": None, "roles": [], "joined_at": "2026-12-01T00:00:00+00:00", "deaf": False, "mute": False, "flags": 0,
    }


class Server:
    def __init__(self, db: Database) -> None:
        self.http = http = Http()
        state = http.state = discord.Client(intents=discord.Intents.all())._connection
        state.http = http  # type: ignore[assignment]
        self.guild = discord.Guild(state=state, data={  # type: ignore[typeddict-item]
            "id": str(GUILD), "name": "Debate", "owner_id": str(OWNER), "member_count": 3, "unavailable": False,
            "afk_channel_id": str(AFK), "roles": [role(GUILD, "@everyone", EVERYONE), role(MUTED, "Muted", 0)],
            "channels": list(http.channels.values()), "emojis": [], "features": [],
            "members": [person(OWNER, "owner"), person(BOT, "bot"), person(SAM, "sam")],
        })
        state._add_guild(self.guild)
        self.bot = SimpleNamespace(db=db, http=http, guilds=[self.guild], config=CONFIG, registry=ObjectRegistry(db))
        self.cog = VoiceActivitiesCog(self.bot)  # type: ignore[arg-type]

    async def context(self) -> Context:
        ctx = Context(self.bot, self.guild, JOB.id, Rest(self.bot, GUILD, "test"))  # type: ignore[arg-type]
        await ctx.refresh()
        return ctx

    async def plan(self) -> dict[str, list[str]]:
        """What the owner gets to read: the waiting changes by section."""
        waiting: dict[str, list[str]] = {}
        for step, plan in await plan_job(await self.context(), build(CONFIG, self.guild)):
            assert plan.state != "blocked", plan
            if plan.state == "todo":
                waiting.setdefault(step.section, []).append(plan.line)  # type: ignore[attr-defined]
        return waiting

    async def automate(self) -> Outcome:
        ctx = await self.context()
        ctx.run_id = await self.bot.db.start_automation_run(GUILD, JOB.id, OWNER)
        return await run_steps(ctx, build(CONFIG, self.guild))

    async def undo(self) -> Outcome:
        return await undo_steps(await self.context(), await self.bot.db.list_automation_steps(GUILD, JOB.id))

    async def make(self, number: int, kind: int, parent: int | None, *rules: dict[str, Any]) -> Any:
        """Somebody makes a channel. Like in Discord, it starts with the permissions of its category."""
        from_category = self.http.channels[parent]["permission_overwrites"] if parent and not rules else ()
        self.http.state.parse_channel_create(self.http.add(number, "new", kind, parent, *rules, *from_category))
        channel = self.guild.get_channel(number)
        assert channel is not None
        await self.cog.on_guild_channel_create(channel)
        return channel

    def can_play(self) -> set[int]:
        """The channels where an ordinary member can start an Activity that was not added to the server."""
        sam = self.guild.get_member(SAM)
        assert sam is not None
        return {
            channel.id for channel in self.guild.channels if not isinstance(channel, discord.CategoryChannel)
            and (may := channel.permissions_for(sam)).use_embedded_activities and may.use_external_apps
        }


@pytest_asyncio.fixture
async def server(tmp_path: Path) -> AsyncIterator[Server]:
    db = Database(tmp_path / "bot.db")
    await db.connect()
    try:
        yield Server(db)
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# /automate
# ---------------------------------------------------------------------------


def test_this_is_the_job_that_automate_offers() -> None:
    assert newest_job() is JOB
    assert "cogs.voice_activities" in EXTENSIONS


def test_the_settings_file_names_the_study_room_and_afk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    name = "NO_ACTIVITIES_CHANNEL_IDS"
    shared = dotenv_values(Path(__file__).resolve().parent.parent / ".env.example")
    monkeypatch.setenv("TOKEN", "not-a-real-token")
    monkeypatch.setenv(name, shared[name] or "")
    config = load_config(env_file=tmp_path / "none", example_file=None)
    assert config.no_activities_channel_ids == (1576233097991692380, 1576233115322687610)


@pytest.mark.asyncio
async def test_the_owner_sees_every_voice_chat_by_category(server: Server) -> None:
    before = server.http.layout()
    allowed = "everyone can use Activities"
    assert await server.plan() == {
        "New voice chats": ["every voice chat made later gets this too, also rooms from Join to Create"],
        "No Activities": ["Study Room: Activities stay off", "AFK: Activities stay off"],
        "Without a category": [f"Old room: {allowed}"],
        "Voice channels": [
            "Voice channels: the category itself, for its voice chats", f"Lounge: {allowed}", f"Music Room: {allowed}",
        ],
        "Duo rooms": ["Duo rooms: the category itself, for its voice chats", f"Duo 1: {allowed}", f"Duo 2: {allowed}"],
        "Tournaments": [f"Match Room: {allowed}"],
        "Create your own Room": [
            "Create your own Room: the category itself, for its voice chats", f"Join to Create: {allowed}", f"Sam's VC: {allowed}",
        ],
    }
    assert server.http.layout() == before and not server.http.calls  # looking changes nothing


@pytest.mark.asyncio
async def test_everyone_can_play_in_every_voice_chat_but_two(server: Server) -> None:
    assert server.can_play() == set()  # "Use Activities" alone did not help
    before = server.http.layout()
    outcome = await server.automate()
    assert not outcome.failed and outcome.stopped is None
    assert server.can_play() == OPEN
    sam = server.guild.get_member(SAM)
    for number in (STUDY, AFK):  # not even an Activity that was added to the server
        assert not server.guild.get_channel(number).permissions_for(sam).use_embedded_activities  # type: ignore[union-attr, arg-type]

    # Nothing else is different: not for the Muted role, not for who may speak or connect, not in text channels and stages.
    after = server.http.layout()
    assert apart_from_activities(after) == apart_from_activities(before)
    assert {number for number in before if before[number] != after[number]} == OPEN | {STUDY, AFK, CHATS, DUOS, CUSTOM}
    # The two are closed before their category opens, because a room may be following it until then.
    calls = server.http.calls
    assert max(calls.index(f"PATCH {STUDY}"), calls.index(f"PATCH {AFK}")) < calls.index(f"PATCH {CHATS}")
    for number in (DUO_1, DUO_2, HUB):  # they followed their category, and still do
        assert server.guild.get_channel(number).permissions_synced  # type: ignore[union-attr]

    assert await server.plan() == {}
    server.http.calls.clear()
    assert (await server.automate()).done == [] and not server.http.calls


@pytest.mark.asyncio
async def test_undo_puts_everything_back(server: Server) -> None:
    before = server.http.layout()
    await server.automate()
    await server.make(200, VOICE, CHATS)
    outcome = await server.undo()
    assert not outcome.failed and not outcome.notes
    after = server.http.layout()
    assert {number: rules for number, rules in after.items() if number != 200} == before
    assert not is_on(server.bot, GUILD)
    await server.make(201, VOICE, CHATS)
    assert 201 not in server.can_play()


@pytest.mark.asyncio
async def test_a_room_that_closes_during_the_run_is_no_failure(server: Server) -> None:
    ctx = await server.context()
    ctx.run_id = await server.bot.db.start_automation_run(GUILD, JOB.id, OWNER)
    steps = build(CONFIG, server.guild)
    del server.http.channels[SAMS_ROOM]  # Sam leaves, and nobody has told the run
    outcome = await run_steps(ctx, steps)
    assert not outcome.failed and f"PATCH {SAMS_ROOM}" in server.http.calls
    await ctx.refresh()
    assert all(plan.state == "done" for _step, plan in await plan_job(ctx, steps))
    assert server.can_play() - {SAMS_ROOM} == OPEN - {SAMS_ROOM}


# ---------------------------------------------------------------------------
# Voice chats made later
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_new_voice_chat_is_opened_by_itself(server: Server) -> None:
    await server.make(200, VOICE, CHATS)
    assert 200 not in server.can_play()  # the owner has not run /automate yet

    await server.automate()
    await server.make(201, VOICE, CHATS)
    await server.make(202, VOICE, None)
    await server.make(203, VOICE, EVENTS, rule(MUTED, deny=bits("view_channel")), rule(GUILD, deny=bits("speak")))
    assert {200, 201, 202, 203} <= server.can_play()
    assert not server.guild.get_channel(203).permissions_for(server.guild.get_member(SAM)).speak  # type: ignore[union-attr, arg-type]

    server.http.calls.clear()
    await server.make(204, TEXT, EVENTS)
    await server.make(205, STAGE, EVENTS)
    await server.make(206, VOICE, DUOS)  # has it from its category
    await server.make(207, VOICE, CUSTOM)  # Join to Create looks after this one
    await server.make(208, VOICE, CHATS, rule(GUILD, deny=ACTIVITIES))  # switched off on purpose
    await server.make(209, VOICE, CHATS, rule(GUILD, ACTIVITIES, EXTERNAL))
    assert not server.http.calls
    assert server.can_play() & set(range(204, 210)) == {206, 207}

    server.bot.config = replace(CONFIG, create_room_category_id=None)
    await server.make(210, VOICE, None)
    assert 210 in server.can_play()


@pytest.mark.asyncio
async def test_voice_chats_made_while_the_bot_was_off_are_opened_when_it_starts(server: Server) -> None:
    await server.automate()
    for number, rules in ((300, ()), (301, (rule(GUILD, deny=ACTIVITIES),))):
        server.http.state.parse_channel_create(server.http.add(number, "new", VOICE, CHATS, *rules))
    server.http.calls.clear()
    await server.cog.on_ready()
    assert server.http.calls == [f"set 300 {GUILD}"]
    assert server.can_play() == OPEN | {300}  # Study Room and AFK stay closed as well


@pytest.mark.asyncio
async def test_the_exceptions_stay_closed_even_if_they_are_made_again(server: Server) -> None:
    await server.automate()
    for number in (STUDY, AFK):
        server.http.channels[number]["permission_overwrites"] = []
        server.http.state.parse_channel_update(server.http.channels[number])
    await server.cog.on_ready()
    assert server.can_play() == OPEN


@pytest.mark.asyncio
async def test_a_refusal_is_noted_and_does_not_stop_the_others(server: Server, caplog: pytest.LogCaptureFixture) -> None:
    await server.automate()
    for number in (300, 301):
        server.http.state.parse_channel_create(server.http.add(number, f"new {number}", VOICE, CHATS))
    server.http.calls.clear()
    server.http.error = refusal(discord.Forbidden, 403)
    await server.cog.on_ready()
    assert len(server.http.calls) == 2 and "Could not allow Activities in new 300 (300)" in caplog.text


@pytest.mark.parametrize(("activities", "external", "changed"), [
    (None, None, True), (True, None, True), (None, True, True), (True, True, False),
    (False, None, False), (None, False, False), (False, True, False),
])
def test_a_red_cross_is_never_turned_over(activities: bool | None, external: bool | None, changed: bool) -> None:
    everyone = discord.PermissionOverwrite(use_embedded_activities=activities, use_external_apps=external, connect=False)
    assert allow_activities(everyone) is changed
    expected = (True, True) if changed else (activities, external)
    assert (everyone.use_embedded_activities, everyone.use_external_apps) == expected and everyone.connect is False


# ---------------------------------------------------------------------------
# Join to Create
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("locked", [False, True])
async def test_a_room_from_join_to_create_has_activities_from_the_start(server: Server, locked: bool) -> None:
    rooms = PersonalRoomsCog(server.bot)  # type: ignore[arg-type]
    room = await server.make(400, VOICE, CUSTOM)
    await rooms._apply_settings(server.guild, room, SAM, {"locked": locked})
    assert 400 not in server.can_play()  # /automate has not run

    await server.automate()
    # Even if somebody has taken the permission away from the category since.
    server.http.channels[CUSTOM]["permission_overwrites"] = []
    server.http.state.parse_channel_update(server.http.channels[CUSTOM])
    server.http.calls.clear()
    room = await server.make(401, VOICE, CUSTOM)
    assert not server.http.calls  # two parts of the bot would otherwise write the same setting at once
    await rooms._apply_settings(server.guild, room, SAM, {"locked": locked})
    everyone = server.guild.get_channel(401).overwrites_for(server.guild.default_role)  # type: ignore[union-attr]
    assert everyone.use_embedded_activities and everyone.use_external_apps
    assert everyone.connect is (False if locked else None)
    assert 401 in server.can_play()
