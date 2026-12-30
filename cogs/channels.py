"""Channel lock controls, and the original channel plan for reference.

Building channels is /automate's job. The setup command that used to be here
compared plain names with this server's emoji names, so it would have created
144 duplicate channels and reset the permissions of 35 others.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.channel_catalog import CHANNEL_BLUEPRINT, ChannelKind
from utils.embeds import Colors, make_embed

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger(__name__)

KIND_TAG: dict[ChannelKind, str] = {
    "text": "[T]",
    "announcement": "[A]",
    "forum": "[F]",
    "voice": "[V]",
    "stage": "[S]",
    "media": "[M]",
}


class ChannelLockButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"chanlock:(?P<action>lock|unlock):(?P<channel_id>\d+)",
):
    """Persistent button to toggle lock/unlock state on a channel."""

    def __init__(
        self,
        action: str,
        channel_id: int,
        *,
        label: str | None = None,
        emoji: str | None = None,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"chanlock:{action}:{channel_id}",
            )
        )
        self.action = action
        self.channel_id = channel_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> ChannelLockButton:
        return cls(
            action=match.group("action"),
            channel_id=int(match.group("channel_id")),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not interaction.user.guild_permissions.manage_channels:
            await interaction.response.send_message(
                "You need **Manage Channels** permission to toggle channel locks.",
                ephemeral=True,
            )
            return

        channel = interaction.guild.get_channel(self.channel_id)
        if not isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
            await interaction.response.send_message("Channel not found.", ephemeral=True)
            return

        await interaction.response.defer()
        overwrite = channel.overwrites_for(interaction.guild.default_role)
        locking = self.action == "lock"
        overwrite.send_messages = False if locking else None
        overwrite.send_messages_in_threads = False if locking else None
        overwrite.create_public_threads = False if locking else None
        await channel.set_permissions(
            interaction.guild.default_role,
            overwrite=overwrite,
            reason=f"Channel {'locked' if locking else 'unlocked'} by {interaction.user}",
        )

        next_action = "unlock" if locking else "lock"
        next_btn = ChannelLockButton(
            action=next_action,
            channel_id=channel.id,
            label="Unlock Channel" if locking else "Lock Channel",
            emoji="🔓" if locking else "🔒",
            style=discord.ButtonStyle.success if locking else discord.ButtonStyle.danger,
        )
        view = discord.ui.View(timeout=None)
        view.add_item(next_btn)

        embed = make_embed(
            title=f"{'🔒 Channel Locked' if locking else '🔓 Channel Unlocked'}",
            description=(
                f"{channel.mention} has been {'locked' if locking else 'unlocked'} by {interaction.user.mention}."
            ),
            color=Colors.DANGER if locking else Colors.SUCCESS,
        )
        await interaction.edit_original_response(embed=embed, view=view)


class BlueprintView(discord.ui.View):
    """Interactive category browser for the 15-category server channel blueprint."""

    def __init__(self, author_id: int, page: int = 0) -> None:
        super().__init__(timeout=300)
        self.author_id = author_id
        self.page = page % len(CHANNEL_BLUEPRINT)

    def build_embed(self) -> discord.Embed:
        cat = CHANNEL_BLUEPRINT[self.page]
        lines = []
        for ch in cat.channels:
            tag = KIND_TAG[ch.kind]
            extra = []
            if ch.user_limit:
                extra.append(f"limit {ch.user_limit}")
            if ch.policy not in ("standard", "voice_standard"):
                extra.append(ch.policy.replace("_", " "))
            extra_str = f" *({', '.join(extra)})*" if extra else ""
            lines.append(f"`{tag}` **{ch.name}**{extra_str}")

        total_channels = sum(len(c.channels) for c in CHANNEL_BLUEPRINT)
        return make_embed(
            title=f"🗂️ Original Channel Plan ({self.page + 1}/{len(CHANNEL_BLUEPRINT)}) — {cat.name}",
            description="\n".join(lines),
            color=Colors.INFO,
            footer=f"Category policy: {cat.policy} • Total blueprint: {len(CHANNEL_BLUEPRINT)} categories, {total_channels} channels",
        )

    async def _turn(self, interaction: discord.Interaction, delta: int) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Run `/channels blueprint` to browse on your own.", ephemeral=True
            )
            return
        self.page = (self.page + delta) % len(CHANNEL_BLUEPRINT)
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="◀ Prev Category", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._turn(i, -1)

    @discord.ui.button(label="Next Category ▶", style=discord.ButtonStyle.primary)
    async def next_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._turn(i, 1)


class ChannelsCog(
    commands.GroupCog,
    group_name="channels",
    description="Lock channels, and browse the original channel plan",
):
    """Channel lock commands and the original channel plan."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    @app_commands.command(
        name="blueprint",
        description="Browse the channel plan this server was first built from",
    )
    @app_commands.guild_only()
    async def channels_blueprint(self, interaction: discord.Interaction) -> None:
        view = BlueprintView(interaction.user.id)
        await interaction.response.send_message(
            embed=view.build_embed(), view=view, ephemeral=True
        )

    @app_commands.command(name="lock", description="Lock the current channel for @everyone with an Unlock button")
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def channels_lock(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        if not isinstance(interaction.channel, (discord.TextChannel, discord.ForumChannel)):
            await interaction.response.send_message(
                "Only text or forum channels can be locked here.", ephemeral=True
            )
            return
        await interaction.response.defer()
        overwrite = interaction.channel.overwrites_for(interaction.guild.default_role)
        overwrite.send_messages = False
        overwrite.send_messages_in_threads = False
        overwrite.create_public_threads = False
        await interaction.channel.set_permissions(
            interaction.guild.default_role,
            overwrite=overwrite,
            reason=f"Locked by {interaction.user}",
        )
        view = discord.ui.View(timeout=None)
        view.add_item(
            ChannelLockButton(
                action="unlock",
                channel_id=interaction.channel.id,
                label="Unlock Channel",
                emoji="🔓",
                style=discord.ButtonStyle.success,
            )
        )
        embed = make_embed(
            title="🔒 Channel Locked",
            description=f"{interaction.channel.mention} was locked by {interaction.user.mention}.",
            color=Colors.DANGER,
        )
        await interaction.followup.send(embed=embed, view=view)

    @app_commands.command(name="unlock", description="Unlock the current channel for @everyone with a Lock button")
    @app_commands.checks.has_permissions(manage_channels=True)
    @app_commands.checks.bot_has_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def channels_unlock(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        if not isinstance(interaction.channel, (discord.TextChannel, discord.ForumChannel)):
            await interaction.response.send_message(
                "Only text or forum channels can be unlocked here.", ephemeral=True
            )
            return
        await interaction.response.defer()
        overwrite = interaction.channel.overwrites_for(interaction.guild.default_role)
        overwrite.send_messages = None
        overwrite.send_messages_in_threads = None
        overwrite.create_public_threads = None
        await interaction.channel.set_permissions(
            interaction.guild.default_role,
            overwrite=overwrite,
            reason=f"Unlocked by {interaction.user}",
        )
        view = discord.ui.View(timeout=None)
        view.add_item(
            ChannelLockButton(
                action="lock",
                channel_id=interaction.channel.id,
                label="Lock Channel",
                emoji="🔒",
                style=discord.ButtonStyle.danger,
            )
        )
        embed = make_embed(
            title="🔓 Channel Unlocked",
            description=f"{interaction.channel.mention} was unlocked by {interaction.user.mention}.",
            color=Colors.SUCCESS,
        )
        await interaction.followup.send(embed=embed, view=view)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(ChannelsCog(bot))
