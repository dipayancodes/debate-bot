"""Tests for the welcome message, FAQ panel, role panel, and server guide."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio

from cogs.community import _WELCOME_BODY, _WELCOME_OPENERS, CommunityCog
from cogs.panels import build_faq_messages
from config import Config
from database import Database

DISCORD_LIMIT = 2000

_LINKS = {
    "rules": "<#101>", "verification": "<#102>", "roles": "<#103>",
    "introductions": "<#104>", "general": "<#105>", "debate_chat": "<#106>",
    "topic_of_the_day": "<#107>", "challenge_board": "<#108>",
    "live_debates": "<#109>", "faq": "<#110>", "tickets": "<#111>",
    "guide": "<#112>", "languages": "<#113>",
}


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "onboarding.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


# --------------------------------------------------------------------------
# Welcome message
# --------------------------------------------------------------------------

@pytest.mark.parametrize("opener", _WELCOME_OPENERS)
def test_every_welcome_variant_fits_one_message(opener: str) -> None:
    text = f"{opener.format(member='<@1>')}\n{_WELCOME_BODY.format(**_LINKS)}".strip()
    assert len(text) <= DISCORD_LIMIT


def test_welcome_covers_the_whole_onboarding_path() -> None:
    text = _WELCOME_BODY.format(**_LINKS)
    for value in _LINKS.values():
        assert value in text, f"{value} missing from the welcome"
    # The two policies a new member most needs to know up front.
    assert "English-only" in text
    assert "Ranks are earned by debating" in text


def test_welcome_has_no_unfilled_placeholders() -> None:
    text = _WELCOME_BODY.format(**_LINKS)
    assert not re.search(r"\{[a-z_]+\}", text)


@pytest.mark.asyncio
async def test_welcome_is_sent_as_plain_text_without_embeds(db: Database) -> None:
    bot = MagicMock()
    bot.db = db
    bot.config = Config(token="dummy", welcome_channel_id=900)
    cog = CommunityCog(bot)

    channel = MagicMock(spec=discord.TextChannel)
    channel.send = AsyncMock()

    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.get_channel.return_value = channel
    guild.channels = []
    guild.text_channels = []

    member = MagicMock(spec=discord.Member)
    member.id = 505
    member.guild = guild
    member.mention = "<@505>"

    await cog._welcome(member)

    channel.send.assert_awaited_once()
    kwargs = channel.send.await_args.kwargs
    assert "embed" not in kwargs and "embeds" not in kwargs
    assert kwargs["suppress_embeds"] is True
    body = channel.send.await_args.args[0]
    assert "<@505>" in body
    assert len(body) <= DISCORD_LIMIT
    # The member is pinged; roles and @everyone are not.
    mentions = kwargs["allowed_mentions"]
    assert mentions.roles is False and mentions.everyone is False


# --------------------------------------------------------------------------
# FAQ panel
# --------------------------------------------------------------------------

def _guild() -> MagicMock:
    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.get_channel.return_value = None
    guild.channels = []
    guild.text_channels = []
    return guild


def _bot() -> MagicMock:
    bot = MagicMock()
    bot.config = Config(token="dummy", channel_ids={"faq": 110, "rules": 101})
    return bot


def test_faq_chunks_fit_discord_and_split_on_sections() -> None:
    chunks = build_faq_messages(_guild(), _bot())
    assert chunks, "FAQ produced no messages"
    assert all(len(chunk) <= DISCORD_LIMIT for chunk in chunks), [len(c) for c in chunks]
    # Each chunk should begin at a heading, never mid-answer.
    assert all(chunk.lstrip().startswith("#") for chunk in chunks)


def test_faq_answers_the_questions_that_actually_get_asked() -> None:
    text = "\n".join(build_faq_messages(_guild(), _bot()))
    for expected in (
        "Do I need debate experience?",
        "How do I get roles?",
        "How do I start a formal debate?",
        "Who decides who won?",
        "How do I rank up?",
        "Why didn't my message count?",
        "Why was my message removed for language?",
        "How do warnings work?",
        "Can I advertise my server?",
        "Can I make my own voice room?",
    ):
        assert expected in text, f"FAQ is missing: {expected}"


def test_faq_states_the_debate_safe_moderation_policy() -> None:
    """Members must be told plainly that debating violent topics is allowed."""
    text = "\n".join(build_faq_messages(_guild(), _bot()))
    assert "specific real person" in text
    assert "political speech, not a threat" in text


def test_faq_timings_come_from_the_bot_not_prose() -> None:
    """The format table must be generated, so it cannot drift from /timer."""
    from utils.search_and_ai import DEBATE_FORMATS

    text = "\n".join(build_faq_messages(_guild(), _bot()))
    for name in DEBATE_FORMATS:
        assert f"`{name}`" in text, f"{name} missing from the FAQ format table"


def test_faq_rank_ladder_matches_the_live_configuration() -> None:
    from utils.progression import PROGRESSION_RANKS

    text = "\n".join(build_faq_messages(_guild(), _bot()))
    for name, threshold, _attr in PROGRESSION_RANKS:
        assert f"**{name}** ({threshold:,})" in text


def test_faq_has_no_unresolved_placeholders() -> None:
    text = "\n".join(build_faq_messages(_guild(), _bot()))
    assert "{" not in text.replace("{", "", 0) or not re.search(r"\{[a-z_]+\}", text)


# --------------------------------------------------------------------------
# Server guide
# --------------------------------------------------------------------------

def test_server_guide_publishes_within_the_message_limit() -> None:
    from cogs.guide import _chunks

    source = Path("content/server_guide.md").read_text(encoding="utf-8")
    chunks = _chunks(source)
    assert chunks
    assert all(len(chunk) <= 1950 for chunk in chunks), max(len(c) for c in chunks)


def test_server_guide_explains_the_new_moderation_behaviour() -> None:
    source = Path("content/server_guide.md").read_text(encoding="utf-8")
    assert "## How moderation works here" in source
    assert "## What happens if you break a rule" in source
    assert "## About the English-only rule" in source
    assert "specific real person" in source
    # Channel references must be real mentions, not plain text.
    assert re.search(r"<#\d{17,20}>", source)
