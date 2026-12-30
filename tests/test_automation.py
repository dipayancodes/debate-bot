"""Tests for the engine behind /automate.

It changes a live server, so what matters is what it does NOT do: change
anything while planning, make something twice, lose track of a change when it
is interrupted, or overwrite a person's work when undoing.
"""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace
from typing import Any

import discord
import pytest
import pytest_asyncio

from database import Database
from utils.automation import (
    MAX_UNANSWERED,
    MEMBER,
    Change,
    Context,
    CreateChannel,
    EditChannel,
    Overwrite,
    RenameRole,
    adjusting,
    allow_deny,
    bits,
    exactly,
    permission_names,
    plan_job,
    read_overwrites,
    run_steps,
    same_name,
    undo_steps,
)
from utils.registry import ObjectRegistry

GUILD, MODS, COACH, BOT = 1, 11, 12, 99
STAFF, ROOMS = 100, 101
MOD_LOG, ROOM = 200, 201
NEWER_THAN_THE_LIBRARY = 1 << 60


def _http_error(status: int, text: str = "no") -> discord.HTTPException:
    kind = discord.DiscordServerError if status >= 500 else discord.Forbidden if status == 403 else discord.HTTPException
    return kind(SimpleNamespace(status=status, reason=text), {"message": text, "code": 0})


class FakeRest:
    """Keeps a server in memory, and refuses whatever a test tells it to."""

    def __init__(self) -> None:
        def channel(number: int, kind: int, name: str, parent: int | None, overwrites: list[Any]) -> dict[str, Any]:
            return {
                "id": str(number), "type": kind, "name": name, "topic": None, "position": number,
                "parent_id": str(parent) if parent else None, "permission_overwrites": overwrites,
            }

        def ow(target: int, allow: int = 0, deny: int = 0, kind: int = 0) -> dict[str, Any]:
            return {"id": str(target), "type": kind, "allow": str(allow), "deny": str(deny)}

        self.data = {
            STAFF: channel(STAFF, 4, "Staff", None, []),
            ROOMS: channel(ROOMS, 4, "Rooms", None, []),
            MOD_LOG: channel(MOD_LOG, 0, "📋┊mod-log", STAFF, [
                ow(GUILD, 0, bits("view_channel")), ow(MODS, bits("view_channel")),
                ow(COACH, bits("view_channel") | NEWER_THAN_THE_LIBRARY), ow(555, bits("connect"), 0, 1),
            ]),
            ROOM: channel(ROOM, 2, "🏛️┊Old Room", ROOMS, []),
        }
        self.role_data = {i: {"id": str(i), "name": n} for i, n in ((GUILD, "@everyone"), (MODS, "Mods"), (COACH, "Coach"))}
        self.next_id = 1000
        self.changes: list[str] = []
        self.refuse: list[discord.HTTPException | None] = []

    def _maybe_refuse(self, what: str) -> None:
        self.changes.append(what)
        problem = self.refuse.pop(0) if self.refuse else None
        if problem is not None:
            raise problem

    async def channels(self) -> dict[int, dict[str, Any]]:
        return copy.deepcopy(self.data)

    async def roles(self) -> dict[int, dict[str, Any]]:
        return copy.deepcopy(self.role_data)

    async def create_channel(self, payload: dict[str, Any]) -> dict[str, Any]:
        self._maybe_refuse(f"create {payload['name']}")
        self.next_id += 1
        raw = {"topic": None, "position": 0, "parent_id": None, **payload, "id": str(self.next_id)}
        self.data[self.next_id] = raw
        return copy.deepcopy(raw)

    async def edit_channel(self, channel_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self._maybe_refuse(f"edit {channel_id}")
        self.data[channel_id].update(copy.deepcopy(payload))
        return copy.deepcopy(self.data[channel_id])

    async def delete_channel(self, channel_id: int) -> None:
        self._maybe_refuse(f"delete {channel_id}")
        del self.data[channel_id]

    async def edit_role(self, role_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        self._maybe_refuse(f"role {role_id}")
        self.role_data[role_id].update(payload)
        return copy.deepcopy(self.role_data[role_id])


@pytest_asyncio.fixture
async def server(tmp_path):
    db = Database(tmp_path / "t.db")
    await db.connect()
    rest = FakeRest()
    bot = SimpleNamespace(db=db, registry=ObjectRegistry(db))
    guild = SimpleNamespace(id=GUILD, get_member=lambda _id: None)

    async def context(run: bool = True) -> Context:
        ctx = Context(bot, guild, "job", rest)  # type: ignore[arg-type]
        await ctx.refresh()
        if run:
            ctx.run_id = await db.start_automation_run(GUILD, "job", 5)
        return ctx

    yield SimpleNamespace(db=db, rest=rest, bot=bot, context=context)
    await db.close()


def _job() -> list[Any]:
    reader = allow_deny("view_channel", "send_messages manage_messages")
    return [
        CreateChannel("Logs", "logs", "category", "Logs", "a category", {}),
        EditChannel("Logs", MOD_LOG, "moves", category="logs", position=0, topic="What happened",
                    overwrites=exactly({GUILD: allow_deny(deny="view_channel"), MODS: reader})),
        CreateChannel("Logs", "voice-logs", "text", "🔊┊voice-logs", "voice", {MODS: reader}, category="logs"),
        EditChannel("Rooms", ROOM, "host powers", name="🗳️┊New Room",
                    overwrites=adjusting({COACH: Change(allow=bits("mute_members"))})),
        RenameRole("Rooms", COACH, "Trainer", "clearer"),
    ]


async def _undo(server: Any) -> Any:
    ctx = await server.context(run=False)
    return await undo_steps(ctx, await server.db.list_automation_steps(GUILD, "job"))


@pytest.mark.asyncio
async def test_planning_changes_nothing(server) -> None:
    before = copy.deepcopy(server.rest.data)
    planned = await plan_job(await server.context(run=False), _job())
    assert [plan.state for _, plan in planned] == ["todo"] * 5
    assert server.rest.changes == [] and server.rest.data == before


@pytest.mark.asyncio
async def test_a_finished_job_has_nothing_left_to_do(server) -> None:
    outcome = await run_steps(await server.context(), _job())
    assert len(outcome.done) == 5 and not outcome.failed
    server.rest.changes.clear()
    ctx = await server.context()
    assert {plan.state for _, plan in await plan_job(ctx, _job())} == {"done"}
    assert not (await run_steps(ctx, _job())).done and server.rest.changes == []


@pytest.mark.asyncio
async def test_undo_puts_back_exactly_what_was_there(server) -> None:
    before_channels, before_roles = copy.deepcopy(server.rest.data), copy.deepcopy(server.rest.role_data)
    await run_steps(await server.context(), _job())
    assert server.rest.data != before_channels
    outcome = await _undo(server)
    assert not outcome.failed and not outcome.notes
    assert server.rest.role_data == before_roles
    for channel_id, raw in before_channels.items():
        now = server.rest.data[channel_id]
        assert {**now, "permission_overwrites": None} == {**raw, "permission_overwrites": None}
        # Includes a permission this library version has no name for, and one
        # member's personal access, both of which the job had removed.
        assert read_overwrites(now) == read_overwrites(raw)
    assert set(server.rest.data) == set(before_channels)
    assert server.bot.registry.id(GUILD, "voice-logs") is None


@pytest.mark.asyncio
async def test_undo_keeps_what_somebody_changed_afterwards(server) -> None:
    await run_steps(await server.context(), _job())
    room = server.rest.data[ROOM]
    room["name"] = "My own name"
    room["permission_overwrites"].append({"id": str(MODS), "type": 0, "allow": "8", "deny": "0"})
    outcome = await _undo(server)
    assert room["name"] == "My own name"
    assert read_overwrites(room) == {MODS: Overwrite(0, 8, 0)}  # theirs stays, the job's is gone
    assert len(outcome.notes) == 1 and "name left alone" in outcome.notes[0]


@pytest.mark.asyncio
async def test_a_refused_change_is_reported_and_can_be_retried(server) -> None:
    server.rest.refuse = [None, None, _http_error(403)]
    outcome = await run_steps(await server.context(), _job())
    assert len(outcome.done) == 4
    assert [why for _, why in outcome.failed] == ["Discord refused: the bot is missing a permission for this"]
    # Nothing was made, so nothing may be recorded as made.
    assert not [row for row in await server.db.list_automation_steps(GUILD, "job") if row["undo"].get("key") == "voice-logs"]
    server.rest.changes.clear()
    assert len((await run_steps(await server.context(), _job())).done) == 1
    assert server.rest.changes == ["create 🔊┊voice-logs"]


@pytest.mark.asyncio
async def test_channel_made_just_before_a_crash_is_found_not_made_again(server) -> None:
    ctx = await server.context()
    real = server.rest.create_channel

    async def crash_after_creating(payload: dict[str, Any]) -> dict[str, Any]:
        await real(payload)
        raise asyncio.CancelledError

    server.rest.create_channel = crash_after_creating
    with pytest.raises(asyncio.CancelledError):
        await run_steps(ctx, _job())
    server.rest.create_channel = real

    outcome = await run_steps(await server.context(), _job())
    assert not outcome.failed
    assert [raw["name"] for raw in server.rest.data.values()].count("Logs") == 1
    await _undo(server)
    assert "Logs" not in [raw["name"] for raw in server.rest.data.values()]


@pytest.mark.asyncio
async def test_undo_never_deletes_a_channel_somebody_else_made(server) -> None:
    server.rest.data[300] = {
        "id": "300", "type": 4, "name": "Logs", "topic": None, "position": 9, "parent_id": None,
        "permission_overwrites": [],
    }
    await run_steps(await server.context(), _job())
    assert server.bot.registry.id(GUILD, "logs") == 300
    await _undo(server)
    assert 300 in server.rest.data and server.bot.registry.id(GUILD, "logs") is None


@pytest.mark.asyncio
async def test_it_stops_when_discord_is_down(server) -> None:
    steps = [CreateChannel("Logs", f"c{i}", "text", f"c{i}", "x", {}) for i in range(20)]
    server.rest.refuse = [_http_error(503) for _ in range(20)]
    outcome = await run_steps(await server.context(), steps)
    assert len(outcome.failed) == MAX_UNANSWERED and outcome.stopped
    # A 503 does not say whether the channel was made, so the note stays.
    assert len(await server.db.list_automation_steps(GUILD, "job")) == MAX_UNANSWERED


@pytest.mark.asyncio
async def test_a_step_that_needs_a_missing_category_says_so(server) -> None:
    server.rest.refuse = [_http_error(400)]
    outcome = await run_steps(await server.context(), _job())
    reasons = [why for _, why in outcome.failed]
    assert reasons[1] == "the category it should move to does not exist"
    assert reasons[2] == "the category it belongs in does not exist"
    assert server.rest.data[MOD_LOG]["parent_id"] == str(STAFF)


@pytest.mark.asyncio
async def test_roles_that_no_longer_exist_are_left_out(server) -> None:
    step = CreateChannel("x", "x", "text", "x", "x", {777: allow_deny("speak"), 555: allow_deny("speak", kind=MEMBER)})
    await run_steps(await server.context(), [step])
    created = next(raw for raw in server.rest.data.values() if raw["name"] == "x")
    assert [item["id"] for item in created["permission_overwrites"]] == ["555"]


def test_names_ignore_the_invisible_emoji_character() -> None:
    assert same_name("🗳️┊Room", "🗳┊Room")
    assert not same_name("🗳️┊Room", "🗳️┊Other")


def test_permissions_use_the_words_discord_shows() -> None:
    assert permission_names(bits("view_channel moderate_members")) == ["view channel", "time out members"]
    assert permission_names(NEWER_THAN_THE_LIBRARY) == [f"unknown ({NEWER_THAN_THE_LIBRARY})"]
