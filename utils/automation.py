"""The engine behind /automate: plan, apply, check and undo server changes.

A job is a list of steps. Every step can answer three questions about the live
server: what would I change, is it already done, and how do I put it back.

* **Planning never changes anything.** It compares what a step wants with what
  Discord reports right now, so running a finished job again plans nothing.
* **A change is written down before it is made.** If the bot is stopped half
  way, the record still says what was about to happen, and Undo still works.
* **Undo only reverses what is still as the job left it.** If somebody renamed
  a channel by hand afterwards, their change is kept and reported.

Channels are read and written in Discord's own format rather than through the
library's objects. The library only knows the permissions that existed when it
was released and silently drops the rest, which would corrupt an undo.
"""

from __future__ import annotations

import asyncio
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterable

import discord
from discord.http import Route

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.automation")

ROLE, MEMBER = 0, 1
STEP_TIMEOUT_SECONDS = 90
# Give up after this many steps in a row that Discord did not answer. Working
# through seventy steps while it is down would take half an hour.
MAX_UNANSWERED = 3

CHANNEL_KINDS = {
    "text": discord.ChannelType.text,
    "voice": discord.ChannelType.voice,
    "category": discord.ChannelType.category,
    "announcement": discord.ChannelType.news,
    "stage": discord.ChannelType.stage_voice,
    "forum": discord.ChannelType.forum,
}


# ---------------------------------------------------------------------------
# Permissions
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Overwrite:
    """One role's or member's permission changes on a channel, as raw numbers."""

    kind: int = ROLE
    allow: int = 0
    deny: int = 0


Overwrites = dict[int, Overwrite]


def bits(names: str) -> int:
    """Turn ``"view_channel send_messages"`` into Discord's number for it."""
    return discord.Permissions(**{name: True for name in names.split()}).value


def allow_deny(allow: str = "", deny: str = "", *, kind: int = ROLE) -> Overwrite:
    return Overwrite(kind, bits(allow), bits(deny))


# The library's names for these differ from what Discord shows in its settings.
_SHOWN_AS = {
    "read_messages": "view channel",
    "manage_guild": "manage server",
    "moderate_members": "time out members",
    "external_emojis": "use external emojis",
    "external_stickers": "use external stickers",
    "stream": "video",
    "use_embedded_activities": "use activities",
}


def permission_names(value: int) -> list[str]:
    known = [_SHOWN_AS.get(name, name.replace("_", " ")) for name, on in discord.Permissions(value) if on]
    unknown = value & ~discord.Permissions.all().value
    if unknown:
        known.append(f"unknown ({unknown})")
    return known


def read_overwrites(raw: dict[str, Any]) -> Overwrites:
    return {
        int(item["id"]): Overwrite(int(item["type"]), int(item["allow"]), int(item["deny"]))
        for item in raw.get("permission_overwrites") or []
    }


def write_overwrites(overwrites: Overwrites) -> list[dict[str, Any]]:
    return [
        {"id": str(target), "type": ow.kind, "allow": str(ow.allow), "deny": str(ow.deny)}
        for target, ow in overwrites.items()
    ]


def _meaningful(overwrites: Overwrites) -> Overwrites:
    """Without entries that allow and deny nothing, which change nothing."""
    return {target: ow for target, ow in overwrites.items() if ow.allow or ow.deny}


OverwriteRule = Callable[[Overwrites], Overwrites]


def exactly(wanted: Overwrites) -> OverwriteRule:
    """Replace the whole list. Anyone not named loses their special access."""
    return lambda _current: dict(wanted)


@dataclass(frozen=True, slots=True)
class Change:
    """An adjustment to one role on a channel, leaving its other settings alone."""

    allow: int = 0
    deny: int = 0
    clear: int = 0
    remove: bool = False


def adjusting(changes: dict[int, Change]) -> OverwriteRule:
    """Change only what is named and keep everything else as it is."""

    def apply(current: Overwrites) -> Overwrites:
        result = dict(current)
        for target, change in changes.items():
            if change.remove:
                result.pop(target, None)
                continue
            base = result.get(target, Overwrite())
            result[target] = Overwrite(
                base.kind,
                (base.allow | change.allow) & ~change.deny & ~change.clear,
                (base.deny | change.deny) & ~change.allow & ~change.clear,
            )
        return result

    return apply


def same_name(left: str, right: str) -> bool:
    """Compare names the way a person would.

    Many emoji have an invisible "show me in colour" character after them, and
    Discord does not always keep it. Comparing it would make a finished rename
    look unfinished for ever.
    """
    return left.replace("\ufe0f", "") == right.replace("\ufe0f", "")


# ---------------------------------------------------------------------------
# Talking to Discord
# ---------------------------------------------------------------------------


class Rest:
    """The few Discord requests a job needs, in and out in Discord's own format."""

    def __init__(self, bot: DebateBot, guild_id: int, reason: str) -> None:
        self._http = bot.http
        self._guild_id = guild_id
        self._reason = reason

    async def _call(
        self, method: str, path: str, payload: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None, **ids: Any,
    ) -> Any:
        kwargs: dict[str, Any] = {}
        if payload is not None:
            kwargs["json"] = payload
        if params is not None:
            kwargs["params"] = params
        if method != "GET":
            kwargs["reason"] = self._reason
        return await self._http.request(Route(method, path, **ids), **kwargs)

    async def channels(self) -> dict[int, dict[str, Any]]:
        rows = await self._call("GET", "/guilds/{guild_id}/channels", guild_id=self._guild_id)
        return {int(row["id"]): row for row in rows}

    async def roles(self) -> dict[int, dict[str, Any]]:
        rows = await self._call("GET", "/guilds/{guild_id}/roles", guild_id=self._guild_id)
        return {int(row["id"]): row for row in rows}

    async def create_channel(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._call("POST", "/guilds/{guild_id}/channels", payload, guild_id=self._guild_id)

    async def edit_channel(self, channel_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._call("PATCH", "/channels/{channel_id}", payload, channel_id=channel_id)

    async def delete_channel(self, channel_id: int) -> None:
        await self._call("DELETE", "/channels/{channel_id}", channel_id=channel_id)

    async def edit_role(self, role_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._call(
            "PATCH", "/guilds/{guild_id}/roles/{role_id}", payload,
            guild_id=self._guild_id, role_id=role_id,
        )

    async def messages(self, channel_id: int, limit: int = 100) -> list[dict[str, Any]]:
        """The latest messages, oldest first."""
        rows = await self._call(
            "GET", "/channels/{channel_id}/messages", params={"limit": limit}, channel_id=channel_id
        )
        return sorted(rows, key=lambda row: int(row["id"]))

    async def message(self, channel_id: int, message_id: int) -> dict[str, Any]:
        return await self._call(
            "GET", "/channels/{channel_id}/messages/{message_id}",
            channel_id=channel_id, message_id=message_id,
        )

    async def edit_message(self, channel_id: int, message_id: int, content: str) -> dict[str, Any]:
        return await self._call(
            "PATCH", "/channels/{channel_id}/messages/{message_id}",
            {"content": content, "allowed_mentions": {"parse": []}},
            channel_id=channel_id, message_id=message_id,
        )


# ---------------------------------------------------------------------------
# Context
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Context:
    """Everything a step may look at while planning or applying."""

    bot: DebateBot
    guild: discord.Guild
    job_id: str
    rest: Rest
    channels: dict[int, dict[str, Any]] = field(default_factory=dict)
    roles: dict[int, dict[str, Any]] = field(default_factory=dict)
    run_id: int | None = None
    # Keys an earlier step in this same job is going to create.
    coming: set[str] = field(default_factory=set)
    # Changes from earlier runs whose outcome was never confirmed.
    unfinished: dict[str, dict[str, Any]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    async def refresh(self) -> None:
        self.channels, self.roles = await asyncio.gather(self.rest.channels(), self.rest.roles())
        self.unfinished = {
            str(row["undo"]["key"]): row
            for row in await self.bot.db.list_automation_steps(self.guild.id, self.job_id)
            if row["undo"].get("op") == "delete_channel" and row["undo"].get("channel_id") is None
        }

    def find(self, reference: int | str | None) -> int | None:
        """A channel ID from an ID or a registry key, if that channel exists."""
        if reference is None:
            return None
        channel_id = (
            self.bot.registry.id(self.guild.id, reference) if isinstance(reference, str) else reference
        )
        return channel_id if channel_id in self.channels else None

    def name_of(self, target: int) -> str:
        if target == self.guild.id:
            return "Everyone"
        if target in self.roles:
            return str(self.roles[target]["name"])
        member = self.guild.get_member(target)
        return str(member) if member is not None else f"member {target}"

    def known_targets(self, overwrites: Overwrites) -> Overwrites:
        """Leave out roles that no longer exist; Discord rejects the whole list otherwise."""
        return {
            target: ow
            for target, ow in overwrites.items()
            if ow.kind == MEMBER or target in self.roles
        }

    async def record(self, label: str, undo: dict[str, Any]) -> int:
        assert self.run_id is not None, "a change was attempted outside a run"
        return await self.bot.db.add_automation_step(self.run_id, label, undo)


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------


class Blocked(Exception):
    """A step that cannot be done, with a reason a person can act on."""


def _missing(what: str, object_id: int | None) -> str:
    if object_id is None:
        return f"the ID of this {what} is missing from the settings"
    return f"this {what} is not on the server any more"


@dataclass(frozen=True, slots=True)
class Plan:
    state: str  # "todo", "done" or "blocked"
    line: str
    details: tuple[str, ...] = ()


class Step(ABC):
    """One change. ``section`` is the heading it is listed under."""

    section: str
    timeout: float = STEP_TIMEOUT_SECONDS

    @property
    def creates(self) -> str | None:
        """The registry key this step will fill in, if it makes something."""
        return None

    @abstractmethod
    async def plan(self, ctx: Context) -> Plan: ...

    @abstractmethod
    async def apply(self, ctx: Context) -> None: ...


@dataclass(slots=True)
class CreateChannel(Step):
    section: str
    key: str
    kind: str
    name: str
    about: str
    overwrites: Overwrites
    category: int | str | None = None
    topic: str | None = None
    user_limit: int | None = None
    position: int | None = None
    # Place it directly below this channel.
    after: int | None = None

    @property
    def creates(self) -> str | None:
        return self.key

    def _registered(self, ctx: Context) -> int | None:
        return ctx.find(self.key)

    def _look_alike(self, ctx: Context) -> int | None:
        """An unregistered channel that is plainly this one.

        Happens when a run was cut off between Discord making the channel and
        the bot writing its ID down. Making a second one would be worse.
        """
        parent = ctx.find(self.category)
        if self.category is not None and parent is None:
            return None
        wanted = CHANNEL_KINDS[self.kind].value
        for channel_id, raw in ctx.channels.items():
            if (
                int(raw["type"]) == wanted
                and same_name(str(raw["name"]), self.name)
                and (int(raw["parent_id"]) if raw.get("parent_id") else None) == parent
            ):
                return channel_id
        return None

    async def plan(self, ctx: Context) -> Plan:
        line = f"{self.name}: {self.about}"
        if self._registered(ctx) is not None:
            return Plan("done", line)
        if self._look_alike(ctx) is not None:
            return Plan("todo", f"{line} (already there, so the bot will use it)")
        if (
            self.category is not None
            and ctx.find(self.category) is None
            and self.category not in ctx.coming
        ):
            return Plan("blocked", line, ("the category it belongs in does not exist",))
        details = [f"type: {self.kind}"]
        if self.user_limit:
            details.append(f"limit: {self.user_limit} people")
        details.extend(describe_overwrites(ctx, {}, ctx.known_targets(self.overwrites)))
        return Plan("todo", line, tuple(details))

    async def apply(self, ctx: Context) -> None:
        found = self._look_alike(ctx)
        if found is not None:
            pending = ctx.unfinished.get(self.key)
            if pending is not None:
                # This bot made it in a run that was cut off, so Undo owns it.
                await ctx.bot.db.update_automation_step(
                    int(pending["id"]), {**pending["undo"], "channel_id": found}
                )
            else:
                # Somebody else made it. Undo forgets it but must not delete it.
                await ctx.record(
                    f"Use the existing {self.name}",
                    {"op": "forget", "key": self.key, "object_id": found},
                )
            await ctx.bot.registry.set(ctx.guild.id, self.key, found)
            return

        payload: dict[str, Any] = {
            "name": self.name,
            "type": CHANNEL_KINDS[self.kind].value,
            "permission_overwrites": write_overwrites(ctx.known_targets(self.overwrites)),
        }
        if self.category is not None:
            parent = ctx.find(self.category)
            if parent is None:
                raise Blocked("the category it belongs in does not exist")
            payload["parent_id"] = str(parent)
        if self.topic:
            payload["topic"] = self.topic
        if self.user_limit:
            payload["user_limit"] = self.user_limit
        position = self.position
        if position is None and self.after in ctx.channels:
            # Channels sharing a position are ordered by age, so the same
            # number puts a new channel directly below the older one.
            position = int(ctx.channels[self.after].get("position") or 0)
        if position is not None:
            payload["position"] = position

        undo: dict[str, Any] = {
            "op": "delete_channel", "key": self.key, "name": self.name, "channel_id": None,
        }
        step_id = await ctx.record(f"Create {self.name}", undo)
        try:
            created = await ctx.rest.create_channel(payload)
        except discord.HTTPException as exc:
            await _drop_if_refused(ctx, step_id, exc)
            raise
        channel_id = int(created["id"])
        ctx.channels[channel_id] = created
        await ctx.bot.db.update_automation_step(step_id, {**undo, "channel_id": channel_id})
        await ctx.bot.registry.set(ctx.guild.id, self.key, channel_id)


@dataclass(slots=True)
class EditChannel(Step):
    section: str
    # A number, or the key of a channel that the bot created
    channel_id: int | str | None
    about: str
    name: str | None = None
    category: int | str | None = None
    topic: str | None = None
    position: int | None = None
    overwrites: OverwriteRule | None = None
    # Also remember the channel under this key, so the logs can find it.
    register_as: str | None = None

    @property
    def creates(self) -> str | None:
        return self.register_as

    def _wanted(self, ctx: Context, raw: dict[str, Any]) -> dict[str, Any]:
        """Only the settings that differ from what is there now."""
        changes: dict[str, Any] = {}
        if self.name is not None and not same_name(str(raw.get("name") or ""), self.name):
            changes["name"] = self.name
        if self.topic is not None and (raw.get("topic") or "") != self.topic:
            changes["topic"] = self.topic
        if self.category is not None:
            parent = ctx.find(self.category)
            current = int(raw["parent_id"]) if raw.get("parent_id") else None
            if parent is None or parent != current:
                changes["parent_id"] = parent
                if self.position is not None:
                    changes["position"] = self.position
        if self.overwrites is not None:
            before = read_overwrites(raw)
            after = ctx.known_targets(self.overwrites(before))
            if _meaningful(after) != _meaningful(before):
                changes["permission_overwrites"] = after
        return changes

    async def plan(self, ctx: Context) -> Plan:
        number = ctx.find(self.channel_id)
        raw = ctx.channels.get(number or 0)
        if raw is None:
            return Plan("blocked", self.about, (_missing("channel", self.channel_id),))
        changes = self._wanted(ctx, raw)
        needs_key = (
            self.register_as is not None and ctx.bot.registry.id(ctx.guild.id, self.register_as) != number
        )
        old = str(raw.get("name") or "")
        line = f"{old} → {self.name}" if "name" in changes else old
        line = f"{line}: {self.about}"
        if not changes and not needs_key:
            return Plan("done", line)
        if "parent_id" in changes and changes["parent_id"] is None and self.category not in ctx.coming:
            return Plan("blocked", line, ("the category it should move to does not exist",))
        details: list[str] = []
        if "topic" in changes:
            details.append(f"description: {self.topic}")
        if "permission_overwrites" in changes:
            details.extend(
                describe_overwrites(ctx, read_overwrites(raw), changes["permission_overwrites"])
            )
        return Plan("todo", line, tuple(details))

    async def apply(self, ctx: Context) -> None:
        number = ctx.find(self.channel_id)
        raw = ctx.channels.get(number or 0)
        if raw is None or number is None:
            raise Blocked(_missing("channel", self.channel_id))
        changes = self._wanted(ctx, raw)
        if changes.get("parent_id", 0) is None:
            raise Blocked("the category it should move to does not exist")
        if changes:
            await edit_channel(ctx, number, changes, label=f"Edit {raw.get('name')}")
        if self.register_as is not None:
            if ctx.bot.registry.id(ctx.guild.id, self.register_as) != number:
                await ctx.record(
                    f"Remember {self.name or raw.get('name')}",
                    {"op": "forget", "key": self.register_as, "object_id": number},
                )
                await ctx.bot.registry.set(ctx.guild.id, self.register_as, number)


async def edit_channel(ctx: Context, channel_id: int, changes: dict[str, Any], *, label: str) -> None:
    """Apply changes to one channel, recording how to put each of them back."""
    raw = ctx.channels[channel_id]
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    payload: dict[str, Any] = {}
    for key, value in changes.items():
        if key == "permission_overwrites":
            old, new = read_overwrites(raw), value
            touched = [t for t in {**old, **new} if old.get(t) != new.get(t)]
            before["overwrites"] = {str(t): _pack(old.get(t)) for t in touched}
            after["overwrites"] = {str(t): _pack(new.get(t)) for t in touched}
            payload[key] = write_overwrites(new)
        elif key == "parent_id":
            before[key], after[key] = raw.get(key), str(value)
            payload[key] = str(value)
        else:
            before[key], after[key] = raw.get(key), value
            payload[key] = value
    if "parent_id" in changes and "position" not in before:
        before["position"] = raw.get("position")
    step_id = await ctx.record(
        label,
        {
            "op": "edit_channel", "channel_id": channel_id, "name": raw.get("name"),
            "before": before, "after": after,
        },
    )
    try:
        updated = await ctx.rest.edit_channel(channel_id, payload)
    except discord.HTTPException as exc:
        await _drop_if_refused(ctx, step_id, exc)
        raise
    ctx.channels[channel_id] = {**raw, **updated}


async def _drop_if_refused(ctx: Context, step_id: int, exc: discord.HTTPException) -> None:
    """Forget a recorded change that Discord definitely did not make.

    A 4xx answer is a clear no. After a 5xx the change may or may not have gone
    through, so its record stays; undoing something that never happened is
    harmless, while losing the record of something that did is not.
    """
    if exc.status < 500:
        await ctx.bot.db.delete_automation_step(step_id)


@dataclass(slots=True)
class RenameRole(Step):
    section: str
    role_id: int | None
    name: str
    about: str

    async def plan(self, ctx: Context) -> Plan:
        raw = ctx.roles.get(self.role_id or 0)
        if raw is None:
            return Plan("blocked", self.about, (_missing("role", self.role_id),))
        line = f"{raw['name']} → {self.name}: {self.about}"
        return Plan("done" if raw["name"] == self.name else "todo", line)

    async def apply(self, ctx: Context) -> None:
        raw = ctx.roles.get(self.role_id or 0)
        if raw is None:
            raise Blocked(_missing("role", self.role_id))
        assert self.role_id is not None
        step_id = await ctx.record(
            f"Rename role {raw['name']}",
            {"op": "edit_role", "role_id": self.role_id, "before": raw["name"], "after": self.name},
        )
        try:
            updated = await ctx.rest.edit_role(self.role_id, {"name": self.name})
        except discord.HTTPException as exc:
            await _drop_if_refused(ctx, step_id, exc)
            raise
        ctx.roles[self.role_id] = {**raw, **updated}


def _pack(overwrite: Overwrite | None) -> list[Any] | None:
    # Text, not numbers: some JSON readers round integers this large.
    return None if overwrite is None else [overwrite.kind, str(overwrite.allow), str(overwrite.deny)]


def _unpack(value: list[Any] | None) -> Overwrite | None:
    return None if value is None else Overwrite(int(value[0]), int(value[1]), int(value[2]))


def _effect(overwrite: Overwrite | None) -> tuple[int, int]:
    """What an entry does. A missing entry and an empty one do the same: nothing."""
    return (0, 0) if overwrite is None else (overwrite.allow, overwrite.deny)


def describe_overwrites(ctx: Context, before: Overwrites, after: Overwrites) -> list[str]:
    """Permission differences in words, grouping roles that change the same way."""
    grouped: dict[tuple[str, ...], list[str]] = {}
    for target in {**before, **after}:
        old, new = before.get(target, Overwrite()), after.get(target, Overwrite())
        if old == new:
            continue
        parts = []
        if new.allow & ~old.allow:
            parts.append("can now: " + ", ".join(permission_names(new.allow & ~old.allow)))
        if new.deny & ~old.deny:
            parts.append("blocked from: " + ", ".join(permission_names(new.deny & ~old.deny)))
        dropped = (old.allow & ~new.allow) & ~new.deny
        if dropped:
            parts.append("no longer given here: " + ", ".join(permission_names(dropped)))
        lifted = (old.deny & ~new.deny) & ~new.allow
        if lifted:
            parts.append("no longer blocked from: " + ", ".join(permission_names(lifted)))
        grouped.setdefault(tuple(parts), []).append(ctx.name_of(target))
    return [f"{', '.join(names)}: {'; '.join(parts)}" for parts, names in grouped.items()]


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Job:
    """A set of changes the owner asked for, run once with /automate."""

    id: str
    title: str
    summary: str
    build: Callable[[Any, discord.Guild], list[Step]]


@dataclass(slots=True)
class Outcome:
    done: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    # Why the rest was not tried, when the whole thing was cut short.
    stopped: str | None = None


Progress = Callable[[int, int, str], Awaitable[None]]


async def plan_job(ctx: Context, steps: Iterable[Step]) -> list[tuple[Step, Plan]]:
    """What each step would do right now. Reads only."""
    ctx.coming = set()
    planned: list[tuple[Step, Plan]] = []
    for step in steps:
        plan = await step.plan(ctx)
        planned.append((step, plan))
        if plan.state == "todo" and step.creates:
            ctx.coming.add(step.creates)
    return planned


async def run_steps(
    ctx: Context, steps: list[Step], progress: Progress | None = None
) -> Outcome:
    """Apply every step that still has something to do.

    One failure never stops the rest. The job is safe to run again, and a
    second run picks up exactly what is missing.
    """
    outcome = Outcome()
    ctx.coming = set()
    unanswered = 0
    for index, step in enumerate(steps, start=1):
        plan = await step.plan(ctx)
        if plan.state == "done":
            continue
        if progress is not None:
            await progress(index, len(steps), plan.line)
        if plan.state == "blocked":
            outcome.failed.append((plan.line, "; ".join(plan.details) or "not possible right now"))
            continue
        try:
            await asyncio.wait_for(step.apply(ctx), timeout=step.timeout)
        except Exception as exc:
            if not isinstance(exc, (Blocked, discord.HTTPException, asyncio.TimeoutError)):
                log.exception("An /automate step failed: %s", plan.line)
            outcome.failed.append((plan.line, explain(exc)))
            unanswered = unanswered + 1 if _no_answer(exc) else 0
            if unanswered >= MAX_UNANSWERED:
                outcome.stopped = "Discord is not answering, so the bot stopped there. Try again later."
                break
        else:
            outcome.done.append(plan.line)
            unanswered = 0
    outcome.notes.extend(ctx.notes)
    return outcome


def _no_answer(exc: BaseException) -> bool:
    return isinstance(exc, (discord.DiscordServerError, asyncio.TimeoutError, OSError))


def explain(exc: BaseException) -> str:
    """Why a step failed, for somebody who does not read stack traces."""
    if isinstance(exc, Blocked):
        return str(exc)
    if isinstance(exc, asyncio.TimeoutError):
        return "Discord made the bot wait too long; try again in about 10 minutes"
    if isinstance(exc, discord.Forbidden):
        return "Discord refused: the bot is missing a permission for this"
    if isinstance(exc, discord.NotFound):
        return "it no longer exists on the server"
    if _no_answer(exc):
        return "Discord did not answer properly"
    if isinstance(exc, discord.HTTPException):
        text = (exc.text or "").strip().replace("\n", " ")
        return f"Discord refused: {text[:200] or exc.status}"
    return f"unexpected problem ({type(exc).__name__}); the details are in the bot's log"


# ---------------------------------------------------------------------------
# Undo
# ---------------------------------------------------------------------------

UndoHandler = Callable[[Context, dict[str, Any]], Awaitable["str | None"]]
UNDO: dict[str, UndoHandler] = {}


def undoes(op: str) -> Callable[[UndoHandler], UndoHandler]:
    """Register how to reverse one kind of change.

    A handler returns None when the change was reversed, or a sentence saying
    what was left alone and why.
    """

    def register(handler: UndoHandler) -> UndoHandler:
        UNDO[op] = handler
        return handler

    return register


async def undo_steps(
    ctx: Context, rows: list[dict[str, Any]], progress: Progress | None = None
) -> Outcome:
    """Reverse recorded changes, newest first. Whatever fails can be retried."""
    outcome = Outcome()
    unanswered = 0
    for index, row in enumerate(rows, start=1):
        if progress is not None:
            await progress(index, len(rows), str(row["label"]))
        handler = UNDO.get(str(row["undo"].get("op")))
        try:
            if handler is None:
                raise Blocked("this version of the bot does not know how to undo it")
            note = await asyncio.wait_for(handler(ctx, row["undo"]), timeout=STEP_TIMEOUT_SECONDS)
        except Exception as exc:
            if not isinstance(exc, (Blocked, discord.HTTPException, asyncio.TimeoutError)):
                log.exception("Could not undo %s", row["label"])
            outcome.failed.append((str(row["label"]), explain(exc)))
            unanswered = unanswered + 1 if _no_answer(exc) else 0
            if unanswered >= MAX_UNANSWERED:
                outcome.stopped = "Discord is not answering, so the bot stopped there. Try again later."
                break
            continue
        unanswered = 0
        await ctx.bot.db.mark_automation_step_undone(int(row["id"]))
        outcome.done.append(str(row["label"]))
        if note:
            outcome.notes.append(note)
    return outcome


@undoes("delete_channel")
async def _undo_create(ctx: Context, undo: dict[str, Any]) -> str | None:
    channel_id = undo.get("channel_id")
    key = str(undo["key"])
    if channel_id is None:
        # The run stopped before Discord confirmed the channel. If it exists,
        # the registry or a later run will have found it; otherwise nothing
        # was made and nothing needs deleting.
        channel_id = ctx.bot.registry.id(ctx.guild.id, key)
    if channel_id is not None and int(channel_id) in ctx.channels:
        try:
            await ctx.rest.delete_channel(int(channel_id))
        except discord.NotFound:
            pass
        ctx.channels.pop(int(channel_id), None)
    if channel_id is not None and ctx.bot.registry.id(ctx.guild.id, key) == int(channel_id):
        await ctx.bot.registry.remove(ctx.guild.id, key)
    return None


@undoes("forget")
async def _undo_register(ctx: Context, undo: dict[str, Any]) -> str | None:
    if ctx.bot.registry.id(ctx.guild.id, str(undo["key"])) == int(undo["object_id"]):
        await ctx.bot.registry.remove(ctx.guild.id, str(undo["key"]))
    return None


@undoes("edit_channel")
async def _undo_edit(ctx: Context, undo: dict[str, Any]) -> str | None:
    channel_id = int(undo["channel_id"])
    raw = ctx.channels.get(channel_id)
    if raw is None:
        return f"{undo.get('name')} was deleted since, so there was nothing to put back."
    before, after = undo["before"], undo["after"]
    payload: dict[str, Any] = {}
    kept: list[str] = []

    for key, label in (("name", "name"), ("topic", "description"), ("parent_id", "category")):
        if key not in after:
            continue
        current = raw.get(key)
        if key == "name":
            as_left = same_name(str(current or ""), str(after[key]))
        else:
            as_left = (current or None) == (after[key] or None)
        if as_left:
            payload[key] = before[key]
            if key == "parent_id" and before.get("position") is not None:
                payload["position"] = before["position"]
        elif (current or None) != (before[key] or None):
            kept.append(label)

    if after.get("overwrites"):
        current_ow = read_overwrites(raw)
        restored = dict(current_ow)
        untouched = False
        for target, packed in after["overwrites"].items():
            role = int(target)
            original = _unpack(before["overwrites"][target])
            now = _effect(current_ow.get(role))
            if now == _effect(_unpack(packed)):
                if original is None:
                    restored.pop(role, None)
                else:
                    restored[role] = original
            elif now != _effect(original):
                untouched = True
        restored = ctx.known_targets(restored)
        if restored != current_ow:
            payload["permission_overwrites"] = write_overwrites(restored)
        if untouched:
            kept.append("some permissions")

    if payload:
        updated = await ctx.rest.edit_channel(channel_id, payload)
        ctx.channels[channel_id] = {**raw, **updated}
    if kept:
        return (
            f"{raw.get('name')}: {', '.join(kept)} left alone, because somebody changed it "
            "after /automate ran."
        )
    return None


@undoes("restore_messages")
async def _undo_messages(ctx: Context, undo: dict[str, Any]) -> str | None:
    channel_id = int(undo["channel_id"])
    kept = 0
    for item in undo["messages"]:
        try:
            current = await ctx.rest.message(channel_id, int(item["id"]))
        except discord.NotFound:
            kept += 1
            continue
        if current["content"] == item["after"]:
            await ctx.rest.edit_message(channel_id, int(item["id"]), item["before"])
        elif current["content"] != item["before"]:
            kept += 1
    if kept:
        return f"{kept} message(s) in {undo['name']} were left alone, because they changed since."
    return None


@undoes("edit_role")
async def _undo_role(ctx: Context, undo: dict[str, Any]) -> str | None:
    raw = ctx.roles.get(int(undo["role_id"]))
    if raw is None:
        return f"The role {undo['before']} was deleted since."
    if raw["name"] == undo["after"]:
        updated = await ctx.rest.edit_role(int(undo["role_id"]), {"name": undo["before"]})
        ctx.roles[int(undo["role_id"])] = {**raw, **updated}
        return None
    if raw["name"] == undo["before"]:
        return None
    return f"The role {raw['name']} was left alone, because somebody renamed it after /automate ran."
