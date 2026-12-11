"""Server moderation cog with slash commands and interactive action buttons."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import Colors, discord_ts, make_embed
from utils.mod_actions import (
    apply_escalation_punishments,
    get_user_lock,
    resolve_log_channel,
    send_ban_dm,
)

if TYPE_CHECKING:
    from bot import DebateBot


class ModActionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"mod:(?P<action>untimeout|unmute_role|clear_warns|reset_slowmode):(?P<target_id>\d+)",
):
    """Persistent moderation button for quick undo/reset actions."""

    def __init__(
        self,
        action: str,
        target_id: int,
        *,
        label: str | None = None,
        emoji: str | None = None,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        disabled: bool = False,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"mod:{action}:{target_id}",
                disabled=disabled,
            )
        )
        self.action = action
        self.target_id = target_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> ModActionButton:
        return cls(
            action=match.group("action"),
            target_id=int(match.group("target_id")),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
            disabled=item.disabled,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Guild only action.", ephemeral=True)
            return

        bot: DebateBot = interaction.client  # type: ignore[assignment]

        if self.action == "untimeout":
            if not interaction.user.guild_permissions.moderate_members:
                await interaction.response.send_message(
                    "You need **Moderate Members** permission to lift a timeout.",
                    ephemeral=True,
                )
                return
            await interaction.response.defer()
            member = interaction.guild.get_member(self.target_id)
            if not member:
                await interaction.followup.send(
                    "Member is no longer in this server.", ephemeral=True
                )
                return
            try:
                await member.timeout(None, reason=f"Timeout lifted by {interaction.user}")
            except discord.HTTPException as exc:
                await interaction.followup.send(
                    f"Failed to lift timeout: {exc}", ephemeral=True
                )
                return
            self.item.disabled = True
            self.item.label = "Timeout Lifted"
            await self._update_source_view(interaction)
            await interaction.followup.send(
                f"Removed timeout from {member.mention}.", ephemeral=True
            )

        elif self.action == "unmute_role":
            if not interaction.user.guild_permissions.moderate_members:
                await interaction.response.send_message(
                    "You need **Moderate Members** permission to unmute.",
                    ephemeral=True,
                )
                return
            await interaction.response.defer()
            member = interaction.guild.get_member(self.target_id)
            if not member:
                await interaction.followup.send(
                    "Member is no longer in this server.", ephemeral=True
                )
                return
            from utils.role_mutes import RoleMuteError, restore_role_mute

            try:
                async with get_user_lock(interaction.guild.id, member.id):
                    _, skipped = await restore_role_mute(
                        bot.db,
                        interaction.guild,
                        member,
                        reason=f"Unmuted by {interaction.user}",
                    )
            except RoleMuteError as exc:
                await interaction.followup.send(str(exc), ephemeral=True)
                return
            self.item.disabled = True
            self.item.label = "Unmuted"
            await self._update_source_view(interaction)
            if skipped:
                await interaction.followup.send(
                    "Removed the Muted role, but some saved roles could not be restored because they are above my role. Use `/unmute` after fixing the role hierarchy.",
                    ephemeral=True,
                )
            else:
                await interaction.followup.send(
                    f"Removed Muted and restored saved roles for {member.mention}.",
                    ephemeral=True,
                )

        elif self.action == "clear_warns":
            if not interaction.user.guild_permissions.moderate_members:
                await interaction.response.send_message(
                    "You need **Moderate Members** permission to clear warnings.",
                    ephemeral=True,
                )
                return
            await interaction.response.defer()
            removed = await bot.db.clear_warnings(interaction.guild.id, self.target_id)
            self.item.disabled = True
            self.item.label = "Warnings Cleared"
            await self._update_source_view(interaction)
            await interaction.followup.send(
                f"Cleared **{removed}** warning(s) for <@{self.target_id}>.",
                ephemeral=True,
            )

        elif self.action == "reset_slowmode":
            if not interaction.user.guild_permissions.manage_channels:
                await interaction.response.send_message(
                    "You need **Manage Channels** permission to reset slowmode.",
                    ephemeral=True,
                )
                return
            await interaction.response.defer()
            channel = interaction.guild.get_channel(self.target_id)
            if not isinstance(channel, discord.TextChannel):
                await interaction.followup.send("Channel not found.", ephemeral=True)
                return
            try:
                await channel.edit(
                    slowmode_delay=0, reason=f"Slowmode reset by {interaction.user}"
                )
            except discord.HTTPException as exc:
                await interaction.followup.send(
                    f"Failed to reset slowmode: {exc}", ephemeral=True
                )
                return
            self.item.disabled = True
            self.item.label = "Slowmode Reset (0s)"
            await self._update_source_view(interaction)
            await interaction.followup.send(
                f"Reset slowmode in {channel.mention} to `0s`.", ephemeral=True
            )

    async def _update_source_view(self, interaction: discord.Interaction) -> None:
        try:
            await interaction.edit_original_response(view=self._disabled_view())
        except discord.HTTPException:
            pass

    def _disabled_view(self) -> discord.ui.View:
        view = discord.ui.View(timeout=None)
        view.add_item(self)
        return view


class DismissView(discord.ui.View):
    """Ephemeral/public dismiss button for temporary messages."""

    def __init__(self, author_id: int) -> None:
        super().__init__(timeout=180)
        self.author_id = author_id

    @discord.ui.button(label="Dismiss", emoji="🗑️", style=discord.ButtonStyle.secondary)
    async def dismiss(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        is_mod = bool(
            isinstance(interaction.user, discord.Member)
            and interaction.user.guild_permissions.manage_messages
        )
        if interaction.user.id != self.author_id and not is_mod:
            await interaction.response.send_message(
                "Only the command author or a moderator can dismiss this.", ephemeral=True
            )
            return
        if interaction.message:
            try:
                await interaction.message.delete()
                return
            except discord.HTTPException:
                pass
        await interaction.response.edit_message(view=None)


class ModerationCog(
    commands.GroupCog, group_name="mod", description="Server moderation commands"
):
    """Slash commands for server moderation with interactive action buttons."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    async def _send_mod_log(self, guild: discord.Guild, embed: discord.Embed) -> None:
        channel = await resolve_log_channel(self.bot, guild, "mod_action")
        if channel is not None:
            try:
                await channel.send(embed=embed)
            except discord.HTTPException:
                pass

    @app_commands.command(name="purge", description="Bulk-delete recent messages in this channel")
    @app_commands.describe(
        amount="Number of messages to scan/delete (1-100)",
        member="Only delete messages from this member (optional)",
    )
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.guild_only()
    async def mod_purge(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, 1, 100],
        member: discord.Member | None = None,
    ) -> None:
        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "Purge can only be used in text channels or threads.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        check = (lambda m: m.author.id == member.id) if member else (lambda m: True)
        try:
            deleted = await interaction.channel.purge(limit=amount, check=check)
        except discord.HTTPException as exc:
            await interaction.followup.send(f"Failed to purge messages: {exc}", ephemeral=True)
            return

        target_desc = f" from {member.mention}" if member else ""
        embed = make_embed(
            title="🧹 Messages Purged",
            description=f"Deleted **{len(deleted)}** message(s){target_desc} in {interaction.channel.mention}.",
            color=Colors.SUCCESS,
            footer=f"Moderator: {interaction.user}",
        )
        await interaction.followup.send(embed=embed, ephemeral=True)
        assert interaction.guild is not None
        await self._send_mod_log(interaction.guild, embed)

    @app_commands.command(name="timeout", description="Timeout a member with an interactive undo button")
    @app_commands.describe(
        member="Member to timeout",
        minutes="Duration in minutes (1 to 40320)",
        reason="Reason for the timeout",
    )
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def mod_timeout(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        minutes: app_commands.Range[int, 1, 40320],
        reason: str = "No reason provided",
    ) -> None:
        assert interaction.guild is not None
        if member.id == interaction.user.id:
            await interaction.response.send_message(
                "You cannot timeout yourself.", ephemeral=True
            )
            return
        if isinstance(interaction.user, discord.Member) and member.top_role >= interaction.user.top_role:
            if interaction.guild.owner_id != interaction.user.id:
                await interaction.response.send_message(
                    "You cannot timeout a member with an equal or higher role.",
                    ephemeral=True,
                )
                return

        await interaction.response.defer()
        until = discord.utils.utcnow() + timedelta(minutes=minutes)
        try:
            await member.timeout(until, reason=f"{reason} (by {interaction.user})")
        except discord.HTTPException as exc:
            await interaction.followup.send(
                f"Failed to timeout {member.mention}: {exc}", ephemeral=True
            )
            return

        mute_outcome = await self.bot.db.record_direct_mute(
            guild_id=interaction.guild.id,
            user_id=member.id,
            username=str(member),
            moderator_id=interaction.user.id,
            reason=reason,
            category="manual_timeout",
            duration_hours=max(1, round(minutes / 60)),
            mutes_before_ban=self.bot.config.mutes_before_ban,
        )

        ban_note = ""
        if mute_outcome["triggered_ban"]:
            ban_reason = (
                f"Accumulated {mute_outcome['total_mutes']}/{self.bot.config.mutes_before_ban} "
                f"mutes (latest: {reason})"
            )
            await send_ban_dm(
                member,
                guild_name=interaction.guild.name,
                reason=ban_reason,
                mute_count=mute_outcome["total_mutes"],
            )
            try:
                await interaction.guild.ban(member, reason=ban_reason[:500], delete_message_seconds=0)
                ban_note = f"\n🔨 **3-Mute Escalation:** Member reached `{mute_outcome['total_mutes']}` mutes and was automatically banned."
            except discord.HTTPException as exc:
                ban_note = f"\n⚠️ **3-Mute Ban Failed:** {exc}"

        embed = make_embed(
            title="⏳ Member Timed Out",
            description=(
                f"**Member:** {member.mention} (`{member.id}`)\n"
                f"**Duration:** {minutes} minute(s) (ends {discord_ts(until.timestamp(), 'R')})\n"
                f"**Moderator:** {interaction.user.mention}\n"
                f"**Reason:** {reason}\n"
                f"**Mute Count:** `{mute_outcome['total_mutes']}/{self.bot.config.mutes_before_ban}`"
                f"{ban_note}"
            ),
            color=Colors.DANGER if mute_outcome["triggered_ban"] else Colors.WARNING,
        )
        view = discord.ui.View(timeout=None)
        view.add_item(
            ModActionButton(
                action="untimeout",
                target_id=member.id,
                label="Lift Timeout",
                emoji="🔓",
                style=discord.ButtonStyle.success,
            )
        )
        await interaction.followup.send(embed=embed, view=view)
        await self._send_mod_log(interaction.guild, embed)

    @app_commands.command(name="warn", description="Issue a logged warning to a member (3 warnings = 1 mute)")
    @app_commands.describe(member="Member to warn", reason="Warning reason")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def mod_warn(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        reason: app_commands.Range[str, 2, 300],
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        outcome = await apply_escalation_punishments(
            self.bot,
            interaction.guild,
            member,
            moderator_id=interaction.user.id,
            reason=reason,
            explanation=reason,
            category="manual_warning",
            severity=50,
            confidence=1.0,
            channel_id=interaction.channel_id,
            action_label="manual_warn",
        )

        dm_note = (
            "User notified via DM."
            if outcome.get("dm_delivered")
            else "Could not DM user (DMs disabled)."
        )
        esc_lines = ""
        if outcome.get("triggered_mute"):
            if outcome.get("mute_applied"):
                esc_lines += "\n🔇 **3-Warning Auto-Mute:** Muted role assigned and previous roles saved (active warning cycle reset)."
            else:
                esc_lines += f"\n🔇 **3-Warning Auto-Mute:** Failed to assign Muted role ({outcome.get('mute_error') or 'unknown error'})."
        if outcome.get("triggered_ban"):
            esc_lines += (
                f"\n🔨 **3-Mute Auto-Ban:** Member reached `{outcome['total_mutes']}` mutes and was banned."
            )

        embed = make_embed(
            title="⚠️ Warning Issued",
            description=(
                f"**Member:** {member.mention}\n"
                f"**Moderator:** {interaction.user.mention}\n"
                f"**Reason:** {reason}\n"
                f"**Active Cycle:** `{outcome['active_warnings']}/{self.bot.config.warnings_before_mute}` "
                f"(Total historical: `{outcome['total_warnings']}` • Mutes: `{outcome['total_mutes']}/{self.bot.config.mutes_before_ban}`)\n"
                f"*{dm_note}*{esc_lines}"
            ),
            color=Colors.DANGER,
        )
        view = discord.ui.View(timeout=None)
        view.add_item(
            ModActionButton(
                action="clear_warns",
                target_id=member.id,
                label="Clear All Warnings",
                emoji="🧹",
                style=discord.ButtonStyle.secondary,
            )
        )
        await interaction.followup.send(embed=embed, view=view)

    @app_commands.command(name="warnings", description="View a member's warning history")
    @app_commands.describe(member="Member to inspect")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def mod_warnings(
        self, interaction: discord.Interaction, member: discord.Member
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        warns = await self.bot.db.get_warnings(interaction.guild.id, member.id)
        summary = await self.bot.db.get_user_punishment_summary(interaction.guild.id, member.id)
        if not warns:
            embed = make_embed(
                title=f"📋 Warnings — {member.display_name}",
                description=(
                    f"This member has a clean record (0 warnings, `{summary['total_mutes']}` mute(s))."
                ),
                color=Colors.SUCCESS,
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        lines = []
        for idx, w in enumerate(warns[:10], start=1):
            state_badge = "🟡 Active" if w.get("active", 1) else "⚪ Cycled"
            cat = w.get("category") or "general"
            lines.append(
                f"**{idx}. [{state_badge} | `{cat}`]** {w['reason']}\n"
                f"   ↳ by <@{w['moderator_id']}> • {discord_ts(w['created_at'], 'R')}"
            )
        embed = make_embed(
            title=f"📋 Warnings — {member.display_name} ({len(warns)} total)",
            description=(
                f"**Active Cycle:** `{summary['active_warnings']}/{self.bot.config.warnings_before_mute}` • "
                f"**Mutes:** `{summary['total_mutes']}/{self.bot.config.mutes_before_ban}`\n\n"
                + "\n\n".join(lines)
            ),
            color=Colors.WARNING,
        )
        view = discord.ui.View(timeout=None)
        view.add_item(
            ModActionButton(
                action="clear_warns",
                target_id=member.id,
                label="Clear Warnings",
                emoji="🧹",
                style=discord.ButtonStyle.danger,
            )
        )
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="history", description="View a member's full permanent warning, mute, and ban record")
    @app_commands.describe(member="Member to inspect")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def mod_history(
        self, interaction: discord.Interaction, member: discord.Member
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        summary = await self.bot.db.get_user_punishment_summary(interaction.guild.id, member.id)
        mutes = await self.bot.db.get_mutes(interaction.guild.id, member.id)
        bans = await self.bot.db.get_bans(interaction.guild.id, member.id)
        warns = await self.bot.db.get_warnings(interaction.guild.id, member.id)

        mute_lines = []
        for mute in mutes[:5]:
            duration = (
                "Role mute (until unmuted)"
                if not mute["duration_hours"]
                else f"{mute['duration_hours']}h"
            )
            mute_lines.append(
                f"• {duration} ({mute['category']}) — {mute['reason'][:90]} "
                f"({discord_ts(mute['created_at'], 'R')})"
            )
        ban_lines = [
            f"• Mutes={b['mute_count']} — {b['reason'][:90]} ({discord_ts(b['created_at'], 'R')})"
            for b in bans[:3]
        ]
        warn_lines = [
            f"• {'🟡' if w.get('active', 1) else '⚪'} `{w.get('category', 'general')}` — {w['reason'][:80]} ({discord_ts(w['created_at'], 'R')})"
            for w in warns[:5]
        ]

        embed = make_embed(
            title=f"🗂️ Moderation Record — {member.display_name}",
            description=(
                f"**Active Warnings:** `{summary['active_warnings']}/{self.bot.config.warnings_before_mute}`\n"
                f"**Historical Warnings:** `{summary['total_warnings']}`\n"
                f"**Total Mutes:** `{summary['total_mutes']}/{self.bot.config.mutes_before_ban}`\n"
                f"**Bans Recorded:** `{summary['total_bans']}`"
            ),
            color=Colors.INFO,
        )
        embed.add_field(
            name="Recent Warnings",
            value="\n".join(warn_lines) if warn_lines else "*None*",
            inline=False,
        )
        embed.add_field(
            name="Mute History",
            value="\n".join(mute_lines) if mute_lines else "*None*",
            inline=False,
        )
        if ban_lines:
            embed.add_field(name="Ban History", value="\n".join(ban_lines), inline=False)

        view = discord.ui.View(timeout=None)
        if warns:
            view.add_item(
                ModActionButton(
                    action="clear_warns",
                    target_id=member.id,
                    label="Clear Warnings",
                    emoji="🧹",
                    style=discord.ButtonStyle.danger,
                )
            )
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="slowmode", description="Set channel slowmode with a quick reset button")
    @app_commands.describe(
        seconds="Slowmode delay in seconds (0 to disable, max 21600)",
        channel="Target text channel (defaults to current channel)",
    )
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def mod_slowmode(
        self,
        interaction: discord.Interaction,
        seconds: app_commands.Range[int, 0, 21600],
        channel: discord.TextChannel | None = None,
    ) -> None:
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            await interaction.response.send_message(
                "Slowmode can only be set on standard text channels.", ephemeral=True
            )
            return

        await interaction.response.defer()
        try:
            await target.edit(slowmode_delay=seconds, reason=f"Set by {interaction.user}")
        except discord.HTTPException as exc:
            await interaction.followup.send(
                f"Failed to set slowmode: {exc}", ephemeral=True
            )
            return

        embed = make_embed(
            title="🐢 Slowmode Updated",
            description=f"Slowmode in {target.mention} is now `{seconds}s`.",
            color=Colors.INFO,
        )
        view = discord.ui.View(timeout=None)
        if seconds > 0:
            view.add_item(
                ModActionButton(
                    action="reset_slowmode",
                    target_id=target.id,
                    label="Reset Slowmode (0s)",
                    emoji="⚡",
                    style=discord.ButtonStyle.secondary,
                )
            )
        await interaction.followup.send(embed=embed, view=view)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(ModerationCog(bot))
