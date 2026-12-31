"""The /automate job that closes member-milestones and writes down the English-only rule."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest

from automations import newest_job
from automations.english_and_milestones import build
from config import Config
from utils.automation import Context, EditChannel, bits
from utils.registry import ENGLISH_HELP

GUILD, MUTED = 1, 21
MILESTONES, HELP = 30, 31
CONFIG = Config(token="x", member_milestones_channel_id=MILESTONES)


class Registry:
    def __init__(self, ids: dict[str, int]) -> None:
        self.ids = ids

    def id(self, _guild: int, key: str) -> int | None:
        return self.ids.get(key)


def _context(ids: dict[str, int]) -> Context:
    guild = SimpleNamespace(id=GUILD, get_member=lambda _id: None)
    bot = SimpleNamespace(config=CONFIG, registry=Registry(ids))
    rest = SimpleNamespace(edit_channel=AsyncMock(return_value={}))
    ctx = Context(bot=bot, guild=guild, job_id="x", rest=rest)  # type: ignore[arg-type]
    ctx.roles = {GUILD: {"name": "@everyone"}, MUTED: {"name": "Muted"}}
    ctx.channels = {
        MILESTONES: {
            "id": str(MILESTONES), "name": "🎉┊member-milestones", "type": 0, "topic": "Celebrate rank-ups.",
            "permission_overwrites": [
                {"id": str(MUTED), "type": 0, "allow": "0", "deny": str(bits("view_channel send_messages"))},
                {"id": str(GUILD), "type": 0, "allow": str(bits("view_channel read_message_history")), "deny": "0"},
            ],
        },
        HELP: {"id": str(HELP), "name": "🔤┊english-help", "type": 0, "topic": "You can use your own language here.",
               "permission_overwrites": []},
    }
    return ctx


def _steps() -> tuple[EditChannel, EditChannel]:
    first, second, *_ = build(CONFIG, SimpleNamespace(id=GUILD))
    assert isinstance(first, EditChannel) and isinstance(second, EditChannel)
    return first, second


def test_this_is_the_job_that_automate_offers() -> None:
    assert newest_job().build is build


@pytest.mark.asyncio
async def test_nobody_can_write_in_member_milestones_and_nothing_else_changes() -> None:
    ctx = _context({})
    step, _ = _steps()
    plan = await step.plan(ctx)
    assert plan.state == "todo" and any("Everyone" in line for line in plan.details)

    changes = step._wanted(ctx, ctx.channels[MILESTONES])
    assert set(changes) == {"permission_overwrites"}
    after = changes["permission_overwrites"]
    assert after[GUILD].allow == bits("view_channel read_message_history")
    assert discord.Permissions(after[GUILD].deny) == discord.Permissions(send_messages=True)
    assert after[MUTED].deny == bits("view_channel send_messages")


@pytest.mark.asyncio
async def test_the_help_channel_is_found_by_its_key() -> None:
    _, step = _steps()
    assert step.channel_id == ENGLISH_HELP
    ctx = _context({ENGLISH_HELP: HELP})
    plan = await step.plan(ctx)
    assert plan.state == "todo" and plan.line.startswith("🔤┊english-help")
    ctx.channels[HELP]["topic"] = step.topic
    assert (await step.plan(ctx)).state == "done"

    gone = await step.plan(_context({}))
    assert gone.state == "blocked"          # one line in the plan; the other steps still run
