"""Invite tracking: announce who invited each member, on join and on leave.

How attribution works
---------------------
Discord does not tell you which invite a member used. The standard technique is
to keep a snapshot of every invite's use count and diff it when someone joins:
whichever code went up by one is the code they used.

Three outcomes are possible, and all three are reported:

* ``invite``  - a normal invite, so the creator is named.
* ``vanity``  - the guild's vanity URL, which has no creator.
* ``unknown`` - no counter moved. This genuinely happens: Server Discovery,
  joining through a bot's OAuth flow, a widget join, or a counter that changed
  while the bot was offline. It is reported honestly rather than guessed at.

Bots added through OAuth are attributed from the audit log instead, since they
never consume an invite.

Requires the **Manage Server** permission to read invites at all.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.invites")

VANITY_SENTINEL = "__vanity__"


def _invite_payload(invite: discord.Invite) -> dict[str, Any]:
    """Flatten an Invite into the shape the cache table stores."""
    inviter = invite.inviter
    channel = invite.channel
    return {
        "code": invite.code,
        "uses": invite.uses or 0,
        "inviter_id": inviter.id if inviter else None,
        "inviter_name": str(inviter) if inviter else None,
        "channel_id": getattr(channel, "id", None),
        "max_uses": invite.max_uses or 0,
        "expires_at": invite.expires_at.timestamp() if invite.expires_at else None,
    }


def describe_source(record: dict[str, Any] | None) -> str:
    """One human-readable line naming who is responsible for a join."""
    if not record:
        return "**Invited by:** unknown — no record of how they joined"

    source = str(record.get("source") or "unknown")
    code = record.get("invite_code")
    inviter_id = record.get("inviter_id")
    inviter_name = record.get("inviter_name") or "unknown"

    if source == "vanity":
        label = "the server's **vanity link**" + (f" (`discord.gg/{code}`)" if code else "")
        return f"**Invited by:** {label} — nobody gets the credit for a vanity join"
    if source == "bot_oauth":
        if inviter_id:
            return f"**Added by:** <@{inviter_id}> — {inviter_name} (`{inviter_id}`) via OAuth"
        return "**Added by:** unknown — added through OAuth"
    if source == "invite" and inviter_id:
        return f"**Invited by:** <@{inviter_id}> — {inviter_name} (`{inviter_id}`)"
    if source == "invite":
        return f"**Invited by:** an invite with no recorded creator (`{code}`)"
    return (
        "**Invited by:** could not be determined — this happens with Server "
        "Discovery, widget joins, or invites used while the bot was offline"
    )


class InvitesCog(commands.Cog):
    """Posts join and leave notices naming the inviter."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        # One lock per guild: two simultaneous joins must not interleave the
        # read-diff-refresh cycle, or both would be attributed to one invite.
        self._locks: dict[int, asyncio.Lock] = {}
        self._primed: set[int] = set()

    def _lock(self, guild_id: int) -> asyncio.Lock:
        return self._locks.setdefault(guild_id, asyncio.Lock())

    # ------------------------------------------------------------------
    # Cache maintenance
    # ------------------------------------------------------------------

    async def _fetch_invites(self, guild: discord.Guild) -> dict[str, dict[str, Any]] | None:
        """Current invite snapshot, or None when the bot cannot read invites."""
        me = guild.me
        if me is None or not me.guild_permissions.manage_guild:
            log.warning(
                "Cannot track invites in guild %s: the bot lacks Manage Server", guild.id
            )
            return None
        try:
            invites = await guild.invites()
        except discord.Forbidden:
            log.warning("Invite list forbidden in guild %s", guild.id)
            return None
        except discord.HTTPException as exc:
            log.warning("Could not fetch invites for guild %s: %s", guild.id, exc)
            return None

        snapshot = {inv.code: _invite_payload(inv) for inv in invites}

        if "VANITY_URL" in guild.features:
            try:
                vanity = await guild.vanity_invite()
            except (discord.Forbidden, discord.HTTPException):
                vanity = None
            if vanity is not None:
                snapshot[VANITY_SENTINEL] = {
                    "code": vanity.code,
                    "uses": vanity.uses or 0,
                    "inviter_id": None,
                    "inviter_name": None,
                    "channel_id": None,
                    "max_uses": 0,
                    "expires_at": None,
                }
        return snapshot

    async def prime_guild(self, guild: discord.Guild) -> bool:
        snapshot = await self._fetch_invites(guild)
        if snapshot is None:
            return False
        await self.bot.db.replace_invite_cache(guild.id, list(snapshot.values()))
        self._primed.add(guild.id)
        log.info("Primed %d invite(s) for guild %s", len(snapshot), guild.id)
        # Report the destination at startup: a configured-but-unreachable
        # channel would otherwise drop every notice without a trace.
        try:
            usable, explanation = await self.describe_log_channel(guild)
            plain = re.sub(r"[*`]", "", explanation)
            if usable:
                log.info("Invite notices for guild %s post to %s", guild.id, plain)
            else:
                log.warning("Invite notices for guild %s are NOT posting: %s", guild.id, plain)
        except Exception:  # diagnosis must never break priming
            log.exception("Could not check the invite log channel for guild %s", guild.id)
        return True

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        for guild in self.bot.guilds:
            if guild.id not in self._primed:
                await self.prime_guild(guild)

    @commands.Cog.listener()
    async def on_guild_available(self, guild: discord.Guild) -> None:
        await self.prime_guild(guild)

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite) -> None:
        if invite.guild is None:
            return
        await self.bot.db.upsert_cached_invite(invite.guild.id, _invite_payload(invite))

    @commands.Cog.listener()
    async def on_invite_delete(self, invite: discord.Invite) -> None:
        if invite.guild is None:
            return
        await self.bot.db.delete_cached_invite(invite.guild.id, invite.code)

    # ------------------------------------------------------------------
    # Attribution
    # ------------------------------------------------------------------

    async def _resolve_bot_adder(self, guild: discord.Guild, bot_id: int) -> dict[str, Any] | None:
        """A bot consumes no invite; the audit log records who authorised it."""
        me = guild.me
        if me is None or not me.guild_permissions.view_audit_log:
            return None
        try:
            async for entry in guild.audit_logs(limit=8, action=discord.AuditLogAction.bot_add):
                target = entry.target
                if target is not None and target.id == bot_id and entry.user is not None:
                    return {"inviter_id": entry.user.id, "inviter_name": str(entry.user)}
        except (discord.Forbidden, discord.HTTPException):
            return None
        return None

    async def attribute_join(self, member: discord.Member) -> dict[str, Any]:
        """Work out which invite a member used and persist the answer."""
        guild = member.guild
        async with self._lock(guild.id):
            before = await self.bot.db.get_invite_cache(guild.id)
            after = await self._fetch_invites(guild)

            if after is None:
                return await self.bot.db.record_member_invite(
                    guild_id=guild.id, user_id=member.id, source="unknown"
                )

            used: dict[str, Any] | None = None
            for code, entry in after.items():
                previous = before.get(code)
                if previous is None:
                    # A brand-new code already showing a use was almost
                    # certainly created and used before the cache caught up.
                    if entry["uses"] > 0:
                        used = entry
                        break
                    continue
                if entry["uses"] > int(previous["uses"]):
                    used = entry
                    break

            if used is None:
                # A single-use invite is deleted the moment it is consumed, so it
                # vanishes from the new snapshot entirely.
                vanished = [
                    before[code]
                    for code in before
                    if code not in after and code != VANITY_SENTINEL
                ]
                if len(vanished) == 1:
                    used = dict(vanished[0])
                    used["uses"] = int(used.get("uses") or 0) + 1

            await self.bot.db.replace_invite_cache(guild.id, list(after.values()))

            if used is None and member.bot:
                adder = await self._resolve_bot_adder(guild, member.id)
                return await self.bot.db.record_member_invite(
                    guild_id=guild.id,
                    user_id=member.id,
                    source="bot_oauth",
                    inviter_id=(adder or {}).get("inviter_id"),
                    inviter_name=(adder or {}).get("inviter_name"),
                )

            if used is None:
                return await self.bot.db.record_member_invite(
                    guild_id=guild.id, user_id=member.id, source="unknown"
                )

            is_vanity = used.get("inviter_id") is None and used["code"] == after.get(
                VANITY_SENTINEL, {}
            ).get("code")
            return await self.bot.db.record_member_invite(
                guild_id=guild.id,
                user_id=member.id,
                source="vanity" if is_vanity else "invite",
                invite_code=used["code"],
                inviter_id=used.get("inviter_id"),
                inviter_name=used.get("inviter_name"),
                invite_channel_id=used.get("channel_id"),
            )

    # ------------------------------------------------------------------
    # Announcements
    # ------------------------------------------------------------------

    def _log_channel(self, guild: discord.Guild) -> discord.TextChannel | discord.Thread | None:
        """Resolve the configured log channel from cache, or None.

        Kept synchronous and cache-only so the join/leave hot path never makes
        an API call. ``describe_log_channel`` does the slower, precise
        diagnosis for the commands that report configuration problems.
        """
        channel, _reason = self._resolve_cached(guild)
        return channel

    def _resolve_cached(
        self, guild: discord.Guild
    ) -> tuple[discord.TextChannel | discord.Thread | None, str]:
        """Return ``(channel, reason)`` where reason explains any failure.

        ``guild.get_channel`` never returns threads, so threads are looked up
        separately -- otherwise a thread ID silently resolves to nothing.
        """
        channel_id = self.bot.config.invite_log_channel_id
        if not channel_id:
            return None, "not_configured"

        found: Any = guild.get_channel(channel_id) or guild.get_thread(channel_id)
        if found is None:
            # Absent from cache. Either the channel does not exist, or the bot
            # has no View Channel permission on it -- an invisible channel is
            # never sent to us at all, so the two look identical from here.
            return None, "not_visible"
        if not isinstance(found, (discord.TextChannel, discord.Thread)):
            return None, f"wrong_type:{type(found).__name__}"
        return found, "ok"

    async def describe_log_channel(self, guild: discord.Guild) -> tuple[bool, str]:
        """Diagnose the log channel precisely. Returns ``(usable, explanation)``.

        Falls back to an API fetch when the cache misses, which separates "the
        channel does not exist" from "the bot cannot see it" -- the single most
        common cause of a configured-but-silent invite log.
        """
        channel_id = self.bot.config.invite_log_channel_id
        if not channel_id:
            return False, (
                "no channel is configured \u2014 set `INVITE_LOG_CHANNEL_ID` in `.env` "
                "and restart the bot"
            )

        channel, reason = self._resolve_cached(guild)
        if reason == "ok" and channel is not None:
            perms = channel.permissions_for(guild.me)
            missing = [
                name
                for name, ok in (
                    ("View Channel", perms.view_channel),
                    ("Send Messages", perms.send_messages),
                )
                if not ok
            ]
            if missing:
                return False, (
                    f"{channel.mention} is configured, but the bot is missing "
                    f"**{'** and **'.join(missing)}** there"
                )
            return True, channel.mention

        if reason.startswith("wrong_type"):
            kind = reason.split(":", 1)[1]
            return False, (
                f"`{channel_id}` is a **{kind}**, not a text channel or thread \u2014 "
                "notices cannot be posted there"
            )

        # Cache miss: ask the API which of the two causes it is.
        try:
            fetched = await self.bot.fetch_channel(channel_id)
        except discord.Forbidden:
            return False, (
                f"channel `{channel_id}` exists but the bot cannot see it \u2014 grant it "
                "**View Channel** and **Send Messages** there"
            )
        except discord.NotFound:
            return False, (
                f"channel `{channel_id}` does not exist \u2014 check "
                "`INVITE_LOG_CHANNEL_ID` in `.env`"
            )
        except discord.HTTPException as exc:
            return False, f"channel `{channel_id}` could not be checked ({exc.__class__.__name__})"

        guild_of = getattr(fetched, "guild", None)
        if guild_of is not None and guild_of.id != guild.id:
            return False, (
                f"channel `{channel_id}` belongs to a different server "
                f"(**{guild_of.name}**) \u2014 check `INVITE_LOG_CHANNEL_ID`"
            )
        return False, (
            f"channel `{channel_id}` is not usable as an invite log "
            f"(resolved to a **{type(fetched).__name__}**)"
        )

    async def _post(self, guild: discord.Guild, content: str) -> None:
        channel, reason = self._resolve_cached(guild)
        if channel is None:
            if reason == "not_configured":
                log.debug("No invite log channel configured for guild %s", guild.id)
            else:
                # Configured but unusable -- warn, or this failure is invisible.
                log.warning(
                    "Invite log channel %s unusable for guild %s (%s); notice dropped",
                    self.bot.config.invite_log_channel_id, guild.id, reason,
                )
            return
        try:
            await channel.send(
                content[:2000],
                allowed_mentions=discord.AllowedMentions.none(),
                suppress_embeds=True,
            )
        except discord.HTTPException:
            log.exception("Could not post an invite notice in guild %s", guild.id)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        record = await self.attribute_join(member)
        await self._post(member.guild, self.build_join_message(member, record))

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member | discord.User) -> None:
        guild = getattr(member, "guild", None)
        if guild is None:
            return
        record = await self.bot.db.mark_member_left(guild.id, member.id)
        await self._post(guild, await self.build_leave_message(member, record))

    def build_join_message(
        self, member: discord.Member | discord.User, record: dict[str, Any] | None
    ) -> str:
        created = getattr(member, "created_at", None)
        lines = [
            f"📥 **{discord.utils.escape_markdown(str(member))}** joined the server.",
            f"> **Member:** {member.mention} · `{member.id}`",
        ]
        nick = getattr(member, "nick", None)
        display = getattr(member, "display_name", None)
        if nick:
            lines.append(f"> **Nickname:** {discord.utils.escape_markdown(nick)}")
        elif display and display != str(member):
            lines.append(f"> **Display name:** {discord.utils.escape_markdown(display)}")
        if created is not None:
            lines.append(
                f"> **Account created:** <t:{int(created.timestamp())}:D> "
                f"(<t:{int(created.timestamp())}:R>)"
            )
        if getattr(member, "bot", False):
            lines.append("> **Type:** bot application")

        lines.append(f"> {describe_source(record)}")
        if record and record.get("invite_code") and record.get("source") == "invite":
            channel_id = record.get("invite_channel_id")
            target = f" → <#{channel_id}>" if channel_id else ""
            lines.append(f"> **Invite used:** `discord.gg/{record['invite_code']}`{target}")
        if record and int(record.get("join_count") or 1) > 1:
            lines.append(f"> **Note:** this is join #{record['join_count']} for this member")

        guild = getattr(member, "guild", None)
        if guild is not None and guild.member_count:
            lines.append(f"> **Members now:** {guild.member_count}")
        return "\n".join(lines)

    async def build_leave_message(
        self, member: discord.Member | discord.User, record: dict[str, Any] | None
    ) -> str:
        guild = getattr(member, "guild", None)
        lines = [
            f"📤 **{discord.utils.escape_markdown(str(member))}** left the server.",
            f"> **Member:** {member.mention} · `{member.id}`",
        ]
        nick = getattr(member, "nick", None)
        if nick:
            lines.append(f"> **Nickname:** {discord.utils.escape_markdown(nick)}")

        joined = getattr(member, "joined_at", None)
        joined_ts = joined.timestamp() if joined else (record or {}).get("joined_at")
        if joined_ts:
            lines.append(
                f"> **Joined:** <t:{int(joined_ts)}:D> (<t:{int(joined_ts)}:R>)"
            )

        lines.append(f"> {describe_source(record).replace('Invited by:', 'Was invited by:', 1)}")
        if record and record.get("invite_code") and record.get("source") == "invite":
            lines.append(f"> **Invite used:** `discord.gg/{record['invite_code']}`")

        inviter_id = (record or {}).get("inviter_id")
        if inviter_id and guild is not None:
            tally = await self.bot.db.count_invites_by(guild.id, int(inviter_id))
            lines.append(
                f"> **That inviter's record:** {tally['total']} invited · "
                f"{tally['still_here']} still here · {tally['left']} left"
            )

        roles = [r.mention for r in getattr(member, "roles", []) if not r.is_default()]
        if roles:
            shown = ", ".join(roles[:6]) + (" …" if len(roles) > 6 else "")
            lines.append(f"> **Roles held:** {shown}")

        if guild is not None and guild.member_count:
            lines.append(f"> **Members now:** {guild.member_count}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    @app_commands.command(
        name="inviteinfo",
        description="Show how a member joined and who invited them",
    )
    @app_commands.describe(member="The member to look up (defaults to you)")
    @app_commands.guild_only()
    async def inviteinfo_cmd(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        assert interaction.guild is not None
        target = member or interaction.user
        record = await self.bot.db.get_member_invite(interaction.guild.id, target.id)
        tally = await self.bot.db.count_invites_by(interaction.guild.id, target.id)

        lines = [
            f"**{discord.utils.escape_markdown(str(target))}** · `{target.id}`",
            f"> {describe_source(record)}",
        ]
        if record and record.get("invite_code"):
            lines.append(f"> **Invite used:** `discord.gg/{record['invite_code']}`")
        if record and record.get("joined_at"):
            lines.append(f"> **Joined:** <t:{int(record['joined_at'])}:R>")
        if not record:
            lines.append(
                "> Nothing recorded — they joined before invite tracking was switched on."
            )
        lines.append(
            f"> **They have invited:** {tally['total']} member(s) · "
            f"{tally['still_here']} still here · {tally['left']} left"
        )
        await interaction.response.send_message(
            "\n".join(lines),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
            suppress_embeds=True,
        )

    @app_commands.command(
        name="invitesync",
        description="Re-read this server's invites and rebuild the tracking cache",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def invitesync_cmd(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        ok = await self.prime_guild(interaction.guild)
        if not ok:
            await interaction.followup.send(
                "Could not read this server's invites. The bot needs the "
                "**Manage Server** permission for invite tracking to work.",
                ephemeral=True,
            )
            return
        cache = await self.bot.db.get_invite_cache(interaction.guild.id)
        usable, explanation = await self.describe_log_channel(interaction.guild)
        if usable:
            tail = f"Join and leave notices post to {explanation}."
        else:
            tail = f"\u26a0\ufe0f Notices are **not** being posted: {explanation}."
        await interaction.followup.send(
            f"Cached **{len(cache)}** invite(s). {tail}",
            ephemeral=True,
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(InvitesCog(bot))
