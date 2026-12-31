"""Closes member-milestones for messages, and writes down the English-only rule.

The bot posts new ranks and achievements in member-milestones by itself, so
nobody else needs to write there. The texts say where other languages are
still allowed: in their own channels, and in rooms from Join to Create.
"""

from __future__ import annotations

from typing import Any

import discord

from cogs.guide import PublishGuide
from cogs.panels import EditFaqText, EditRulesText
from utils.automation import Change, EditChannel, Job, Step, adjusting, bits
from utils.registry import ENGLISH_HELP

ENGLISH = "English only"


def build(config: Any, guild: discord.Guild) -> list[Step]:
    return [
        EditChannel(
            "Member milestones", config.member_milestones_channel_id,
            "only the bot posts there; everybody can still read it",
            overwrites=adjusting({guild.id: Change(deny=bits("send_messages"))}),
        ),
        EditChannel(
            ENGLISH, ENGLISH_HELP, "questions are asked in English there as well",
            topic="Ask about English words, grammar or translations. Please write in English here too.",
        ),
        EditRulesText(
            ENGLISH, "rule 6 says English everywhere, written and spoken, and names the only exceptions",
            frozenset({"rule 6"}),
        ),
        EditFaqText(
            ENGLISH, "the same for languages, and where the answers to commands are posted",
            frozenset({
                "why was my message removed for language?", "where do i see my progress?",
                "can i make my own voice room?",
            }),
        ),
        PublishGuide(
            ENGLISH, "the English rule, the milestones, the monthly leaderboard and the deleted channels",
            (),
        ),
    ]


JOB = Job(
    id="2026-12-english-and-milestones",
    title="English only, and member-milestones",
    summary="Nobody but the bot writes in member-milestones, and the rules, FAQ and guide say English only.",
    build=build,
)
