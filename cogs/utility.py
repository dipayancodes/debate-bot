"""Core utility slash commands with interactive buttons and modals."""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import Colors, discord_ts, make_embed

if TYPE_CHECKING:
    from bot import DebateBot


class HelpCenterView(discord.ui.View):
    """Interactive tabbed Help Center using buttons."""

    def __init__(self, author_id: int) -> None:
        super().__init__(timeout=180)
        self.author_id = author_id

    @staticmethod
    def build_page(section: str) -> discord.Embed:
        if section == "debates":
            return make_embed(
                title="⚖️ Help — Debate System",
                description=(
                    "Run structured, timed debates with ELO rankings and community voting!\n\n"
                    "• `/debate create` — Open a lobby (or leave topic blank for a popup form)\n"
                    "• `/debate topics` — Browse curated topics & launch in one click\n"
                    "• `/debate list` — View open, active, and voting debates\n"
                    "• `/debate profile [member]` — View ELO, W/L/D, and win rate\n"
                    "• `/debate leaderboard` — Server rankings with sort & page buttons\n"
                    "• `/debate setup` — Configure default round lengths & channels"
                ),
                color=Colors.PRIMARY,
                footer="All debate actions use live buttons — join, start, advance, and vote!",
            )
        if section == "polls":
            return make_embed(
                title="📊 Help — Interactive Polls",
                description=(
                    "Create real-time polls with live progress bars and clickable buttons.\n\n"
                    "• `/poll create` — Up to 5 options, single or multi-select, optional timer\n"
                    "• `/poll quick` — Instant Yes / No / Abstain button poll\n\n"
                    "**Buttons:** Click any option to toggle your vote, `Refresh` to sync, or `Close Poll` (creator/mod)."
                ),
                color=Colors.INFO,
            )
        if section == "moderation":
            return make_embed(
                title="🛡️ Help — AI & Manual Moderation",
                description=(
                    "Context-aware Groq AI moderation + manual slash tools with escalation (`3 warnings = 1 mute`, `3 mutes = 1 ban`).\n\n"
                    "• `/aimod status` — Live Groq models, queue stats & toggle buttons\n"
                    "• `/aimod config` — Sensitivity, confidence threshold & mod-log settings\n"
                    "• `/aimod scan_history` — Seed channel context history\n"
                    "• `/aimod test` — Dry-run AI evaluation without punishing\n"
                    "• `/mod purge`, `/mod timeout`, `/mod warn`, `/mod warnings`, `/mod history`, `/mod slowmode`"
                ),
                color=Colors.WARNING,
            )
        if section == "utility":
            return make_embed(
                title="🧰 Help — Roles, Channels, Utilities & Admin",
                description=(
                    "Server structure, roles, utilities, and admin tools powered by buttons and modals.\n\n"
                    "• `/roles setup_server` — Create, color & arrange all 100 roles\n"
                    "• `/roles panel` — Post the permanent Self-Assign Role Hub with toggle buttons\n"
                    "• `/roles catalog` & `/roles assign <member>` — Browse or staff-assign roles\n"
                    "• `/channels setup_server` — Create all 15 categories / 179 channels & role permissions\n"
                    "• `/channels blueprint` — Browse channel layout & policies\n"
                    "• `/channels lock` / `/channels unlock` — Lock or unlock channels with toggle buttons\n"
                    "• `/reportpanel` & `/supportpanel` — Post private Report & Support ticket panels\n"
                    "• `/rulespanel` & `/guidepanel` — Post server rules & newcomer server guide\n"
                    "• `/help`, `/ping`, `/serverinfo`, `/userinfo`, `/announce`, `/sync`"
                ),
                color=Colors.SUCCESS,
            )
        return make_embed(
            title="🤖 Modern Debate Bot — Command Center",
            description=(
                "Welcome! Everything in this bot is powered by **Slash Commands (`/`)** and **Interactive Buttons**.\n\n"
                "Choose a category below to explore commands:\n"
                "• ⚖️ **Debates** — Lobbies, round timers, voting, ELO leaderboard\n"
                "• 📊 **Polls** — Live button polls with progress bars\n"
                "• 🛡️ **Moderation** — Purge, timeout, warnings, slowmode\n"
                "• 🧰 **Roles & Utilities** — 100-role setup, self-assign hub, info & announcements"
            ),
            color=Colors.PRIMARY,
            footer="Use the buttons below to switch sections.",
        )

    async def _switch(self, interaction: discord.Interaction, section: str) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Run `/help` yourself to control your own Help Center.", ephemeral=True
            )
            return
        await interaction.response.edit_message(embed=self.build_page(section), view=self)

    @discord.ui.button(label="Overview", emoji="🏠", style=discord.ButtonStyle.secondary)
    async def overview_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._switch(interaction, "overview")

    @discord.ui.button(label="Debates", emoji="⚖️", style=discord.ButtonStyle.primary)
    async def debates_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._switch(interaction, "debates")

    @discord.ui.button(label="Polls", emoji="📊", style=discord.ButtonStyle.primary)
    async def polls_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._switch(interaction, "polls")

    @discord.ui.button(label="Moderation", emoji="🛡️", style=discord.ButtonStyle.secondary)
    async def mod_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._switch(interaction, "moderation")

    @discord.ui.button(label="Utilities", emoji="🧰", style=discord.ButtonStyle.secondary)
    async def util_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._switch(interaction, "utility")


class PingView(discord.ui.View):
    """Interactive refresh button for /ping."""

    def __init__(self, bot: DebateBot) -> None:
        super().__init__(timeout=120)
        self.bot = bot

    @discord.ui.button(label="Refresh Latency", emoji="🔄", style=discord.ButtonStyle.primary)
    async def refresh(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        start = time.perf_counter()
        await interaction.response.defer()
        api_ms = round((time.perf_counter() - start) * 1000)
        ws_ms = round(self.bot.latency * 1000)
        uptime = int(time.time() - self.bot.started_at)
        embed = make_embed(
            title="🏓 Pong!",
            description=(
                f"**WebSocket:** `{ws_ms} ms`\n"
                f"**API Round-trip:** `{api_ms} ms`\n"
                f"**Uptime:** `{uptime}s`"
            ),
            color=Colors.SUCCESS,
        )
        await interaction.edit_original_response(embed=embed, view=self)


class ServerInfoView(discord.ui.View):
    """Interactive inspection buttons for /serverinfo."""

    def __init__(self, guild: discord.Guild) -> None:
        super().__init__(timeout=180)
        self.guild = guild

    @discord.ui.button(label="Show Icon", emoji="🖼️", style=discord.ButtonStyle.secondary)
    async def icon_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not self.guild.icon:
            await interaction.response.send_message(
                "This server does not have an icon.", ephemeral=True
            )
            return
        embed = make_embed(title=f"🖼️ {self.guild.name} Icon", color=Colors.INFO)
        embed.set_image(url=self.guild.icon.url)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Top Roles", emoji="🏷️", style=discord.ButtonStyle.secondary)
    async def roles_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        roles = [r.mention for r in reversed(self.guild.roles) if not r.is_default()][:20]
        embed = make_embed(
            title=f"🏷️ Roles ({len(self.guild.roles) - 1})",
            description=" ".join(roles) if roles else "No custom roles.",
            color=Colors.INFO,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)


class UserInfoView(discord.ui.View):
    """Shortcut button to inspect a member's debate stats from /userinfo."""

    def __init__(self, bot: DebateBot, target: discord.Member) -> None:
        super().__init__(timeout=180)
        self.bot = bot
        self.target = target

    @discord.ui.button(label="View Debate Profile", emoji="⚖️", style=discord.ButtonStyle.primary)
    async def debate_profile(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not interaction.guild_id:
            return
        stats = await self.bot.db.get_user_stats(interaction.guild_id, self.target.id)
        total = stats["wins"] + stats["losses"] + stats["draws"]
        win_rate = round((stats["wins"] / total) * 100) if total else 0
        embed = make_embed(
            title=f"⚖️ Debate Profile — {self.target.display_name}",
            description=(
                f"**ELO Rating:** `{stats['elo']}`\n"
                f"**Record:** `{stats['wins']}W - {stats['losses']}L - {stats['draws']}D` ({win_rate}% win rate)\n"
                f"**Debates Joined:** `{stats['debates_joined']}`\n"
                f"**Votes Cast:** `{stats['votes_cast']}`"
            ),
            color=Colors.PRIMARY,
        )
        embed.set_thumbnail(url=self.target.display_avatar.url)
        await interaction.response.send_message(embed=embed, ephemeral=True)


class AckButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"util:ack:(?P<count>\d+)",
):
    """Persistent acknowledgment counter button for announcements."""

    def __init__(self, count: int = 0) -> None:
        super().__init__(
            discord.ui.Button(
                label=f"Acknowledge ({count})",
                emoji="👍",
                style=discord.ButtonStyle.secondary,
                custom_id=f"util:ack:{count}",
            )
        )
        self.count = count

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> AckButton:
        return cls(count=int(match.group("count")))

    async def callback(self, interaction: discord.Interaction) -> None:
        new_count = self.count + 1
        view = discord.ui.View(timeout=None)
        view.add_item(AckButton(count=new_count))
        if interaction.message:
            await interaction.response.edit_message(view=view)
        else:
            await interaction.response.send_message("Acknowledged!", ephemeral=True)


class AnnouncementModal(discord.ui.Modal, title="Create Announcement"):
    """Modal popup for crafting a rich announcement embed."""

    headline = discord.ui.TextInput(
        label="Title",
        placeholder="e.g. Weekly Debate Tournament Starts Tonight!",
        max_length=120,
    )
    body = discord.ui.TextInput(
        label="Message",
        style=discord.TextStyle.paragraph,
        placeholder="Write the announcement details...",
        max_length=2000,
    )
    footer_note = discord.ui.TextInput(
        label="Footer (optional)",
        required=False,
        placeholder="e.g. Hosted by the Debate Staff",
        max_length=100,
    )

    def __init__(self, channel: discord.TextChannel, mention_everyone: bool) -> None:
        super().__init__()
        self.target_channel = channel
        self.mention_everyone = mention_everyone

    async def on_submit(self, interaction: discord.Interaction) -> None:
        embed = make_embed(
            title=f"📢 {self.headline.value}",
            description=self.body.value,
            color=Colors.PRIMARY,
            footer=self.footer_note.value or f"Announced by {interaction.user.display_name}",
        )
        view = discord.ui.View(timeout=None)
        view.add_item(AckButton(count=0))
        content = "@everyone" if self.mention_everyone else None
        await self.target_channel.send(
            content=content,
            embed=embed,
            view=view,
            allowed_mentions=discord.AllowedMentions(everyone=self.mention_everyone),
        )
        await interaction.response.send_message(
            f"Announcement posted in {self.target_channel.mention}!", ephemeral=True
        )


class SyncView(discord.ui.View):
    """Interactive slash-command sync buttons for admins."""

    def __init__(self, bot: DebateBot, author_id: int) -> None:
        super().__init__(timeout=60)
        self.bot = bot
        self.author_id = author_id

    @discord.ui.button(label="Sync This Server (Instant)", emoji="⚡", style=discord.ButtonStyle.primary)
    async def sync_guild(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.author_id or not interaction.guild:
            await interaction.response.send_message("Unauthorized.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        self.bot.tree.copy_global_to(guild=interaction.guild)
        synced = await self.bot.tree.sync(guild=interaction.guild)
        await interaction.followup.send(
            f"Synced **{len(synced)}** command(s) to **{interaction.guild.name}**.",
            ephemeral=True,
        )

    @discord.ui.button(label="Sync Global", emoji="🌐", style=discord.ButtonStyle.secondary)
    async def sync_global(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Unauthorized.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        synced = await self.bot.tree.sync()
        await interaction.followup.send(
            f"Synced **{len(synced)}** global command(s). Global propagation can take up to 1 hour.",
            ephemeral=True,
        )


class UtilityCog(commands.Cog):
    """General slash commands with interactive buttons."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    @app_commands.command(name="help", description="Open the interactive bot Help Center")
    async def help_cmd(self, interaction: discord.Interaction) -> None:
        embed = HelpCenterView.build_page("overview")
        view = HelpCenterView(interaction.user.id)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="ping", description="Check bot latency and uptime")
    async def ping_cmd(self, interaction: discord.Interaction) -> None:
        ws_ms = round(self.bot.latency * 1000)
        uptime = int(time.time() - self.bot.started_at)
        embed = make_embed(
            title="🏓 Pong!",
            description=f"**WebSocket:** `{ws_ms} ms`\n**Uptime:** `{uptime}s`",
            color=Colors.SUCCESS,
        )
        await interaction.response.send_message(embed=embed, view=PingView(self.bot))

    @app_commands.command(name="serverinfo", description="Display server info with inspection buttons")
    @app_commands.guild_only()
    async def serverinfo_cmd(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        assert guild is not None
        embed = make_embed(
            title=f"🏰 {guild.name}",
            description=(
                f"**Owner:** {guild.owner.mention if guild.owner else f'<@{guild.owner_id}>'}\n"
                f"**Members:** `{guild.member_count}`\n"
                f"**Channels:** `{len(guild.text_channels)}` text • `{len(guild.voice_channels)}` voice\n"
                f"**Boost Level:** Tier `{guild.premium_tier}` (`{guild.premium_subscription_count}` boosts)\n"
                f"**Created:** {discord_ts(guild.created_at.timestamp(), 'D')}"
            ),
            color=Colors.INFO,
            footer=f"Server ID: {guild.id}",
        )
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        await interaction.response.send_message(embed=embed, view=ServerInfoView(guild))

    @app_commands.command(name="userinfo", description="Inspect a member and view their debate profile")
    @app_commands.describe(member="Member to inspect (defaults to you)")
    @app_commands.guild_only()
    async def userinfo_cmd(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        target = member or interaction.user
        if not isinstance(target, discord.Member):
            await interaction.response.send_message("Member not found.", ephemeral=True)
            return
        roles = [r.mention for r in reversed(target.roles) if not r.is_default()][:8]
        joined = discord_ts(target.joined_at.timestamp(), "R") if target.joined_at else "—"
        created = discord_ts(target.created_at.timestamp(), "D")
        embed = make_embed(
            title=f"👤 {target.display_name}",
            description=(
                f"**Username:** `{target}` (`{target.id}`)\n"
                f"**Joined Server:** {joined}\n"
                f"**Account Created:** {created}\n"
                f"**Top Roles:** {' '.join(roles) if roles else 'None'}"
            ),
            color=target.color if target.color.value else Colors.PRIMARY,
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        await interaction.response.send_message(
            embed=embed, view=UserInfoView(self.bot, target)
        )

    @app_commands.command(name="announce", description="Open a modal to publish an announcement with an Ack button")
    @app_commands.describe(
        channel="Channel to post the announcement in (defaults to current)",
        mention_everyone="Ping @everyone on the announcement",
    )
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.guild_only()
    async def announce_cmd(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        mention_everyone: bool = False,
    ) -> None:
        target = channel or interaction.channel
        if not isinstance(target, discord.TextChannel):
            await interaction.response.send_message(
                "Please choose a standard text channel.", ephemeral=True
            )
            return
        await interaction.response.send_modal(AnnouncementModal(target, mention_everyone))

    @app_commands.command(name="sync", description="Admin command to sync slash commands")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def sync_cmd(self, interaction: discord.Interaction) -> None:
        embed = make_embed(
            title="🔄 Slash Command Sync",
            description="Choose whether to sync commands to this server immediately or globally.",
            color=Colors.INFO,
        )
        await interaction.response.send_message(
            embed=embed, view=SyncView(self.bot, interaction.user.id), ephemeral=True
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(UtilityCog(bot))
