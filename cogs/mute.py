"""Muted-role assignment and server-wide visibility configuration commands."""

from __future__ import annotations

import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.embeds import Colors, make_embed
from utils.mod_actions import get_user_lock, send_ban_dm, send_role_mute_dm
from utils.role_mutes import (
    RoleMuteError,
    apply_role_mute,
    get_muted_role,
    restore_role_mute,
)

log = logging.getLogger("debate_bot.mute")


class MuteCog(commands.Cog):
    """Commands for assigning the Muted role and hiding channels from it."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.expire_role_mutes.start()

    async def cog_unload(self) -> None:
        self.expire_role_mutes.cancel()

    @tasks.loop(seconds=30)
    async def expire_role_mutes(self) -> None:
        try:
            due_members = await self.bot.db.get_expired_muted_members()
            for entry in due_members:
                guild = self.bot.get_guild(entry["guild_id"])
                if guild is None:
                    continue

                async with get_user_lock(guild.id, entry["user_id"]):
                    expires_at = await self.bot.db.get_muted_member_expiry(
                        guild.id, entry["user_id"]
                    )
                    if expires_at is None or expires_at > time.time():
                        continue

                    member = guild.get_member(entry["user_id"])
                    if member is None:
                        try:
                            member = await guild.fetch_member(entry["user_id"])
                        except discord.NotFound:
                            await self.bot.db.clear_muted_member_roles(
                                guild.id, entry["user_id"]
                            )
                            await self.bot.db.end_active_mutes(guild.id, entry["user_id"])
                            await self.bot.db.clear_warnings(
                                guild.id, entry["user_id"], active_only=True
                            )
                            continue
                        except discord.HTTPException:
                            continue

                    try:
                        _, skipped = await restore_role_mute(
                            self.bot.db,
                            guild,
                            member,
                            reason="24-hour mute expired",
                        )
                        if skipped:
                            await self.bot.db.set_muted_member_expiry(
                                guild.id, member.id, time.time() + 300
                            )
                            log.warning(
                                "Mute expired for %s in %s, but roles remain above the bot hierarchy: %s",
                                member.id,
                                guild.id,
                                ", ".join(skipped),
                            )
                    except RoleMuteError:
                        await self.bot.db.set_muted_member_expiry(
                            guild.id, member.id, time.time() + 300
                        )
                        log.exception(
                            "Could not automatically unmute %s in guild %s",
                            member.id,
                            guild.id,
                        )
        except Exception:
            log.exception("Role-mute expiry task failed")

    @expire_role_mutes.before_loop
    async def before_expire_role_mutes(self) -> None:
        await self.bot.wait_until_ready()

    mute_group = app_commands.Group(
        name="mute", description="Assign and configure the server Muted role"
    )

    @mute_group.command(name="add", description="Give a member the Muted role")
    @app_commands.describe(
        member="Member to mute",
        reason="Optional reason for assigning the Muted role",
    )
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.checks.bot_has_permissions(manage_roles=True)
    @app_commands.guild_only()
    async def mute_add(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: app_commands.Range[str, 1, 300] | None = None,
    ) -> None:
        guild = interaction.guild
        assert guild is not None
        bot = interaction.client

        role = get_muted_role(guild)
        if role is None:
            await interaction.response.send_message(
                "The **Muted** role was not found. Create it or run `/roles setup_server` first.",
                ephemeral=True,
            )
            return

        if member.id == guild.owner_id:
            await interaction.response.send_message(
                "The server owner cannot be given the Muted role.", ephemeral=True
            )
            return

        actor = interaction.user
        if (
            isinstance(actor, discord.Member)
            and actor.id != guild.owner_id
            and member.top_role >= actor.top_role
        ):
            await interaction.response.send_message(
                "You cannot mute a member with an equal or higher role.", ephemeral=True
            )
            return

        if guild.me is None or role >= guild.me.top_role:
            await interaction.response.send_message(
                "The Muted role must be below the bot's highest role in Server Settings → Roles.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        mute_reason = reason or "No reason provided"
        role_update_error: str | None = None
        async with get_user_lock(guild.id, member.id):
            try:
                applied = await apply_role_mute(
                    bot.db,
                    guild,
                    member,
                    reason=f"{mute_reason} (assigned by {interaction.user})",
                )
            except RoleMuteError as exc:
                if not exc.muted_assigned:
                    await interaction.followup.send(str(exc), ephemeral=True)
                    return
                applied = True
                role_update_error = str(exc)

            if not applied:
                await interaction.followup.send(
                    f"{member.mention} already has the Muted role and saved roles.",
                    ephemeral=True,
                )
                return

            mute_outcome = await bot.db.record_direct_mute(
                guild_id=guild.id,
                user_id=member.id,
                username=str(member),
                moderator_id=interaction.user.id,
                reason=mute_reason,
                category="manual_role_mute",
                duration_hours=24,
                mutes_before_ban=bot.config.mutes_before_ban,
            )

        dm_delivered = await send_role_mute_dm(
            member
        )
        ban_note = ""
        if mute_outcome["triggered_ban"]:
            ban_reason = (
                f"Accumulated {mute_outcome['total_mutes']} mutes (latest: {mute_reason})"
            )
            await send_ban_dm(member)
            try:
                await guild.ban(member, reason=ban_reason[:500], delete_message_seconds=0)
                ban_note = " They also reached the server's mute limit and were banned."
            except discord.HTTPException as exc:
                log.exception("Failed to ban member %s after role mute escalation", member.id)
                ban_note = f" The automatic ban failed: {exc}"

        dm_note = "A DM was sent." if dm_delivered else "I could not DM them (DMs may be disabled)."
        role_note = (
            f" Some existing roles may not have been removed: {role_update_error}"
            if role_update_error
            else ""
        )
        await interaction.followup.send(
            f"🔇 Added the Muted role to {member.mention} and saved their previous roles. "
            f"{dm_note}{role_note}{ban_note}",
            ephemeral=True,
        )

    @mute_group.command(
        name="config",
        description="Hide every server category and channel from members with Muted",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True, manage_roles=True)
    @app_commands.guild_only()
    async def mute_config(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        assert guild is not None

        role = get_muted_role(guild)
        if role is None:
            await interaction.response.send_message(
                "The **Muted** role was not found. Create it or run `/roles setup_server` first.",
                ephemeral=True,
            )
            return

        # Include categories and all ordinary channels; threads inherit visibility
        # from their parent channel and do not have independent role overwrites.
        channels = {channel.id: channel for channel in guild.channels}
        await interaction.response.defer(ephemeral=True, thinking=True)

        updated = 0
        failures: list[str] = []
        for channel in channels.values():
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
                log.warning(
                    "Could not set Muted visibility on channel %s (%s): %s",
                    channel.id,
                    channel.name,
                    exc,
                )
                failures.append(channel.name)

        if failures:
            failed_names = ", ".join(f"`{name}`" for name in failures[:8])
            extra = f" and {len(failures) - 8} more" if len(failures) > 8 else ""
            description = (
                f"Configured **{updated}** of **{len(channels)}** categories/channels.\n"
                f"Could not update: {failed_names}{extra}. Check the bot's channel permissions."
            )
            color = Colors.WARNING
        else:
            description = (
                f"Set **View Channel** to denied for **Muted** on all **{updated}** "
                "current categories and channels. Members with the role will not see them."
            )
            color = Colors.SUCCESS

        await interaction.followup.send(
            embed=make_embed(
                title="🔇 Muted Role Visibility Configured",
                description=description,
                color=color,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="unmute", description="Remove Muted and restore a member's saved roles")
    @app_commands.describe(member="Member to unmute")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.checks.bot_has_permissions(manage_roles=True)
    @app_commands.guild_only()
    async def unmute_member(
        self, interaction: discord.Interaction, member: discord.Member
    ) -> None:
        guild = interaction.guild
        assert guild is not None
        bot = interaction.client
        muted_role = get_muted_role(guild)
        if muted_role is None:
            await interaction.response.send_message(
                "The **Muted** role was not found.", ephemeral=True
            )
            return

        had_muted_role = muted_role in member.roles
        saved_roles = await bot.db.get_muted_member_roles(guild.id, member.id)
        if not had_muted_role and saved_roles is None:
            await interaction.response.send_message(
                f"{member.mention} is not muted by the bot.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            async with get_user_lock(guild.id, member.id):
                has_saved_roles, skipped = await restore_role_mute(
                    bot.db,
                    guild,
                    member,
                    reason=f"Unmuted by {interaction.user}",
                )
        except RoleMuteError as exc:
            await interaction.followup.send(str(exc), ephemeral=True)
            return

        if skipped:
            skipped_list = ", ".join(f"`{name}`" for name in skipped[:8])
            extra = f" and {len(skipped) - 8} more" if len(skipped) > 8 else ""
            result = (
                f"Removed Muted and restored the available saved roles for {member.mention}. "
                f"Could not restore {skipped_list}{extra} because they are at or above my role. "
                "The saved role list is retained so you can retry after adjusting the bot's role position."
            )
        else:
            result = (
                f"✅ Unmuted {member.mention} and restored their saved roles."
                if has_saved_roles
                else f"✅ Removed the Muted role from {member.mention}; there were no saved roles to restore."
            )
        await interaction.followup.send(result, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MuteCog(bot))
