"""Tests for editing the posted rules and FAQ, and for holding back the guide."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from automations import JOBS
from cogs.guide import GuideCog
from cogs.panels import EditFaqText, EditRulesText, build_faq_sections, build_rules_sections, paragraph_key, replace_paragraphs
from config import Config
from utils.automation import Blocked

GUIDE = Path(__file__).resolve().parent.parent / "content" / "server_guide.md"


def _guild() -> Any:
    return SimpleNamespace(id=1, channels=[], get_channel=lambda _id: None)


def _context(posts: list[tuple[int, str]]) -> Any:
    channel = SimpleNamespace(id=5, name="📜┊rules", mention="<#5>")
    guild = SimpleNamespace(id=1, channels=[channel], get_channel=lambda _id: None)
    messages = [{"id": str(i), "author": {"id": str(author)}, "content": text} for i, (author, text) in enumerate(posts, 10)]
    return SimpleNamespace(
        bot=SimpleNamespace(config=Config(token="x"), user=SimpleNamespace(id=99)), guild=guild, channels={5: {"name": "📜┊rules"}},
        rest=SimpleNamespace(messages=AsyncMock(return_value=messages), edit_message=AsyncMock()), record=AsyncMock(),
    )


def test_paragraphs_are_recognised_by_rule_number_or_question() -> None:
    assert paragraph_key("**8. Use the Right Channels**\nText") == "rule 8"
    assert paragraph_key("## Ranks\n**How do I rank up?**\n> Talk.") == "how do i rank up?"
    assert paragraph_key("Just **some** text") is None


def test_only_the_named_paragraph_changes() -> None:
    text = "# Title\n\n**7. Seven**\nold\n\n**8. Eight**\nold"
    assert replace_paragraphs(text, {"rule 8": "**8. New**\nnew"}) == "# Title\n\n**7. Seven**\nold\n\n**8. New**\nnew"


@pytest.mark.asyncio
async def test_rules_are_edited_in_place_and_the_last_message_is_untouched() -> None:
    posts = [
        (99, "**8. Use the Right Channels, Guest Rooms**\nold\n\n**9. Nine**\nstays"),
        (42, "**8. A member quoting rule 8**\nold"),
        (99, "**20. Staff Authority**\nstays\n\nReact with ✅ below"),
    ]
    ctx = _context(posts)
    await EditRulesText("x").apply(ctx)
    edited = {call.args[1]: call.args[2] for call in ctx.rest.edit_message.await_args_list}
    assert list(edited) == [10]
    assert "Room Host" in edited[10] and "**9. Nine**\nstays" in edited[10]
    # Undo gets the exact old text.
    assert ctx.record.await_args.args[1]["messages"][0]["before"] == posts[0][1]


@pytest.mark.asyncio
async def test_rules_posted_by_somebody_else_are_reported_not_replaced() -> None:
    ctx = _context([(42, "**8. Their own rules**\ntext")])
    plan = await EditRulesText("x").plan(ctx)
    assert plan.state == "blocked" and "/rulespanel" in plan.details[0]
    with pytest.raises(Blocked):
        await EditRulesText("x").apply(ctx)


def test_the_new_texts_use_the_new_names_and_match_the_bot() -> None:
    bot = SimpleNamespace(config=Config(token="x"))
    rules = "\n\n".join(build_rules_sections(_guild(), bot))  # type: ignore[arg-type]
    faq = "\n\n".join(build_faq_sections(_guild(), bot))  # type: ignore[arg-type]
    guide = GUIDE.read_text(encoding="utf-8")
    for text in (rules, faq, guide):
        assert not re.search(r"(?i)guest (?:room|mod)|\bsolo\b", text)
        assert not re.search(r"(?i)chatter[^.]*don't count|casual chat does not count|does not use AI", text)
    assert "Edited and deleted messages" in rules and "Edited and deleted messages" in guide
    keys = {paragraph_key(part) for part in f"{rules}\n\n{faq}".split("\n\n")}
    # Every paragraph that a job says it changes has to exist, or it changes nothing.
    guild = SimpleNamespace(id=1, me=None, get_role=lambda _id: None, by_category=list, voice_channels=[])
    edits = [
        step for job in JOBS for step in job.build(Config(token="x"), guild)  # type: ignore[arg-type]
        if isinstance(step, (EditRulesText, EditFaqText))
    ]
    assert len(edits) == 4
    assert all(step.paragraphs and step.paragraphs <= keys for step in edits)


def test_the_texts_say_english_only_and_name_the_same_exceptions() -> None:
    bot = SimpleNamespace(config=Config(
        token="x", additional_language_channel_ids=(71, 72), additional_language_forum_id=73, create_room_hub_channel_id=74,
    ))
    rule = next(part for part in build_rules_sections(_guild(), bot) if part.startswith("**6."))  # type: ignore[arg-type]
    faq = "\n\n".join(build_faq_sections(_guild(), bot))  # type: ignore[arg-type]
    answer = next(part for part in faq.split("\n\n") if "removed for language" in part)
    assert all(f"<#{number}>" in rule for number in (71, 72, 73, 74))
    assert all(f"<#{number}>" in answer for number in (71, 72, 73)) and "Join to Create" in answer
    guide = GUIDE.read_text(encoding="utf-8")
    for text in (rule, faq, guide):
        assert not re.search(r"(?i)any language[^.]*in voice channels|own language (?:here|in \{channel:english-help)", text)
    assert "ask-for-help" not in guide and "green-room" not in guide      # the owner deleted both


@pytest.mark.asyncio
async def test_the_guide_waits_for_the_job_on_the_home_server_only() -> None:
    flags: set[str] = set()
    db = SimpleNamespace(
        migration_flag_exists=AsyncMock(side_effect=lambda name: name in flags),
        set_migration_flag=AsyncMock(side_effect=flags.add), clear_migration_flag=AsyncMock(side_effect=flags.discard),
    )
    cog = GuideCog(SimpleNamespace(config=Config(token="x", guild_id=1), db=db, guilds=[SimpleNamespace(id=1)]))  # type: ignore[arg-type]
    cog.sync_guide = AsyncMock(return_value=True)  # type: ignore[method-assign]
    home, other = SimpleNamespace(id=1), SimpleNamespace(id=2)
    assert await cog.is_held(home) and not await cog.is_held(other)
    await cog.on_ready()
    cog.sync_guide.assert_not_awaited()
    await cog.release(home)
    await cog.on_ready()
    cog.sync_guide.assert_awaited_once()
    await cog.hold(home)
    assert await cog.is_held(home)
