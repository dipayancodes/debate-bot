"""Tests for text moderation, warnings, forums, and persistence."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio

from cogs.ai_moderation import (
    AIModerationCog,
    ChannelContextStore,
    EscalationReviewButton,
    ModerationJob,
)
from config import Config
from database import Database
from utils.groq_moderator import (
    GroqModerator,
    ModerationDecision,
    extract_promotion_candidates,
    looks_non_english_candidate,
    parse_moderation_decision,
)
from utils.mod_actions import apply_escalation_punishments


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "ai_mod_test.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


@pytest.mark.asyncio
async def test_three_warnings_trigger_mute_and_keep_history(db: Database) -> None:
    # Warnings 1 & 2 stay active without muting
    w1 = await db.record_warning_with_escalation(
        guild_id=1,
        user_id=100,
        username="debater",
        moderator_id=999,
        reason="Minor insult",
        category="harassment",
        severity=45,
        event_key="evt:1",
    )
    assert not w1["triggered_mute"]
    assert w1["active_warnings"] == 1
    assert w1["total_warnings"] == 1

    w2 = await db.record_warning_with_escalation(
        guild_id=1,
        user_id=100,
        username="debater",
        moderator_id=999,
        reason="Second insult",
        category="harassment",
        severity=55,
        event_key="evt:2",
    )
    assert not w2["triggered_mute"]
    assert w2["active_warnings"] == 2

    # Duplicate event_key must NOT double-punish
    dup = await db.record_warning_with_escalation(
        guild_id=1,
        user_id=100,
        username="debater",
        moderator_id=999,
        reason="Second insult",
        category="harassment",
        severity=55,
        event_key="evt:2",
    )
    assert dup["duplicate"] is True

    # 3rd warning triggers a 24-hour role mute; active warnings clear when unmuted.
    w3 = await db.record_warning_with_escalation(
        guild_id=1,
        user_id=100,
        username="debater",
        moderator_id=999,
        reason="Third violation",
        category="harassment",
        severity=60,
        event_key="evt:3",
    )
    assert w3["triggered_mute"] is True
    assert w3["mute_duration_hours"] == 24
    assert w3["active_warnings"] == 3
    assert w3["total_warnings"] == 3
    assert w3["total_mutes"] == 1
    assert w3["triggered_ban"] is False

    # Historical warnings remain preserved
    all_warnings = await db.get_warnings(1, 100, active_only=False)
    assert len(all_warnings) == 3
    assert len(await db.get_warnings(1, 100, active_only=True)) == 3
    await db.clear_warnings(1, 100, active_only=True)
    assert await db.get_warnings(1, 100, active_only=True) == []
    assert len(await db.get_warnings(1, 100, active_only=False)) == 3


@pytest.mark.asyncio


def test_decision_calibration_low_confidence_and_malformed_json() -> None:
    # Low confidence -> downgraded to escalate
    raw = json.dumps(
        {
            "action": "delete_warn",
            "severity": 80,
            "category": "harassment",
            "targeted_user": "Alice",
            "reason": "Borderline sarcasm.",
            "context_summary": "Users joking",
            "confidence": 0.62,
            "evidence": ["123"],
            "recommended_timeout": 0,
        }
    )
    d = parse_moderation_decision(raw, confidence_threshold=0.85)
    assert d.action == "escalate"

    # High confidence + high severity -> enforced
    raw_hi = json.dumps(
        {
            "action": "delete_warn",
            "severity": 95,
            "category": "sexual_threat",
            "targeted_user": "Bob",
            "reason": "Direct sexual violence threat.",
            "context_summary": "Targeted attack",
            "confidence": 0.97,
            "evidence": ["456"],
            "recommended_timeout": 0,
        }
    )
    d_hi = parse_moderation_decision(raw_hi, confidence_threshold=0.85)
    assert d_hi.action == "delete_warn"
    assert d_hi.severity == 95

    # Malformed JSON -> safe escalate
    d_bad = parse_moderation_decision("not json at all", confidence_threshold=0.85)
    assert d_bad.action == "escalate"




@pytest.mark.asyncio
async def test_api_failure_never_crashes_moderation_engine() -> None:
    cfg = Config(token="dummy", groq_api_key="gsk_fake_test_key")
    mod = GroqModerator(cfg)
    mod._client = MagicMock()
    mod._client.chat.completions.create = AsyncMock(side_effect=RuntimeError("Groq 503"))

    decision = await mod.evaluate_text_context(
        channel_name="general",
        category_name="COMMUNITY",
        channel_type="text",
        context_messages=[],
        target_message={"id": "1", "author": "User", "content": "Hello world"},
    )
    assert decision.action == "allow"
    assert decision.error is not None



@pytest.mark.asyncio
async def test_escalation_enforcement_dm_fallback_and_review_buttons(db: Database) -> None:
    bot = MagicMock()
    bot.db = db
    bot.config = Config(
        token="dummy",
        warnings_before_mute=3,
        bot_log_channel_id=889,
    )
    bot.user = MagicMock()
    bot.user.id = 777

    log_channel = MagicMock(spec=discord.TextChannel)
    log_channel.id = 888
    log_channel.send = AsyncMock()
    bot_log_channel = MagicMock(spec=discord.TextChannel)
    bot_log_channel.id = 889
    bot_log_channel.send = AsyncMock()

    muted_role = MagicMock(spec=discord.Role)
    muted_role.id = 1576227359814721547
    muted_role.name = "Muted"
    muted_role.__ge__ = lambda self, other: False

    top_role = MagicMock(spec=discord.Role)
    top_role.position = 50

    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.name = "Debate Arena"
    guild.owner_id = 1
    guild.roles = [muted_role]
    guild.me = MagicMock()
    guild.me.top_role = top_role
    guild.get_role.return_value = muted_role
    await db.update_guild_settings(1, mod_log_channel_id=888)
    guild.get_channel.side_effect = lambda cid: log_channel if cid == 888 else (bot_log_channel if cid == 889 else None)
    guild.ban = AsyncMock()

    target = MagicMock(spec=discord.Member)
    target.id = 222
    target.mention = "<@222>"
    target.__str__ = lambda self: "Offender#0001"
    target.roles = []
    target.bot = False
    target.top_role = MagicMock()
    target.top_role.__ge__ = lambda self, other: False
    target.edit = AsyncMock()
    # Simulate user with DMs disabled
    target.send = AsyncMock(side_effect=discord.Forbidden(MagicMock(), "Cannot send messages to this user"))

    # Trigger 3 warnings -> auto mute even with DMs disabled
    for idx in range(3):
        outcome = await apply_escalation_punishments(
            bot,
            guild,
            target,
            moderator_id=777,
            reason="Targeted harassment",
            explanation="Repeated personal attacks.",
            category="targeted_harassment",
            severity=80,
            confidence=0.95,
            channel_id=333,
            message_id=400 + idx,
            event_key=f"enforce:{idx}",
            removed_item_desc="Deleted message",
        )

    assert outcome["dm_delivered"] is False
    assert outcome["triggered_mute"] is True
    assert outcome["mute_applied"] is True
    target.edit.assert_awaited_once()
    muted = await db.get_active_mute(1, 222)
    assert muted is not None and muted["shown_reason"] == "3 warnings in a short time. The last one: Repeated personal attacks."
    assert "777" in muted["reason"] and "777" not in muted["shown_reason"]  # staff see who, the member does not
    assert log_channel.send.await_count == 3
    assert bot_log_channel.send.await_count == 3

    # Verify persistent EscalationReviewButton template
    assert re.fullmatch(EscalationReviewButton.__discord_ui_compiled_template__, "aimod:delwarn:42")  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_forum_job_pipeline_deletes_and_warns(db: Database) -> None:
    bot = MagicMock()
    bot.db = db
    bot.config = Config(token="dummy", groq_api_key="gsk_fake")
    bot.user = MagicMock()
    bot.user.id = 777

    groq = MagicMock(spec=GroqModerator)
    groq.is_configured = True
    groq.evaluate_text_context = AsyncMock(
        return_value=ModerationDecision(
            action="delete_warn",
            severity=92,
            category="forum_abuse",
            targeted_user="Alice",
            reason="Forum post exists solely to threaten and dox a member.",
            context_summary="Abusive forum thread created.",
            confidence=0.95,
            evidence=["902"],
            source="forum",
            model_used="openai/gpt-oss-120b",
        )
    )

    cog = AIModerationCog(bot, groq=groq)

    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.name = "Debate Guild"
    log_ch = MagicMock(spec=discord.TextChannel)
    log_ch.send = AsyncMock()
    await db.update_guild_settings(1, mod_log_channel_id=888, ai_mod_enabled=1)

    member = MagicMock(spec=discord.Member)
    member.id = 505
    member.bot = False
    member.mention = "<@505>"
    member.__str__ = lambda self: "BadActor#1234"
    member.guild_permissions = discord.Permissions.none()
    member.send = AsyncMock()
    guild.get_member.return_value = member

    forum_thread = MagicMock(spec=discord.Thread)
    forum_thread.delete = AsyncMock()

    guild.get_channel.return_value = log_ch
    guild.get_channel_or_thread.return_value = forum_thread
    bot.get_guild.return_value = guild

    forum_job = ModerationJob(
        kind="forum_thread",
        guild_id=1,
        channel_id=1002,
        message_id=902,
        author_id=505,
        author_name="BadActor",
        content="I will hurt Alice and leak her address.",
        forum_title="Threat against Alice",
        thread_id=1002,
        channel_name="open-topics",
        channel_type="forum",
        event_key="msg:902:0:2",
    )
    await cog._process_job(forum_job)
    forum_thread.delete.assert_awaited_once()
    assert await db.get_warnings(1, 505, active_only=True) != []


@pytest.mark.asyncio
async def test_escalation_ladder_and_already_muted_guard(db: Database) -> None:
    """Regression: the warning path must accept member_already_muted and use it.

    utils.mod_actions passes this keyword on every automatic and manual warning.
    A missing parameter raised TypeError, and reading the undefined name inside
    the method raised NameError on the third warning -- which silently disabled
    every warning, mute and ban in the bot.
    """
    import inspect

    sig = inspect.signature(db.record_warning_with_escalation)
    assert "member_already_muted" in sig.parameters

    base = dict(
        guild_id=7, user_id=77, username="Member#0001", moderator_id=9,
        reason="Targeted harassment", category="targeted_harassment",
    )

    first = await db.record_warning_with_escalation(**base, event_key="w1")
    assert first["warning_number"] == 1 and first["triggered_mute"] is False

    second = await db.record_warning_with_escalation(**base, event_key="w2")
    assert second["warning_number"] == 2 and second["triggered_mute"] is False

    # Third active warning inside the rolling window escalates to a role mute.
    third = await db.record_warning_with_escalation(**base, event_key="w3")
    assert third["warning_number"] == 3
    assert third["triggered_mute"] is True
    assert third["mute_duration_hours"] == 24
    assert third["mute_id"] is not None

    # A member already serving a mute must not have a second mute stacked on top.
    fourth = await db.record_warning_with_escalation(
        **base, event_key="w4", member_already_muted=True
    )
    assert fourth["warning_number"] == 4
    assert fourth["triggered_mute"] is False
    assert fourth["mute_id"] is None

    # History is cumulative and exactly one mute was recorded.
    assert fourth["total_warnings"] == 4
    assert fourth["total_mutes"] == 1

    # Duplicate gateway deliveries are ignored via the event key.
    dup = await db.record_warning_with_escalation(**base, event_key="w4")
    assert dup == {"duplicate": True}


@pytest.mark.asyncio
async def test_configured_escalation_thresholds_are_honoured(db: Database) -> None:
    """warnings_before_mute is configurable, not hardcoded to 3."""
    base = dict(
        guild_id=8, user_id=88, username="Member#0002", moderator_id=9,
        reason="Spam", category="spam", warnings_before_mute=2,
    )
    first = await db.record_warning_with_escalation(**base, event_key="t1")
    assert first["triggered_mute"] is False
    second = await db.record_warning_with_escalation(**base, event_key="t2")
    assert second["triggered_mute"] is True


def test_context_store_rolling_summary_and_reply_tracking() -> None:
    store = ChannelContextStore(maxlen=3)
    for i in range(5):
        store.add_message(
            10,
            message_id=i + 1,
            author_id=50,
            author_name="Debater",
            content=f"Point number {i + 1}",
            reply_to_id=i if i else None,
        )
    msgs, summary = store.get_snapshot(10)
    assert len(msgs) == 3
    assert msgs[0]["id"] == "3"
    assert "Point number 1" in summary
    assert "Point number 2" in summary


@pytest.mark.asyncio
async def test_rolling_60min_warning_expiry_prevents_stale_mute(db: Database) -> None:
    t0 = 1_700_000_000.0
    # Warning 1 at t0 (expires at t0 + 3600)
    w1 = await db.record_warning_with_escalation(
        guild_id=1,
        user_id=88,
        username="u88",
        moderator_id=9,
        reason="Warn 1",
        category="harassment",
        issued_at=t0,
        warning_active_minutes=60,
    )
    assert w1["active_warnings"] == 1

    # Warning 2 at t0 + 65 min -> Warning 1 already expired! Active count must be 1, not 2
    w2 = await db.record_warning_with_escalation(
        guild_id=1,
        user_id=88,
        username="u88",
        moderator_id=9,
        reason="Warn 2",
        category="harassment",
        issued_at=t0 + 65 * 60,
        warning_active_minutes=60,
    )
    assert w2["active_warnings"] == 1
    assert w2["triggered_mute"] is False

    # Warning 3 at t0 + 130 min -> Warning 2 also expired! Active count must be 1, NO mute
    w3 = await db.record_warning_with_escalation(
        guild_id=1,
        user_id=88,
        username="u88",
        moderator_id=9,
        reason="Warn 3",
        category="harassment",
        issued_at=t0 + 130 * 60,
        warning_active_minutes=60,
    )
    assert w3["active_warnings"] == 1
    assert w3["triggered_mute"] is False
    assert w3["total_warnings"] == 3
    assert w3["total_mutes"] == 0


@pytest.mark.asyncio


def test_promotion_candidate_extractor_and_language_prefilter() -> None:
    # Own invite code allowed
    has_link, has_phrase, _ = extract_promotion_candidates(
        "Share our server: discord.gg/debatehome", own_invite_codes=("debatehome",)
    )
    assert not has_link and not has_phrase

    # Obfuscated external invite caught
    has_link, _, snippets = extract_promotion_candidates(
        "hey check out discord . gg / OtherSrv", own_invite_codes=("debatehome",)
    )
    assert has_link and snippets

    # Phrase candidate caught
    _, has_phrase, _ = extract_promotion_candidates("Come join my Discord server everyone!")
    assert has_phrase

    # Language pre-filter: English with loanwords/URLs/code allowed, non-English flagged for Groq check
    assert looks_non_english_candidate("That argument is a classic deja vu in philosophy https://example.com") is False
    assert looks_non_english_candidate("नमस्ते दोस्तों आप सब कैसे हो आज?") is True
    assert looks_non_english_candidate("Hola amigos, como estan todos en este servidor hoy?") is True


def test_language_allowed_channels_recognizes_forum_threads() -> None:
    cfg = Config(
        token="dummy",
        additional_language_forum_id=1576308833784176841,
        additional_language_channel_ids=(1576850717602349096, 1576850755653206178),
    )
    bot = MagicMock()
    bot.config = cfg
    cog = AIModerationCog(bot, groq=GroqModerator(cfg))

    thread_in_lang_forum = MagicMock(spec=discord.Thread)
    thread_in_lang_forum.id = 999
    thread_in_lang_forum.parent_id = 1576308833784176841
    assert cog._is_language_allowed_channel(thread_in_lang_forum) is True

    ch_lang = MagicMock(spec=discord.TextChannel)
    ch_lang.id = 1576850717602349096
    assert cog._is_language_allowed_channel(ch_lang) is True

    ch_general = MagicMock(spec=discord.TextChannel)
    ch_general.id = 123456
    assert cog._is_language_allowed_channel(ch_general) is False
