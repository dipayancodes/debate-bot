"""Lets everybody use Activities in every voice chat, except the Study Room and AFK.

"Use Activities" was already on, but nobody on the server had "Use External
Apps", which Discord also asks for. The voice chats get both, one by one, and
the text channels stay as they are. Stages are left out: Discord has no
Activities there.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import discord

from cogs.voice_activities import OpenNewVoiceChats, stays_closed
from utils.automation import Change, Context, EditChannel, Job, Plan, Step, adjusting, bits


@dataclass(slots=True)
class VoiceChat(EditChannel):
    """A voice chat that may be gone when its turn comes, like a room from Join to Create."""

    async def plan(self, ctx: Context) -> Plan:
        if ctx.find(self.channel_id) is None:
            return Plan("done", self.about)
        return await EditChannel.plan(self, ctx)

    async def apply(self, ctx: Context) -> None:
        try:
            await EditChannel.apply(self, ctx)
        except discord.NotFound:
            pass


def build(config: Any, guild: discord.Guild) -> list[Step]:
    opened = adjusting({guild.id: Change(allow=bits("use_embedded_activities use_external_apps"))})
    closed = adjusting({guild.id: Change(deny=bits("use_embedded_activities"))})

    steps: list[Step] = [OpenNewVoiceChats(
        "New voice chats", "every voice chat made later gets this too, also rooms from Join to Create",
    )]
    # Before their category opens, because until then they may still be following it.
    steps += [
        VoiceChat("No Activities", channel.id, "Activities stay off", overwrites=closed)
        for channel in guild.voice_channels if stays_closed(config, channel)
    ]
    for category, channels in guild.by_category():
        voice = [channel for channel in channels if isinstance(channel, discord.VoiceChannel)]
        to_open = [channel for channel in voice if not stays_closed(config, channel)]
        if not to_open:
            continue
        section = "Without a category" if category is None else category.name
        if category is not None and len(voice) == len(channels):
            # Voice chats that follow their category go on doing so if it changes as well.
            # With a text channel in it, that one would be opened too.
            steps.append(EditChannel(
                section, category.id, "the category itself, for its voice chats", overwrites=opened,
            ))
        steps += [VoiceChat(section, channel.id, "everyone can use Activities", overwrites=opened) for channel in to_open]
    return steps


JOB = Job(
    id="2027-01-voice-activities",
    title="Activities in voice chats",
    summary="Everyone can use Activities in every voice chat, except the Study Room and AFK.",
    build=build,
)
