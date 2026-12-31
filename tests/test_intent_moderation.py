"""Tests for intent-first moderation: deterministic rules and the direct-target gate."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio

from cogs.ai_moderation import AIModerationCog, ModerationJob
from config import Config
from database import Database
from utils.groq_moderator import GroqModerator, parse_moderation_decision
from utils.languages import detect_language
from utils.text_rules import (
    child_safety_tripwire,
    contains_personal_identifiers,
    find_targets,
    has_directed_threat_shape,
)


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "intent.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


# ==========================================================================
# Language detection -- no model involved
# ==========================================================================

@pytest.mark.parametrize(
    "text,language",
    [
        ("आप कैसे हैं भाई, सब ठीक है क्या", "Hindi"),
        ("kya kar rahe ho bhai, sab theek hai na yaar", "Hindi/Urdu"),
        ("Hola amigo, como estas? Muy bien gracias porque todo esta bien", "Spanish"),
        ("Bonjour, merci beaucoup pour votre aide, c'est tres bien", "French"),
        ("Das ist nicht gut, aber wir haben auch keine andere Wahl", "German"),
        ("Привет, как дела у тебя сегодня?", "Russian"),
        ("这是一个非常有趣的辩论话题", "Chinese"),
        ("مرحبا كيف حالك اليوم يا صديقي", "Arabic"),
    ],
)
def test_non_english_is_detected_without_ai(text: str, language: str) -> None:
    verdict = detect_language(text)
    assert verdict.is_english is False
    assert verdict.language == language
    assert verdict.actionable is True   # confident enough to act with no model
    assert verdict.needs_ai is False


@pytest.mark.parametrize(
    "text",
    [
        "I think the inheritance law debate is genuinely fascinating",
        "That's a classic case of deja vu, pure schadenfreude honestly",
        "I had biryani and chai for lunch today and it was really good",
        "The anime was great, the sensei character had real angst to him",
        "ok",
        "https://example.com/article?id=5",
        "My friend Rajesh said the policy was badly designed",
    ],
)
def test_english_is_not_flagged(text: str) -> None:
    verdict = detect_language(text)
    assert verdict.is_english is True
    assert verdict.actionable is False


def test_single_foreign_word_in_english_is_not_actioned() -> None:
    """A sprinkling of another language inside English must not be removed."""
    verdict = detect_language("He kept saying नमस्ते to everyone at the conference entrance")
    assert verdict.is_english is True
    assert verdict.actionable is False


# ==========================================================================
# Targeting -- the real-world false positive
# ==========================================================================

def test_debating_violence_against_a_profession_has_no_target() -> None:
    """The exact misfire: a debate about killing lawyers is not a death threat."""
    verdict = find_targets(
        "In the debate about tort reform, should we kill all the lawyers? "
        "Shakespeare wrote that line first.",
        author_id=999,
        participant_names={"Alice": 505},
    )
    assert verdict.has_target is False
    assert "lawyers" in verdict.group_terms
    assert verdict.is_discussion_framed is True
    assert verdict.abstract_only is True


@pytest.mark.parametrize(
    "content",
    [
        "Historically, regimes murdered journalists to silence dissent",
        "I think politicians who take bribes deserve to be shot, frankly",
        "Hypothetically, if someone said 'I will kill you' mid-argument, is it a real threat?",
        "In the novel the soldiers execute the prisoners in chapter four",
        "Should the state be allowed to execute murderers? Devil's advocate: yes",
    ],
)
def test_topical_violence_never_has_a_target(content: str) -> None:
    assert find_targets(content, author_id=1).has_target is False


def test_mention_creates_a_target() -> None:
    verdict = find_targets(
        "<@505> I will find you and kill you, I know where you live", author_id=999
    )
    assert verdict.has_target is True
    assert 505 in verdict.target_ids
    assert "mention" in verdict.via
    assert has_directed_threat_shape(
        "<@505> I will find you and kill you, I know where you live"
    )


def test_reply_creates_a_target() -> None:
    verdict = find_targets("I will kill you", reply_author_id=505, author_id=999)
    assert verdict.has_target is True
    assert "reply" in verdict.via


def test_replying_to_a_bot_is_not_a_target() -> None:
    verdict = find_targets(
        "I will kill you", reply_author_id=777, reply_author_is_bot=True, author_id=999
    )
    assert verdict.has_target is False


def test_self_mention_is_not_a_target() -> None:
    verdict = find_targets("<@999> I could kill myself laughing", author_id=999)
    assert verdict.has_target is False


def test_participant_name_creates_a_target() -> None:
    verdict = find_targets(
        "Honestly Alice, I hope something awful happens to you",
        author_id=999,
        participant_names={"Alice": 505},
    )
    assert verdict.has_target is True
    assert "Alice" in verdict.target_names


def test_short_handles_do_not_match_ordinary_words() -> None:
    """A 3-character handle would otherwise match inside normal prose."""
    verdict = find_targets(
        "The cat sat on the mat and it was fine", author_id=999, participant_names={"cat": 1}
    )
    assert verdict.has_target is False


# ==========================================================================
# Targetless bypasses
# ==========================================================================

@pytest.mark.parametrize(
    "text,kind",
    [
        ("his real address is 42 Milton Road, call him on 555-867-5309", "phone"),
        ("you can email the guy at victim.person@example.com", "email"),
        ("she lives at 1600 Pennsylvania Avenue", "street address"),
    ],
)
def test_personal_identifiers_are_detected(text: str, kind: str) -> None:
    found, kinds = contains_personal_identifiers(text)
    assert found is True
    assert kind in kinds


def test_ordinary_debate_has_no_identifiers() -> None:
    found, _ = contains_personal_identifiers(
        "The 2024 ruling in case 5 of the appellate court set the precedent"
    )
    assert found is False


def test_child_safety_tripwire_is_a_router_not_a_verdict() -> None:
    assert child_safety_tripwire("explicit sexual content involving a 12 year old") is True
    # Legitimate policy debate on the same subject also trips it -- by design,
    # because the trip-wire only routes for review and never punishes alone.
    assert child_safety_tripwire("should sexual consent laws for minors be reformed") is True
    assert child_safety_tripwire("the tax policy debate was dull") is False


# ==========================================================================
# Decision calibration
# ==========================================================================

def _decision(payload: dict, **kwargs):
    return parse_moderation_decision(
        json.dumps(payload), confidence_threshold=0.85, **kwargs
    )


def test_targetless_delete_is_downgraded_to_human_review() -> None:
    """Even if the model says delete, no addressee means no auto-punishment."""
    d = _decision(
        {"decision": "delete_warn", "category": "directed_threat", "confidence": 0.97,
         "severity": 90, "reason": "threat"},
        has_target=False, only_direct_threats=True,
    )
    assert d.action == "escalate"
    assert "No specific person addressed" in d.reason


def test_topic_discussion_is_always_allowed() -> None:
    d = _decision(
        {"decision": "delete_warn", "category": "political_speech", "confidence": 0.99,
         "severity": 80, "reason": "violent language", "is_topic_discussion": True},
        has_target=True,
    )
    assert d.action == "allow"


def test_warn_never_auto_punishes() -> None:
    """A bare warn starts the mute ladder, so it must go to a human instead."""
    d = _decision(
        {"decision": "warn", "category": "suspicious", "confidence": 0.9, "severity": 50,
         "reason": "unclear"},
        has_target=True, only_direct_threats=True,
    )
    assert d.action == "escalate"


def test_mild_severity_cannot_trigger_deletion() -> None:
    d = _decision(
        {"decision": "delete_warn", "category": "targeted_harassment", "confidence": 0.95,
         "severity": 40, "reason": "rude"},
        has_target=True,
    )
    assert d.action == "escalate"
    assert "below the direct-attack floor" in d.reason


def test_genuine_directed_threat_still_acts() -> None:
    d = _decision(
        {"decision": "delete_warn", "category": "directed_threat", "confidence": 0.96,
         "severity": 92, "reason": "Credible threat to kill a named member",
         "targeted_person": "Alice"},
        has_target=True,
    )
    assert d.action == "delete_warn"
    assert d.targeted_user == "Alice"


def test_minor_safety_acts_even_with_no_target() -> None:
    d = _decision(
        {"decision": "delete_warn", "category": "minor_safety", "confidence": 0.95,
         "severity": 99, "reason": "sexual content involving a minor"},
        has_target=False, only_direct_threats=True,
    )
    assert d.action == "delete_warn"


def test_malformed_output_escalates_and_never_punishes() -> None:
    d = parse_moderation_decision("not json at all", confidence_threshold=0.85)
    assert d.action == "escalate"
    assert d.error


# ==========================================================================
# End-to-end: the model must not even be consulted
# ==========================================================================

def _cog(db: Database, groq: MagicMock) -> tuple[AIModerationCog, MagicMock, MagicMock]:
    bot = MagicMock()
    bot.db = db
    bot.config = Config(token="dummy", groq_api_key="gsk_fake", english_only_enabled=False)
    bot.user = MagicMock()
    bot.user.id = 777

    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.name = "Debate"

    member = MagicMock(spec=discord.Member)
    member.id = 505
    member.bot = False
    member.mention = "<@505>"
    member.guild_permissions = discord.Permissions.none()
    member.send = AsyncMock()
    guild.get_member.return_value = member
    guild.get_channel.return_value = None
    guild.get_channel_or_thread.return_value = None
    bot.get_guild.return_value = guild

    return AIModerationCog(bot, groq=groq), bot, member


def _job(content: str, **kwargs) -> ModerationJob:
    base = dict(
        kind="message", guild_id=1, channel_id=1002, message_id=902, author_id=505,
        author_name="Debater", content=content, channel_name="politics-and-government",
        category_name="Debate Topics", channel_type="text", event_key="msg:902:0:1",
    )
    base.update(kwargs)
    return ModerationJob(**base)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_debate_about_killing_lawyers_never_reaches_the_model(db: Database) -> None:
    """The reported false positive, end to end."""
    groq = MagicMock(spec=GroqModerator)
    groq.is_configured = True
    groq.evaluate_text_context = AsyncMock()
    groq.evaluate_promotion_intent = AsyncMock()
    groq.evaluate_language = AsyncMock()

    cog, _bot, _member = _cog(db, groq)
    await db.update_guild_settings(1, ai_mod_enabled=1)

    await cog._process_job(
        _job(
            "If we're talking tort reform seriously, maybe we should kill all the lawyers. "
            "Shakespeare had the right idea."
        )
    )

    groq.evaluate_text_context.assert_not_awaited()
    groq.evaluate_language.assert_not_awaited()
    assert await db.get_warnings(1, 505) == []


@pytest.mark.asyncio
async def test_directed_threat_does_reach_the_model(db: Database) -> None:
    from utils.groq_moderator import ModerationDecision

    groq = MagicMock(spec=GroqModerator)
    groq.is_configured = True
    groq.evaluate_promotion_intent = AsyncMock()
    groq.evaluate_text_context = AsyncMock(
        return_value=ModerationDecision.allow(reason="checked")
    )

    cog, _bot, _member = _cog(db, groq)
    await db.update_guild_settings(1, ai_mod_enabled=1)

    await cog._process_job(
        _job(
            "I will find you and kill you",
            referenced_message={"id": "1", "author_id": "606", "author": "Alice", "content": "hi"},
        )
    )

    groq.evaluate_text_context.assert_awaited_once()
    payload = groq.evaluate_text_context.await_args.kwargs["targeting"]
    assert payload["has_target"] is True
    assert "reply" in payload["detected_via"]
