"""Posts what members reach in the member-milestones channel, with a card.

Three things count: a new rank, a new achievement, and an achievement role that
the team gives out. The member is pinged, nobody else is.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands

from utils.cards import Card
from utils.member_cards import ACHIEVEMENTS, rank_up_card, unlocked_card
from utils.progression import PROGRESSION_RANKS
from utils.role_mutes import get_muted_role

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.milestones")

# Role on the server -> what it is for, and its emblem of the crest. The first
# column is a name that an achievement and its role share.
ACHIEVEMENT_ROLES: dict[str, tuple[str, str, str]] = {
    "Founding Member": ("founding_member", "Was here at the very beginning", "crest"),
    "Tournament Champion": ("tournament_champion", "Won a server tournament", "crest"),
    "Tournament Finalist": ("tournament_finalist", "Reached the final of a tournament", "gavels"),
    "Season Winner": ("season_winner", "Finished first in a full season", "crest"),
    "Undefeated": ("undefeated", "Won a run of debates without a loss", "scales"),
    "Best Argument": ("best_argument", "Made the strongest argument of the month", "book"),
    "Mind Changer": ("mind_changer", "Genuinely changed someone's mind", "globe"),
    "Top Contributor": ("top_contributor", "Outstanding help and activity", "scales"),
}


def _key(name: str) -> str:
    return "".join(char.casefold() for char in name if char.isalnum())


_ROLES = {_key(name): (name, *facts) for name, facts in ACHIEVEMENT_ROLES.items()}
_EMBLEMS = {code: emblem for code, _, _, emblem in ACHIEVEMENTS}


class MilestonesCog(commands.Cog):
    """New ranks and achievements, posted for everybody to see."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    # ------------------------------------------------------------------
    # What can happen
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_rank_reached(self, member: discord.Member, index: int) -> None:
        """Sent by the progression cog when somebody moves up."""
        # Ranks are never lost, but a role can be taken away and come back.
        if not await self.bot.db.claim_event_once(f"rank:{member.guild.id}:{member.id}:{index}"):
            return
        rank_name = PROGRESSION_RANKS[index][0]
        await self._post(
            member, f"{member.mention} ranked up! You are now **{rank_name}**.", rank_up_card(self.bot, member, index)
        )

    @commands.Cog.listener()
    async def on_achievement_unlocked(self, unlocked: dict[str, Any]) -> None:
        """Sent by the database when an achievement is written down."""
        guild = self.bot.get_guild(unlocked["guild_id"])
        member = guild.get_member(unlocked["user_id"]) if guild is not None else None
        if member is None or not await self._is_news(member, unlocked["code"]):
            return
        await self._post(
            member, f"{member.mention} got the achievement **{unlocked['title']}**!",
            unlocked_card(
                member, unlocked["title"], unlocked["description"], _EMBLEMS.get(unlocked["code"], "scales")
            ),
        )

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        """The team gave somebody one of the achievement roles."""
        if after.bot or before.roles == after.roles:
            return
        muted = get_muted_role(after.guild, self.bot.config)
        if muted is not None and muted in before.roles:
            return      # a mute ended, and all roles came back at once
        had = {role.id for role in before.roles}
        for role in after.roles:
            if role.id in had or _key(role.name) not in _ROLES:
                continue
            title, code, how, emblem = _ROLES[_key(role.name)]
            if await self._is_news(after, code):
                await self._post(
                    after, f"{after.mention} got the role **{title}**!", unlocked_card(after, title, how, emblem)
                )

    # ------------------------------------------------------------------
    # Telling everybody
    # ------------------------------------------------------------------

    async def _is_news(self, member: discord.Member, code: str) -> bool:
        """An achievement and its role often come together. One post is enough."""
        today = discord.utils.utcnow().date().isoformat()
        return await self.bot.db.claim_event_once(f"milestone:{member.guild.id}:{member.id}:{code}:{today}")

    async def _post(self, member: discord.Member, words: str, drawing: Awaitable[Card]) -> None:
        card = await drawing
        number = self.bot.config.member_milestones_channel_id
        channel = member.guild.get_channel(number) if number else None
        if not isinstance(channel, discord.TextChannel):
            log.warning("There is no member-milestones channel, so a milestone of %s was not posted", member.id)
            return
        try:
            await channel.send(
                words,
                **await card.payload(),
                allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
            )
        except discord.HTTPException as exc:
            log.warning("Could not post a milestone of %s: %s", member.id, exc)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(MilestonesCog(bot))
