"""Tests for Phase 3: /rulespanel and /guidepanel content, chunking, and safety rules."""

from __future__ import annotations

from unittest.mock import MagicMock

import discord

from cogs.panels import GUEST_ROOM_PAIRS, build_guide_embeds, build_rules_messages
from config import Config


def _mock_guild_and_bot() -> tuple[MagicMock, MagicMock]:
    cfg = Config(
        token="dummy",
        server_name="Debate",
        embed_color_hex="#1E3A5F",
        embed_footer_text="Debate | English-only community",
        additional_language_forum_id=1576308833784176841,
        additional_language_channel_ids=(1576850717602349096, 1576850755653206178),
    )
    bot = MagicMock()
    bot.config = cfg

    guild = MagicMock(spec=discord.Guild)
    guild.id = 1576130292861894809
    guild.channels = []
    guild.roles = []
    guild.get_channel.return_value = None
    guild.get_role.return_value = None
    return guild, bot


def test_rules_messages_stay_under_2000_chars_and_match_policy() -> None:
    guild, bot = _mock_guild_and_bot()
    chunks = build_rules_messages(guild, bot)
    assert len(chunks) >= 3
    for chunk in chunks:
        assert len(chunk) <= 2000

    full_text = "\n".join(chunks)
    assert "NO SERVER PROMOTION" in full_text
    assert "60 minutes" in full_text
    assert "<#1576308833784176841>" in full_text
    assert "react with ✅" in chunks[-1]


def test_guide_embeds_cover_all_25_guest_rooms_and_exclude_staff() -> None:
    guild, bot = _mock_guild_and_bot()
    embeds = build_guide_embeds(guild, bot)
    assert len(embeds) >= 6

    combined = "\n".join(
        f"{e.title}\n{e.description}" for e in embeds
    )
    for e in embeds:
        assert len(e.description or "") <= 4096
        assert e.footer.text == "Debate | English-only community"

    # All 25 Guest Rooms & Specialist names must appear
    assert len(GUEST_ROOM_PAIRS) == 25
    for room, spec in GUEST_ROOM_PAIRS:
        assert room in combined
        assert spec in combined

    # Staff-only channels must NEVER appear in member-facing guide
    for staff_ch in ("staff-announcements", "moderator-chat", "judges-panel", "mod-log", "bot-logs", "staff-voice"):
        assert staff_ch not in combined
