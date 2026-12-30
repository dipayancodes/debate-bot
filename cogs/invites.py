"""Who invited whom: records every join, and lets staff look it up.

Joins are recorded from the moment the bot starts, whether or not the
invite-logs channel exists yet. See utils/invite_tracking.py for how an invite
is worked out and when the answer is an honest "not sure".
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import Colors, discord_ts
from utils.invite_tracking import (
    VANITY_CODE,
    attribute,
    combine,
    describe_source,
    left_over,
    used_invites,
)
from utils.registry import INVITE_LOGS

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.invites")

SETTLE_SECONDS = 2.0     # people joining within this window are looked at together
CARRY_SECONDS = 60.0     # how long to wait for a member whose use was already counted
NEW_ACCOUNT_DAYS = 7


def invite_row(invite: discord.Invite) -> dict[str, Any]:
    inviter = invite.inviter
    return {
        "code": invite.code,
        "uses": invite.uses or 0,
        "max_uses": invite.max_uses or 0,
        "inviter_id": inviter.id if inviter else None,
        "inviter_name": str(inviter) if inviter else None,
        "channel_id": getattr(invite.channel, "id", None),
        "expires_at": invite.expires_at.timestamp() if invite.expires_at else None,
    }


def duration_words(seconds: float) -> str:
    """"3 days", "2 hours": the largest unit is all anyone needs."""
    for size, unit in ((86400 * 365, "year"), (86400 * 30, "month"), (86400, "day"), (3600, "hour"), (60, "minute")):
        amount = int(seconds // size)
        if amount:
            return f"{amount} {unit}{'' if amount == 1 else 's'}"
    return "less than a minute"


@dataclass(slots=True)
class _GuildState:
    waiting: list[discord.Member] = field(default_factory=list)
    known: dict[str, dict[str, Any]] | None = None
    # Invites that were deleted moments ago; a one-use invite is deleted by
    # the very join it let in.
    deleted: dict[str, tuple[dict[str, Any], float]] = field(default_factory=dict)
    carry: dict[str, tuple[dict[str, Any], int]] = field(default_factory=dict)
    carry_count: int = 0
    carry_until: float = 0.0
    task: asyncio.Task[None] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class InvitesCog(commands.Cog):
    invites = app_commands.Group(
        name="invites",
        description="See who invited whom (staff only)",
        guild_only=True,
        default_permissions=discord.Permissions(manage_messages=True),
    )

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self._states: dict[int, _GuildState] = {}

    def _state(self, guild_id: int) -> _GuildState:
        return self._states.setdefault(guild_id, _GuildState())

    async def cog_unload(self) -> None:
        for state in self._states.values():
            if state.task is not None:
                state.task.cancel()

    # ------------------------------------------------------------------
    # Counting uses
    # ------------------------------------------------------------------

    async def _read_invites(self, guild: discord.Guild) -> dict[str, dict[str, Any]] | None:
        try:
            current = {invite.code: invite_row(invite) for invite in await guild.invites()}
            if "VANITY_URL" in guild.features:
                vanity = await guild.vanity_invite()
                if vanity is not None:
                    current[VANITY_CODE] = {
                        "code": VANITY_CODE, "uses": vanity.uses or 0, "max_uses": 0,
                        "inviter_id": None, "inviter_name": None, "channel_id": None, "expires_at": None,
                    }
            return current
        except discord.Forbidden:
            log.warning("Invites cannot be read in guild %s: the bot needs Manage Server", guild.id)
        except discord.HTTPException as exc:
            log.warning("Could not read the invites of guild %s: %s", guild.id, exc)
        return None

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # Also runs after a long connection drop, when members may have come
        # and gone without the bot being told.
        for guild in self.bot.guilds:
            try:
                await self._catch_up(guild, self._state(guild.id))
            except Exception:
                log.exception("Could not prepare invite tracking for guild %s", guild.id)

    async def _catch_up(self, guild: discord.Guild, state: _GuildState) -> None:
        """Read the counts, and account for anyone who came or went meanwhile."""
        async with state.lock:
            before, taken_at = await self.bot.db.get_invite_snapshot(guild.id)
            after = await self._read_invites(guild)
            if after is None:
                return
            state.known = after
            missed: list[discord.Member] = []
            if taken_at is not None:
                about_to_be_handled = {member.id for member in state.waiting}
                for member in guild.members:
                    if member.joined_at is None or member.joined_at.timestamp() <= taken_at:
                        continue
                    if member.id in about_to_be_handled:
                        continue
                    visits = await self.bot.db.get_member_joins(guild.id, member.id)
                    if not visits or visits[0]["joined_at"] < member.joined_at.timestamp() - 5:
                        missed.append(member)
                people = [member for member in missed if not member.bot]
                used = used_invites(before, after, now=time.time())
                for member in missed:
                    await self._record_and_post(member, len(people), used, while_away=True)
            await self.bot.db.save_invite_snapshot(guild.id, list(after.values()))
        log.info(
            "Invite tracking ready for guild %s: %d invite(s), %d member(s) joined while the bot was off",
            guild.id, len(after), len(missed),
        )

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        guild = invite.guild
        if not isinstance(guild, discord.Guild):
            return
        state = self._state(guild.id)
        if state.known is not None:
            state.known[invite.code] = invite_row(invite)
            await self.bot.db.save_invite_snapshot(guild.id, list(state.known.values()))

        maker = invite.inviter.mention if invite.inviter else "Somebody"
        limit = f"{invite.max_uses} use(s)" if invite.max_uses else "no limit on uses"
        ends = f"ends {discord_ts(invite.expires_at.timestamp())}" if invite.expires_at else "never ends"
        where = f" for <#{invite.channel.id}>" if invite.channel else ""
        self._post(guild, discord.Embed(
            description=f"🔗 {maker} made the invite `{invite.code}`{where}\n{limit}, {ends}",
            color=Colors.INFO, timestamp=discord.utils.utcnow(),
        ))

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        guild = invite.guild
        if not isinstance(guild, discord.Guild):
            return
        state = self._state(guild.id)
        row = state.known.pop(invite.code, None) if state.known is not None else None
        if row is None:
            return
        state.deleted[invite.code] = (row, time.time())
        # Give a join that used it up the chance to be matched first.
        await asyncio.sleep(SETTLE_SECONDS * 2)
        entry = await self._who_deleted(guild, invite.code)
        by = f" by <@{entry.user_id}>" if entry is not None and entry.user_id else ""
        owner = f"<@{row['inviter_id']}>" if row["inviter_id"] else "somebody"
        spent = state.deleted.pop(invite.code, None) is None
        what = "used up and closed" if spent else f"deleted{by}"
        self._post(guild, discord.Embed(
            description=f"🗑️ The invite `{invite.code}` was {what}\nMade by {owner}, used {row['uses'] + spent} time(s)",
            color=Colors.NEUTRAL, timestamp=discord.utils.utcnow(),
        ))

    async def _who_deleted(self, guild: discord.Guild, code: str) -> discord.AuditLogEntry | None:
        logs = self.bot.get_cog("ServerLogsCog")
        finder = getattr(logs, "find_entry", None)
        if finder is None:
            return None
        return await finder(
            guild, (discord.AuditLogAction.invite_delete,), wait=0,
            check=lambda entry: getattr(entry.before, "code", None) == code,
        )

    # ------------------------------------------------------------------
    # Joining
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        state = self._state(member.guild.id)
        state.waiting.append(member)
        if state.task is None or state.task.done():
            state.task = asyncio.create_task(self._settle(member.guild, state))

    async def _settle(self, guild: discord.Guild, state: _GuildState) -> None:
        while state.waiting:
            await asyncio.sleep(SETTLE_SECONDS)
            batch, state.waiting = state.waiting, []
            try:
                await self._process(guild, state, batch)
            except Exception:
                log.exception("Could not work out how %d member(s) joined", len(batch))

    async def _process(self, guild: discord.Guild, state: _GuildState, batch: list[discord.Member]) -> None:
        async with state.lock:
            now = time.time()
            after = await self._read_invites(guild)
            used: dict[str, tuple[dict[str, Any], int]] = {}
            if after is not None and state.known is not None:
                before = dict(state.known)
                # Deleted a moment ago: possibly by this very join.
                for code, (row, when) in list(state.deleted.items()):
                    if now - when <= SETTLE_SECONDS * 3:
                        before[code] = row
                used = used_invites(before, after, now=now)
            available = sum(times for _, times in used.values())
            if state.carry and now < state.carry_until:
                available += state.carry_count
                used = combine(state.carry, used)
            if after is not None:
                state.known = after
                await self.bot.db.save_invite_snapshot(guild.id, list(after.values()))

            people = [member for member in batch if not member.bot]
            if people:
                state.carry, state.carry_count = left_over(len(people), used, available)
                state.carry_until = now + CARRY_SECONDS
            for code in used:
                state.deleted.pop(code, None)
            for member in batch:
                await self._record_and_post(member, len(people), used)

    async def _record_and_post(
        self,
        member: discord.Member,
        joiners: int,
        used: dict[str, tuple[dict[str, Any], int]],
        *,
        while_away: bool = False,
    ) -> None:
        guild = member.guild
        joined_at = member.joined_at.timestamp() if member.joined_at else time.time()
        fields: dict[str, Any]
        if member.bot:
            fields = {"source": "bot", **await self._who_added(guild, member)}
        else:
            result = attribute(joiners, used)
            invite = result.invite or {}
            fields = {
                "source": result.source,
                "invite_code": invite.get("code") if result.source == "invite" else None,
                "inviter_id": invite.get("inviter_id"),
                "inviter_name": invite.get("inviter_name"),
                "invite_channel_id": invite.get("channel_id"),
                "candidates": [
                    {"code": item["code"], "inviter_id": item.get("inviter_id")} for item in result.candidates
                ],
            }
        row = await self.bot.db.record_member_join(
            guild_id=guild.id, user_id=member.id, user_name=str(member), joined_at=joined_at, **fields
        )
        self._post(guild, await self.join_embed(member, row, while_away=while_away))

    async def _who_added(self, guild: discord.Guild, member: discord.Member) -> dict[str, Any]:
        logs = self.bot.get_cog("ServerLogsCog")
        finder = getattr(logs, "find_entry", None)
        if finder is None:
            return {}
        entry = await finder(guild, (discord.AuditLogAction.bot_add,), target_id=member.id, wait=2)
        if entry is None or entry.user_id is None:
            return {}
        return {"inviter_id": entry.user_id, "inviter_name": str(entry.user or entry.user_id)}

    async def join_embed(
        self, member: discord.Member, row: dict[str, Any], *, while_away: bool = False
    ) -> discord.Embed:
        lines = [f"📥 {member.mention} joined" + (" while the bot was off" if while_away else "")]
        lines.append(f"**Invited by:** {describe_source(row)}")
        if row["source"] == "invite" and row["inviter_id"]:
            brought = await self.bot.db.get_invited_members(member.guild.id, int(row["inviter_id"]))
            here = sum(1 for item in brought if item["left_at"] is None)
            lines.append(f"**<@{row['inviter_id']}> has brought in:** {len(brought)} ({here} still here)")
        created = member.created_at.timestamp()
        lines.append(f"**Account made:** {discord_ts(created, 'D')} ({discord_ts(created)})")
        if time.time() - created < NEW_ACCOUNT_DAYS * 86400:
            lines.append("⚠️ This account is very new")
        visits = len(await self.bot.db.get_member_joins(member.guild.id, member.id))
        if visits > 1:
            lines.append(f"**Visit number:** {visits}")
        embed = discord.Embed(
            description="\n".join(lines), color=Colors.SUCCESS, timestamp=discord.utils.utcnow()
        )
        embed.set_author(name=str(member), icon_url=member.display_avatar.url)
        embed.set_footer(text=f"ID {member.id} · {member.guild.member_count} members now")
        return embed

    # ------------------------------------------------------------------
    # Leaving
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent) -> None:
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        user = payload.user
        visits = await self.bot.db.get_member_joins(guild.id, user.id)
        await self.bot.db.mark_member_left(guild.id, user.id)
        if guild.me is not None and user.id == guild.me.id:
            return

        how = "left"
        logs = self.bot.get_cog("ServerLogsCog")
        finder = getattr(logs, "find_entry", None)
        if finder is not None and self._logging(guild):
            entry = await finder(
                guild, (discord.AuditLogAction.kick, discord.AuditLogAction.ban), target_id=user.id, wait=2
            )
            if entry is not None:
                verb = "kicked" if entry.action is discord.AuditLogAction.kick else "banned"
                how = f"was {verb} by <@{entry.user_id}>"

        joined = getattr(user, "joined_at", None)
        since = joined.timestamp() if joined else (visits[0]["joined_at"] if visits else None)
        lines = [f"📤 {user.mention} {how}"]
        if since:
            lines.append(f"**Stayed:** {duration_words(time.time() - since)} (joined {discord_ts(since, 'D')})")
        lines.append(f"**Invited by:** {describe_source(visits[0] if visits else None)}")
        embed = discord.Embed(
            description="\n".join(lines), color=Colors.WARNING, timestamp=discord.utils.utcnow()
        )
        embed.set_author(name=str(user), icon_url=user.display_avatar.url)
        embed.set_footer(text=f"ID {user.id} · {guild.member_count} members now")
        self._post(guild, embed)

    def _logging(self, guild: discord.Guild) -> bool:
        return self.bot.registry.id(guild.id, INVITE_LOGS) is not None

    def _post(self, guild: discord.Guild, embed: discord.Embed) -> None:
        self.bot.log_hub.push(guild, INVITE_LOGS, embed)

    # ------------------------------------------------------------------
    # /invites
    # ------------------------------------------------------------------

    @invites.command(name="who", description="Who invited this member, and with which invite")
    @app_commands.describe(member="The member to look up")
    @app_commands.checks.has_permissions(manage_messages=True)
    async def who_cmd(self, interaction: discord.Interaction, member: discord.User) -> None:
        assert interaction.guild is not None
        visits = await self.bot.db.get_member_joins(interaction.guild.id, member.id)
        embed = discord.Embed(title=f"How {member} joined", color=Colors.INFO)
        embed.set_thumbnail(url=member.display_avatar.url)
        if not visits:
            embed.description = (
                "There is no record. They joined before tracking started, or they were never a member."
            )
        else:
            blocks = []
            for visit in visits[:5]:
                left = f", left {discord_ts(visit['left_at'], 'D')}" if visit["left_at"] else ""
                blocks.append(
                    f"**{discord_ts(visit['joined_at'], 'f')}**{left}\nInvited by: {describe_source(visit)}"
                )
            embed.description = "\n\n".join(blocks)
            if len(visits) > 5:
                embed.set_footer(text=f"Showing the latest 5 of {len(visits)} visits")
        await self._answer(interaction, embed)

    @invites.command(name="by", description="Everyone this member has invited")
    @app_commands.describe(member="The member who did the inviting")
    @app_commands.checks.has_permissions(manage_messages=True)
    async def by_cmd(self, interaction: discord.Interaction, member: discord.User) -> None:
        assert interaction.guild is not None
        people = await self.bot.db.get_invited_members(interaction.guild.id, member.id)
        here = [person for person in people if person["left_at"] is None]
        embed = discord.Embed(title=f"Invited by {member}", color=Colors.INFO)
        if not people:
            embed.description = "Nobody since tracking started."
        else:
            lines: list[str] = []
            for person in people:
                gone = "" if person["left_at"] is None else " · left"
                line = f"<@{person['user_id']}> ({person['user_name']}) · {discord_ts(person['joined_at'], 'D')}{gone}"
                if sum(map(len, lines)) + len(lines) + len(line) > 3700:
                    lines.append(f"… and {len(people) - len(lines)} more")
                    break
                lines.append(line)
            embed.description = f"**{len(people)}** member(s), **{len(here)}** still here\n\n" + "\n".join(lines)
        await self._answer(interaction, embed)

    @invites.command(name="top", description="The members who have invited the most people")
    @app_commands.checks.has_permissions(manage_messages=True)
    async def top_cmd(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        rows = await self.bot.db.get_top_inviters(interaction.guild.id)
        embed = discord.Embed(title="Top inviters", color=Colors.INFO)
        embed.description = "\n".join(
            f"**{place}.** <@{row['inviter_id']}> · {row['total']} invited, {row['still_here']} still here"
            for place, row in enumerate(rows, start=1)
        ) or "Nobody has joined with an invite since tracking started."
        await self._answer(interaction, embed)

    @staticmethod
    async def _answer(interaction: discord.Interaction, embed: discord.Embed) -> None:
        await interaction.response.send_message(
            embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(InvitesCog(bot))
