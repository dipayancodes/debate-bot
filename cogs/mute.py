"""Muted-role assignment and server-wide visibility configuration commands."""

from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import Colors, make_embed

log = logging.getLogger("debate_bot.mute")

MUTED_ROLE_ID = 1576227359814721547


def _get_muted_role(guild: discord.Guild) -> discord.Role | None:
    role = guild.get_role(MUTED_ROLE_ID)
    if role is not None:
        return role
    return discord.utils.get(guild.roles, name="Muted")


class MuteCog(commands.Cog):
    """Commands for assigning the Muted role and hiding channels from it."""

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

        role = _get_muted_role(guild)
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

        if role in member.roles:
            await interaction.response.send_message(
                f"{member.mention} already has the Muted role.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            await member.add_roles(
                role,
                reason=f"{reason or 'No reason provided'} (assigned by {interaction.user})",
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "I could not assign the Muted role. Check my role position and Manage Roles permission.",
                ephemeral=True,
            )
            return
        except discord.HTTPException:
            log.exception("Failed to assign Muted role to member %s", member.id)
            await interaction.followup.send(
                "Discord rejected the role update. Please try again.", ephemeral=True
            )
            return

        await interaction.followup.send(
            f"🔇 Added the Muted role to {member.mention}."
            + (f"\n**Reason:** {reason}" if reason else ""),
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

        role = _get_muted_role(guild)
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


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MuteCog())
