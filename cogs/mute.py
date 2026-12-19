"""Persistent role-based mute, ban, and visibility configuration commands."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.embeds import Colors, make_embed
from utils.mod_actions import (
    get_user_lock,
    post_bot_log,
    post_mod_log_embed,
    resolve_log_channel,
    send_ban_dm,
    send_role_mute_dm,
)
from utils.role_mutes import (
    RoleMuteError,
    apply_role_mute,
    get_muted_role,
    reapply_role_mute,
    restore_role_mute,
)

log = logging.getLogger("debate_bot.mute")


class MuteCog(commands.Cog):
    """Moderator commands and restart-safe role-mute lifecycle handling."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._audited_guilds: set[int] = set()

    async def cog_load(self) -> None:
        self.expire_role_mutes.start()

    async def cog_unload(self) -> None:
        self.expire_role_mutes.cancel()

    mute_group = app_commands.Group(
        name="mute", description="Apply the server Muted role or configure its visibility"
    )

    @tasks.loop(seconds=30)
    async def expire_role_mutes(self) -> None:
        try:
            await self.bot.db.expire_mute_strikes()
            for entry in await self.bot.db.get_expired_muted_members():
                guild = self.bot.get_guild(entry["guild_id"])
                if guild is None:
                    continue
                async with get_user_lock(guild.id, entry["user_id"]):
                    expiry = await self.bot.db.get_muted_member_expiry(guild.id, entry["user_id"])
                    if expiry is None or expiry > time.time():
                        continue
                    member = guild.get_member(entry["user_id"])
                    if member is None:
                        try:
                            member = await guild.fetch_member(entry["user_id"])
                        except discord.NotFound:
                            # Keep the active snapshot so a rejoining member can be restored.
                            continue
                        except discord.HTTPException:
                            continue
                    try:
                        restored, skipped = await restore_role_mute(
                            self.bot.db,
                            guild,
                            member,
                            reason="The 24-hour role mute expired",
                            config=self.bot.config,
                        )
                    except RoleMuteError as exc:
                        await post_bot_log(
                            self.bot,
                            guild,
                            title="⚠️ Automatic Unmute Failed",
                            description=f"Could not restore {member.mention} (`{member.id}`): {exc}",
                        )
                        continue
                    if restored:
                        await self.bot.db.record_moderation_action(
                            guild_id=guild.id,
                            user_id=member.id,
                            action="unmute",
                            reason="The 24-hour role mute expired",
                            moderator_id=self.bot.user.id if self.bot.user else None,
                            source="timer",
                        )
                        await self._log_unmute(guild, member, "The 24-hour role mute expired", None)
                    if skipped:
                        log.warning(
                            "Expired mute for %s in %s; roles no longer assignable were skipped: %s",
                            member.id,
                            guild.id,
                            ", ".join(skipped),
                        )
        except Exception:
            log.exception("Role-mute expiry task failed")

    @expire_role_mutes.before_loop
    async def before_expire_role_mutes(self) -> None:
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        for guild in self.bot.guilds:
            if guild.id in self._audited_guilds:
                continue
            self._audited_guilds.add(guild.id)
            await self._audit_muted_permissions(guild)

    async def _audit_muted_permissions(self, guild: discord.Guild) -> None:
        role = get_muted_role(guild, self.bot.config)
        if role is None:
            await post_bot_log(
                self.bot,
                guild,
                title="⚠️ Muted Role Missing",
                description="The configured Muted role could not be found. Role mutes are unavailable.",
            )
            return
        # Only genuinely exposed channels are worth reporting, and only to the
        # log file -- this used to post a wall of text to #bot-logs on every
        # restart, nearly all of it spurious:
        #
        #   * It ignored View Channel. /mute config denies View Channel on every
        #     channel, and a member who cannot see a channel cannot post in it,
        #     so a missing send_messages deny there is not a gap.
        #   * It checked voice permissions on text channels and vice versa. An
        #     unset permission reads as "not denied", so every text channel was
        #     flagged for `stream` and `speak`, which mean nothing there.
        text_perms = (
            "send_messages",
            "send_messages_in_threads",
            "create_public_threads",
            "create_private_threads",
            "add_reactions",
        )
        voice_perms = ("speak", "stream")

        exposed: list[str] = []
        for channel in guild.channels:
            overwrite = channel.overwrites_for(role)
            if overwrite.view_channel is False:
                continue  # invisible to the Muted role; nothing to escape through
            if isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
                relevant = voice_perms
            elif isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
                relevant = text_perms
            else:
                continue  # categories inherit to their children; nothing to say here
            if any(getattr(overwrite, name, None) is not False for name in relevant):
                exposed.append(f"{channel.name} ({channel.id})")

        if exposed:
            log.warning(
                "Muted role is not silenced in %d visible channel(s) in guild %s: %s%s. "
                "Run /mute config to hide channels from the Muted role.",
                len(exposed),
                guild.id,
                ", ".join(exposed[:10]),
                f" (+{len(exposed) - 10} more)" if len(exposed) > 10 else "",
            )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        expiry = await self.bot.db.get_muted_member_expiry(member.guild.id, member.id)
        if expiry is None:
            return
        async with get_user_lock(member.guild.id, member.id):
            try:
                if expiry <= time.time():
                    restored, skipped = await restore_role_mute(
                        self.bot.db,
                        member.guild,
                        member,
                        reason="The 24-hour role mute expired while the member was away",
                        config=self.bot.config,
                    )
                    if restored:
                        await self.bot.db.record_moderation_action(
                            guild_id=member.guild.id,
                            user_id=member.id,
                            action="unmute",
                            reason="The 24-hour role mute expired while the member was away",
                            moderator_id=self.bot.user.id if self.bot.user else None,
                            source="timer",
                        )
                        await self._log_unmute(member.guild, member, "The 24-hour role mute expired", None)
                    if skipped:
                        log.warning("Some saved roles for %s could not be restored: %s", member.id, skipped)
                else:
                    await reapply_role_mute(
                        self.bot.db, member.guild, member, config=self.bot.config
                    )
            except RoleMuteError as exc:
                await post_bot_log(
                    self.bot,
                    member.guild,
                    title="⚠️ Rejoining Member Mute Recovery Failed",
                    description=f"Could not restore the active mute for {member.mention}: {exc}",
                )

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        role = get_muted_role(after.guild, self.bot.config)
        if role is None:
            return
        if role not in before.roles and role in after.roles:
            await self._capture_external_mute(before, after, role)
            return
        if role not in before.roles or role in after.roles:
            return
        async with get_user_lock(after.guild.id, after.id):
            snapshot = await self.bot.db.get_muted_member_roles(after.guild.id, after.id)
            if snapshot is None:
                recent = await self.bot.db.get_moderation_actions(after.guild.id, after.id, limit=5)
                now = time.time()
                if any(
                    row["action"] in {"unmute", "mute_rejected"}
                    and now - row["created_at"] < 30
                    for row in recent
                ):
                    return
            moderator, audit_reason = await self._manual_role_removal_actor(after.guild, after.id)
            try:
                restored, skipped = await restore_role_mute(
                    self.bot.db,
                    after.guild,
                    after,
                    reason=audit_reason,
                    config=self.bot.config,
                )
            except RoleMuteError as exc:
                await post_bot_log(
                    self.bot,
                    after.guild,
                    title="⚠️ Manual Unmute Restore Failed",
                    description=f"Could not restore roles for {after.mention}: {exc}",
                )
                return
            reason = audit_reason or "Muted role removed manually"
            await self.bot.db.record_moderation_action(
                guild_id=after.guild.id,
                user_id=after.id,
                action="unmute",
                reason=reason,
                moderator_id=moderator.id if moderator else None,
                source="discord_interface",
            )
            await self._log_unmute(after.guild, after, reason, moderator)
            if skipped:
                log.warning("Manual unmute skipped unassignable roles for %s: %s", after.id, skipped)

    async def _capture_external_mute(
        self, before: discord.Member, after: discord.Member, muted_role: discord.Role
    ) -> None:
        guild = after.guild
        if after.bot or after.id == guild.owner_id:
            async with get_user_lock(guild.id, after.id):
                actor, audit_reason = await self._manual_role_removal_actor(guild, after.id)
                await self.bot.db.record_moderation_action(
                    guild_id=guild.id, user_id=after.id, action="mute_rejected",
                    reason=audit_reason or "Bots and the server owner cannot be muted",
                    moderator_id=actor.id if actor else None, source="discord_interface",
                )
                if guild.me and muted_role < guild.me.top_role and after.top_role < guild.me.top_role:
                    try:
                        await after.remove_roles(muted_role, reason="Bots and the server owner cannot be muted")
                    except discord.HTTPException:
                        log.exception("Could not remove an invalid Muted role from %s", after.id)
                await post_bot_log(
                    self.bot, guild, title="⚠️ Invalid Role Mute Rejected",
                    description=f"A Muted role assignment to {after.mention} (`{after.id}`) was rejected; bots and the server owner cannot be muted.",
                )
            return
        async with get_user_lock(guild.id, after.id):
            if await self.bot.db.get_muted_member_roles(guild.id, after.id) is not None:
                return
            actor, audit_reason = await self._manual_role_removal_actor(guild, after.id)
            reason = audit_reason or "Muted role assigned through the Discord interface"
            bot_member = guild.me
            if bot_member is None:
                await post_bot_log(
                    self.bot, guild, title="⚠️ External Role Mute Could Not Be Enforced",
                    description=f"Could not inspect role hierarchy for {after.mention} (`{after.id}`).",
                )
                return
            role_ids = [
                role.id for role in before.roles
                if not role.is_default() and role.id != muted_role.id and not role.managed and role < bot_member.top_role
            ]
            expires_at = time.time() + 24 * 60 * 60
            inserted = await self.bot.db.save_muted_member_roles(
                guild.id, after.id, role_ids, expires_at=expires_at, reason=reason,
                issuer_id=actor.id if actor else None,
            )
            if not inserted:
                return
            strip_failed = after.top_role >= bot_member.top_role or muted_role >= bot_member.top_role
            if not strip_failed:
                kept_roles = [
                    role for role in after.roles
                    if role.is_default() or role.managed or role >= bot_member.top_role
                ]
                target_roles = list({role.id: role for role in (*kept_roles, muted_role)}.values())
                try:
                    await after.edit(roles=target_roles, reason=reason[:500])
                except discord.HTTPException:
                    strip_failed = True
                    log.exception("Could not strip roles after an external mute of %s", after.id)
            await self.bot.db.record_direct_mute(
                guild_id=guild.id, user_id=after.id, username=str(after),
                moderator_id=actor.id if actor else (self.bot.user.id if self.bot.user else 0),
                reason=reason, category="discord_interface_role_mute",
            )
            await self.bot.db.record_moderation_action(
                guild_id=guild.id, user_id=after.id, action="mute", reason=reason,
                moderator_id=actor.id if actor else None, source="discord_interface",
            )
            delivered = await send_role_mute_dm(after, bot=self.bot, reason=reason)
            if not delivered:
                await post_bot_log(
                    self.bot, guild, title="📭 Mute DM Delivery Failed",
                    description=f"Could not DM {after.mention} (`{after.id}`).",
                )
            if strip_failed:
                await post_bot_log(
                    self.bot, guild, title="⚠️ External Role Mute Could Not Be Enforced",
                    description=f"Saved the role snapshot for {after.mention} (`{after.id}`), but could not strip all assignable roles. Review the bot's role hierarchy.",
                )
            await post_mod_log_embed(
                self.bot, guild, target=after, action_label="manual_mute",
                category="discord_interface_role_mute", explanation=reason,
                context_summary=f"Moderator: {actor or 'Unknown'}",
                severity=0, confidence=1.0, channel_id=None, message_id=None,
                evidence="", dm_delivered=delivered, outcome={}, mute_applied=True,
                mute_error="Could not strip roles" if strip_failed else None, log_type="mute",
            )

    async def _log_unmute(
        self,
        guild: discord.Guild,
        member: discord.Member,
        reason: str,
        moderator: discord.abc.User | None,
    ) -> None:
        channel = await resolve_log_channel(self.bot, guild, "mute")
        if channel is None:
            return
        embed = make_embed(
            title="Member Unmuted",
            description=(
                f"**Member:** {member.mention} (`{member.id}`)\n"
                f"**Moderator:** {moderator.mention if moderator else 'Automatic'}\n"
                f"**Reason:** {reason}"
            ),
            color=Colors.SUCCESS,
        )
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            log.exception("Could not post unmute log for %s", member.id)

    async def _manual_role_removal_actor(
        self, guild: discord.Guild, target_id: int
    ) -> tuple[discord.User | None, str]:
        try:
            async for entry in guild.audit_logs(
                limit=8, action=discord.AuditLogAction.member_role_update
            ):
                if getattr(entry.target, "id", None) != target_id:
                    continue
                if (datetime.now(timezone.utc) - entry.created_at).total_seconds() <= 45:
                    return entry.user, entry.reason or "Muted role removed manually"
        except discord.HTTPException:
            log.exception("Could not read role-removal audit log in guild %s", guild.id)
        return None, "Muted role removed manually"

    def _target_error(
        self, guild: discord.Guild, actor: discord.Member, target: discord.Member
    ) -> str | None:
        if target.bot:
            return "Bots cannot be muted or banned with these commands."
        if target.id == actor.id:
            return "You cannot target yourself."
        if target.id == guild.owner_id:
            return "The server owner cannot be targeted."
        if actor.id != guild.owner_id and target.top_role >= actor.top_role:
            return "You cannot target a member with an equal or higher role."
        if guild.me is None or target.top_role >= guild.me.top_role:
            return "I cannot manage that member because of the server role hierarchy."
        return None

    @mute_group.command(name="add", description="Mute a member with the Muted role for 24 hours")
    @app_commands.describe(member="Member to mute", reason="Reason for the mute")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.checks.bot_has_permissions(manage_roles=True)
    @app_commands.guild_only()
    async def mute_add(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: app_commands.Range[str, 1, 300],
    ) -> None:
        guild = interaction.guild
        actor = interaction.user
        assert guild is not None and isinstance(actor, discord.Member)
        err = self._target_error(guild, actor, member)
        if err:
            if "role hierarchy" in err.casefold():
                await post_bot_log(
                    self.bot, guild, title="⚠️ Manual Role Mute Failed",
                    description=f"Could not mute {member.mention} (`{member.id}`): {err}",
                )
            await interaction.response.send_message(err, ephemeral=True)
            return
        role = get_muted_role(guild, self.bot.config)
        if role is None:
            await post_bot_log(
                self.bot,
                guild,
                title="⚠️ Manual Role Mute Failed",
                description=f"Could not mute {member.mention} (`{member.id}`): the Muted role was not found.",
            )
            await interaction.response.send_message(
                "The configured Muted role was not found. No mute was applied.", ephemeral=True
            )
            return
        if guild.me is None or role >= guild.me.top_role:
            await post_bot_log(
                self.bot, guild, title="⚠️ Manual Role Mute Failed",
                description=f"Could not mute {member.mention} (`{member.id}`): the Muted role is at or above the bot's highest role.",
            )
            await interaction.response.send_message(
                "The Muted role must be below the bot's highest role.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        async with get_user_lock(guild.id, member.id):
            try:
                applied = await apply_role_mute(
                    self.bot.db,
                    guild,
                    member,
                    reason=f"Manual role mute by {actor}: {reason}",
                    config=self.bot.config,
                    issuer_id=actor.id,
                )
            except RoleMuteError as exc:
                await post_bot_log(
                    self.bot,
                    guild,
                    title="⚠️ Manual Role Mute Failed",
                    description=f"Could not mute {member.mention} (`{member.id}`): {exc}",
                )
                await interaction.followup.send(str(exc), ephemeral=True)
                return
            if not applied:
                await interaction.followup.send(
                    f"{member.mention} is already muted; their saved roles and expiry were left unchanged.",
                    ephemeral=True,
                )
                return

            mute = await self.bot.db.record_direct_mute(
                guild_id=guild.id,
                user_id=member.id,
                username=str(member),
                moderator_id=actor.id,
                reason=reason,
                category="manual_role_mute",
            )
            await self.bot.db.record_moderation_action(
                guild_id=guild.id,
                user_id=member.id,
                action="mute",
                reason=reason,
                moderator_id=actor.id,
                source="staff",
            )
            dm_delivered = await send_role_mute_dm(member, bot=self.bot, reason=reason)
            if not dm_delivered:
                await post_bot_log(
                    self.bot,
                    guild,
                    title="📭 Mute DM Delivery Failed",
                    description=f"Could not DM {member.mention} (`{member.id}`).",
                )
            await self.bot.db.log_moderation_event(
                guild_id=guild.id,
                user_id=member.id,
                username=str(member),
                action="manual_mute",
                category="manual_role_mute",
                reason=reason,
                context_summary=f"Muted by {actor}.",
                severity=0,
                confidence=1.0,
                channel_id=interaction.channel_id,
                message_id=None,
                evidence="",
                dm_delivered=dm_delivered,
                log_type="mute",
            )
            await post_mod_log_embed(
                self.bot,
                guild,
                target=member,
                action_label="manual_mute",
                category="manual_role_mute",
                explanation=reason,
                context_summary=f"Moderator: {actor} (`{actor.id}`)",
                severity=0,
                confidence=1.0,
                channel_id=interaction.channel_id,
                message_id=None,
                evidence="",
                dm_delivered=dm_delivered,
                outcome={"total_mutes": mute["total_mutes"]},
                mute_applied=True,
                log_type="mute",
            )
        await interaction.followup.send(
            f"Muted {member.mention} for 24 hours. Their previous roles were saved.",
            ephemeral=True,
        )

    @mute_group.command(
        name="config",
        description="Hide current server categories and channels from the Muted role",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True, manage_roles=True)
    @app_commands.guild_only()
    async def mute_config(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        assert guild is not None
        role = get_muted_role(guild, self.bot.config)
        if role is None:
            await interaction.response.send_message(
                "The configured Muted role was not found.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        updated = 0
        failed: list[str] = []
        for channel in guild.channels:
            overwrite = channel.overwrites_for(role)
            overwrite.view_channel = False
            try:
                await channel.set_permissions(
                    role,
                    overwrite=overwrite,
                    reason=f"Muted visibility configured by {interaction.user}",
                )
                updated += 1
            except discord.HTTPException as exc:
                failed.append(channel.name)
                log.warning("Could not configure Muted view permission on %s: %s", channel.id, exc)
        if failed:
            description = f"Updated {updated} channel/category permission(s). Failed: {', '.join(failed[:12])}."
            color = Colors.WARNING
        else:
            description = f"Disabled View Channel for the Muted role on {updated} current channels and categories."
            color = Colors.SUCCESS
        await interaction.followup.send(
            embed=make_embed(title="Muted Role Visibility Updated", description=description, color=color),
            ephemeral=True,
        )

    @app_commands.command(name="unmute", description="Remove the Muted role and restore saved roles")
    @app_commands.describe(member="Member to unmute")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.checks.bot_has_permissions(manage_roles=True)
    @app_commands.guild_only()
    async def unmute_member(self, interaction: discord.Interaction, member: discord.Member) -> None:
        guild = interaction.guild
        actor = interaction.user
        assert guild is not None and isinstance(actor, discord.Member)
        error = self._target_error(guild, actor, member)
        if error:
            await interaction.response.send_message(error, ephemeral=True)
            return
        role = get_muted_role(guild, self.bot.config)
        saved = await self.bot.db.get_muted_member_roles(guild.id, member.id)
        if saved is None and (role is None or role not in member.roles):
            await interaction.response.send_message(f"{member.mention} is not muted.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        async with get_user_lock(guild.id, member.id):
            try:
                had_snapshot, skipped = await restore_role_mute(
                    self.bot.db,
                    guild,
                    member,
                    reason=f"Unmuted by {interaction.user}",
                    config=self.bot.config,
                )
            except RoleMuteError as exc:
                await interaction.followup.send(str(exc), ephemeral=True)
                return
            await self.bot.db.record_moderation_action(
                guild_id=guild.id,
                user_id=member.id,
                action="unmute",
                reason=f"Unmuted by {interaction.user}",
                moderator_id=interaction.user.id,
                source="staff",
            )
            await self._log_unmute(guild, member, "Unmuted by moderator", interaction.user)
        result = f"Unmuted {member.mention} and restored their saved roles."
        if not had_snapshot:
            result = f"Removed the Muted role from {member.mention}; no saved roles were available."
        if skipped:
            result += " Some saved roles no longer exist or cannot be assigned."
        await interaction.followup.send(result, ephemeral=True)

    @app_commands.command(name="ban", description="Ban a member and send a private explanation")
    @app_commands.describe(member="Member to ban", reason="Reason for the ban")
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.checks.bot_has_permissions(ban_members=True)
    @app_commands.guild_only()
    async def ban_member(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: app_commands.Range[str, 1, 500],
    ) -> None:
        guild = interaction.guild
        actor = interaction.user
        assert guild is not None and isinstance(actor, discord.Member)
        err = self._target_error(guild, actor, member)
        if err:
            await interaction.response.send_message(err, ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        ban_error: discord.HTTPException | None = None
        async with get_user_lock(guild.id, member.id):
            dm_delivered = await send_ban_dm(member, bot=self.bot, reason=reason)
            if not dm_delivered:
                await post_bot_log(
                    self.bot,
                    guild,
                    title="📭 Ban DM Delivery Failed",
                    description=f"Could not DM {member.mention} (`{member.id}`) before the moderator ban.",
                )
            try:
                await guild.ban(member, reason=f"{reason} (by {actor})", delete_message_seconds=0)
            except discord.HTTPException as exc:
                ban_error = exc
            if ban_error is None:
                await self.bot.db.record_ban(
                    guild_id=guild.id,
                    user_id=member.id,
                    username=str(member),
                    moderator_id=actor.id,
                    reason=reason,
                    source="staff",
                )
            else:
                await self.bot.db.record_moderation_action(
                    guild_id=guild.id,
                    user_id=member.id,
                    action="ban_failed",
                    reason=reason,
                    moderator_id=actor.id,
                    source="staff",
                )
        if ban_error is not None:
            await interaction.followup.send(f"Could not ban {member.mention}: {ban_error}", ephemeral=True)
            return
        await self.bot.db.log_moderation_event(
            guild_id=guild.id,
            user_id=member.id,
            username=str(member),
            action="manual_ban",
            category="manual_ban",
            reason=reason,
            context_summary=f"Moderator: {actor} (`{actor.id}`)",
            severity=0,
            confidence=1.0,
            channel_id=interaction.channel_id,
            message_id=None,
            evidence="",
            dm_delivered=dm_delivered,
            log_type="ban",
        )
        await post_mod_log_embed(
            self.bot,
            guild,
            target=member,
            action_label="manual_ban",
            category="manual_ban",
            explanation=reason,
            context_summary=f"Moderator: {actor} (`{actor.id}`)",
            severity=0,
            confidence=1.0,
            channel_id=interaction.channel_id,
            message_id=None,
            evidence="",
            dm_delivered=dm_delivered,
            ban_applied=True,
            log_type="ban",
        )
        await interaction.followup.send(f"Banned {member.mention}.", ephemeral=True)

    @app_commands.command(name="unban", description="Unban a user and clear active warnings and mute strikes")
    @app_commands.describe(user="User to unban")
    @app_commands.checks.has_permissions(ban_members=True)
    @app_commands.checks.bot_has_permissions(ban_members=True)
    @app_commands.guild_only()
    async def unban_user(self, interaction: discord.Interaction, user: discord.User) -> None:
        guild = interaction.guild
        actor = interaction.user
        assert guild is not None and isinstance(actor, discord.Member)
        if user.bot:
            await interaction.response.send_message("Bots cannot be targeted by this command.", ephemeral=True)
            return
        if user.id == actor.id:
            await interaction.response.send_message("You cannot target yourself.", ephemeral=True)
            return
        if user.id == guild.owner_id:
            await interaction.response.send_message("The server owner cannot be targeted.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        error: str | None = None
        async with get_user_lock(guild.id, user.id):
            try:
                await guild.fetch_ban(user)
            except discord.NotFound:
                error = "That user is not banned."
            except discord.HTTPException:
                error = "I could not check that ban right now."
            if error is None:
                try:
                    await guild.unban(user, reason=f"Unbanned by {interaction.user}")
                except discord.HTTPException as exc:
                    error = f"Could not unban {user}: {exc}"
            if error is None:
                await self.bot.db.record_unban(
                    guild_id=guild.id,
                    user_id=user.id,
                    moderator_id=interaction.user.id,
                    reason=f"Unbanned by {interaction.user}",
                    source="staff",
                )
        if error:
            await interaction.followup.send(error, ephemeral=True)
            return
        channel = await resolve_log_channel(self.bot, guild, "ban")
        if channel:
            try:
                await channel.send(
                    embed=make_embed(
                        title="User Unbanned",
                        description=f"**User:** {user} (`{user.id}`)\n**Moderator:** {interaction.user.mention}",
                        color=Colors.SUCCESS,
                    )
                )
            except discord.HTTPException:
                pass
        await interaction.followup.send(f"Unbanned {user}.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MuteCog(bot))
