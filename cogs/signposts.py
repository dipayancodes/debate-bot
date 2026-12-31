"""Short pointers for people who ask in a chat how to report, get help or start.

The wording rules are in ``utils/signposts.py``. This cog decides who gets an
answer and where, and asks the AI about the few messages the rules are unsure
of. The answer is one line in reply to the person, with the channel to go to.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from datetime import timedelta
from typing import TYPE_CHECKING

import discord
from discord.ext import commands

from utils.languages import detect_language
from utils.signposts import Wanted, asked_for

if TYPE_CHECKING:
    from bot import DebateBot
    from cogs.ai_moderation import AIModerationCog

log = logging.getLogger("debate_bot.signposts")

# The same person gets the same pointer at most once in this time.
QUIET_SECONDS = 600
# How many unclear messages an hour may go to the AI, which has other work.
AI_QUESTIONS_AN_HOUR = 30
# Somebody who joined this recently is shown the guide after the first message.
NEW_FOR = timedelta(days=3)

# What is wanted -> the name of its channel in the settings, and the answer.
POINTERS = {
    Wanted.REPORT: (
        "report-a-user",
        "You can report someone in {channel}. Only you and the team can see your report.",
    ),
    Wanted.HELP: (
        "create-ticket",
        "For help with the server, create a ticket in {channel}. The team will answer you there.",
    ),
    Wanted.GUIDE: (
        "server-guide",
        "You can learn how to use the server in {channel}.",
    ),
}
WELCOME = "Welcome! You can learn how to use the server in {channel}."


class SignpostsCog(commands.Cog):
    """Shows people in a chat which channel they are looking for."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self._pointed: dict[tuple[int, int, Wanted], float] = {}
        self._asked_ai: deque[float] = deque()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        member, guild = message.author, message.guild
        if guild is None or member.bot or not isinstance(member, discord.Member):
            return
        if message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        if not self.bot.config.signposts_enabled or self._is_staff(member):
            return
        asked = asked_for(message.content)
        new = self._is_new(member)
        if asked is None and not new:
            return
        if not await self._may_answer_in(message.channel):
            return

        wanted = asked.wanted if asked is not None else None
        if asked is not None and not asked.sure:
            wanted = await self._ask_ai(message.content)
        if wanted is not None:
            await self._point(message, wanted)
        elif new and message.content.strip():
            await self._greet(message)

    @staticmethod
    def _is_staff(member: discord.Member) -> bool:
        allowed = member.guild_permissions
        return allowed.administrator or allowed.manage_messages or allowed.moderate_members

    @staticmethod
    def _is_new(member: discord.Member) -> bool:
        return member.joined_at is not None and discord.utils.utcnow() - member.joined_at < NEW_FOR

    def _channel(self, guild: discord.Guild, wanted: Wanted) -> discord.abc.GuildChannel | None:
        cfg = self.bot.config
        number = cfg.channel_ids.get(POINTERS[wanted][0])
        if wanted is Wanted.GUIDE:
            number = cfg.server_guide_channel_id or number
        return guild.get_channel(number) if number else None

    async def _may_answer_in(self, channel: discord.abc.Messageable) -> bool:
        """Only where members talk, and never in the channels pointed to."""
        moderation: AIModerationCog | None = self.bot.get_cog("AIModerationCog")  # type: ignore[assignment]
        if moderation is None or not await moderation.is_public_chat(channel):
            return False
        assert isinstance(channel, (discord.abc.GuildChannel, discord.Thread))
        here = {channel.id, getattr(channel, "parent_id", None)}
        if any((target := self._channel(channel.guild, wanted)) is not None and target.id in here for wanted in Wanted):
            return False
        allowed = channel.permissions_for(channel.guild.me)
        return allowed.send_messages_in_threads if isinstance(channel, discord.Thread) else allowed.send_messages

    async def _ask_ai(self, text: str) -> Wanted | None:
        now = time.monotonic()
        while self._asked_ai and now - self._asked_ai[0] > 3600:
            self._asked_ai.popleft()
        model = getattr(self.bot, "groq_moderator", None)
        if model is None or len(self._asked_ai) >= AI_QUESTIONS_AN_HOUR:
            return None
        self._asked_ai.append(now)
        answer = await model.what_is_wanted(text)
        return next((wanted for wanted in Wanted if wanted.value == answer), None)

    async def _point(self, message: discord.Message, wanted: Wanted) -> None:
        assert message.guild is not None
        channel = self._channel(message.guild, wanted)
        if channel is None:
            log.warning("No channel is set for %s, so nobody can be shown it", POINTERS[wanted][0])
            return
        now = time.monotonic()
        self._pointed = {key: when for key, when in self._pointed.items() if now - when < QUIET_SECONDS}
        key = (message.guild.id, message.author.id, wanted)
        if key in self._pointed:
            return
        self._pointed[key] = now
        if wanted is Wanted.GUIDE:
            # Whoever asked for the guide needs no second pointer to it.
            await self._first_time(message)
        await self._reply(message, POINTERS[wanted][1].format(channel=channel.mention))

    async def _greet(self, message: discord.Message) -> None:
        """Show a newcomer the guide, once, after their first message."""
        assert message.guild is not None
        channel = self._channel(message.guild, Wanted.GUIDE)
        if channel is None or detect_language(message.content).actionable:
            return      # the language rule already has something to say to them
        if await self._first_time(message):
            await self._reply(message, WELCOME.format(channel=channel.mention))

    async def _first_time(self, message: discord.Message) -> bool:
        assert message.guild is not None
        return await self.bot.db.claim_event_once(f"shown-guide:{message.guild.id}:{message.author.id}")

    @staticmethod
    async def _reply(message: discord.Message, text: str) -> None:
        try:
            await message.reply(
                text,
                mention_author=True,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=[message.author], roles=False, replied_user=True
                ),
            )
        except discord.HTTPException as exc:
            log.debug("Could not answer in %s: %s", message.channel, exc)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(SignpostsCog(bot))
