"""Activities for everybody in every voice chat: games, or watching a video together.

/automate opens the voice chats there are. This cog opens the ones that come
later, whether somebody makes them by hand or they appear while the bot is off.
Rooms from Join to Create get theirs in ``cogs/personal_rooms.py``.

"Use Activities" alone is not enough. Nearly every Activity is an app that was
never added to this server, and for those a member needs "Use External Apps"
as well. Both are given in voice chats only, so that members' own apps do not
start to post in the text channels.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands

from utils.automation import Context, Plan, Step
from utils.registry import VOICE_ACTIVITIES, registered_id

if TYPE_CHECKING:
    from bot import DebateBot
    from config import Config

log = logging.getLogger("debate_bot.voice_activities")


def is_on(bot: Any, guild_id: int) -> bool:
    """Whether /automate has opened the voice chats, and nobody has undone it."""
    return registered_id(bot, guild_id, VOICE_ACTIVITIES) is not None


def stays_closed(config: Config, channel: discord.VoiceChannel) -> bool:
    """The Study Room and AFK, where the owner does not want Activities."""
    return channel.id in config.no_activities_channel_ids or channel == channel.guild.afk_channel


def allow_activities(everyone: discord.PermissionOverwrite) -> bool:
    """Give both permissions, and say whether that changed anything.

    A red cross is never turned over: somebody set it on purpose.
    """
    now = (everyone.use_embedded_activities, everyone.use_external_apps)
    if False in now or all(now):
        return False
    everyone.update(use_embedded_activities=True, use_external_apps=True)
    return True


class VoiceActivitiesCog(commands.Cog):
    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Voice chats made while the bot was off."""
        for guild in self.bot.guilds:
            for channel in list(guild.voice_channels):
                await self._open(channel)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        if isinstance(channel, discord.VoiceChannel):
            await self._open(channel)

    async def _open(self, channel: discord.VoiceChannel) -> None:
        config, everyone = self.bot.config, channel.guild.default_role
        if not is_on(self.bot, channel.guild.id) or stays_closed(config, channel):
            return
        if channel.category_id is not None and channel.category_id == config.create_room_category_id:
            return  # Join to Create is setting this room's permissions at the same moment
        overwrite = channel.overwrites_for(everyone)
        if not allow_activities(overwrite):
            return
        try:
            await channel.set_permissions(
                everyone, overwrite=overwrite, reason="Everyone can use Activities in voice chats"
            )
        except discord.HTTPException as exc:
            log.warning("Could not allow Activities in %s (%s): %s", channel.name, channel.id, exc)


@dataclass(slots=True)
class OpenNewVoiceChats(Step):
    """From here on, the cog above opens every new voice chat. Undo ends that."""

    section: str
    about: str

    async def plan(self, ctx: Context) -> Plan:
        return Plan("done" if is_on(ctx.bot, ctx.guild.id) else "todo", self.about)

    async def apply(self, ctx: Context) -> None:
        await ctx.record("Open new voice chats", {
            "op": "forget", "key": VOICE_ACTIVITIES, "object_id": ctx.guild.id,
        })
        await ctx.bot.registry.set(ctx.guild.id, VOICE_ACTIVITIES, ctx.guild.id)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(VoiceActivitiesCog(bot))
