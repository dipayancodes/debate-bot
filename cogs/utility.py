"""Core utility slash commands with interactive buttons and modals."""

from __future__ import annotations

import io
import json
import logging
import math
import re
import time
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.cards import CardView
from utils.embeds import Colors, discord_ts, make_embed
from utils.member_cards import profile_card, server_info_card, user_info_card
from utils.progression import PROGRESSION_RANKS, progression_role
from utils.role_mutes import find_muted_category, get_muted_role
from utils.server_dump import collect_server_dump, dump_filename, render_json

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.utility")


HELP_SECTIONS: dict[str, tuple[str, str, str, list[tuple[str, str]]]] = {
    "overview": ("🏠", "Overview", "Command Center", []),
    "debates": ("⚖️", "Debates", "Debate System", [
        ("/debate create · topics · list · info", "Open a lobby, browse motions, or inspect a debate."),
        ("/debate challenge · accept · decline · rematch", "1v1 challenges and re-runs."),
        ("/debate open · register · schedule · coinflip", "Forum lobbies, signups, and side assignment."),
        ("/debate cancel · forfeit", "End a debate early (host, staff, or a participant)."),
        ("/debate setup", "Default channel, round length, and voting timers."),
        ("/timer start · next · skip · pause · prep", "Live speech timers for 9 debate formats."),
        ("/poi", "Offer a Point of Information during a speech."),
        ("/audience vote", "Cast an audience vote while voting is open."),
        ("/judge panel · ballot · result · feedback", "Adjudication for Judges and Chief Adjudicators."),
        ("/archive save · search · export", "Save and look up finished debates."),
    ]),
    "ranks": ("📈", "Ranks & Stats", "Progression, Cards & Leaderboards", [
        ("/profile", "Your profile: messages, voice time, debate record, and your place."),
        ("/rank", "Your rank, and how far it is to the next one."),
        ("/leaderboard", "Who leads by points, messages, voice time, wins, or debates."),
        ("/history", "Every debate you have finished, newest first."),
        ("/achievements", "The badges you have earned, and those still open."),
        ("/stats overview · head-to-head", "Your debate record and activity, or two debaters side by side."),
        ("/season info", "How long the season still runs, and who leads it."),
        ("Automatic posts", "New ranks and achievements in #member-milestones, each month's leaderboard in #leaderboard."),
        ("Ranks", "Newcomer → Debater → Advocate → Orator → Rhetorician → Strategist → Veteran → Grandmaster."),
    ]),
    "topics": ("💡", "Topics", "Topics, Research & Polls", [
        ("/topic random · current", "Generate a balanced motion, optionally from live news."),
        ("/topic research", "Research a motion against current web sources."),
        ("/topic suggest · vote · history", "Submit motions for staff review, or vote between two."),
        ("/poll create · quick", "Live button polls with progress bars."),
        ("Automatic posts", "Topic of the Day at 00:00 UTC, Topic of the Week on Mondays."),
    ]),
    "tools": ("🧠", "Coaching", "Debate Tools & Practice", [
        ("/debate-tools coach · practice · rebuttal", "Feedback on a speech, sparring, counter-arguments."),
        ("/debate-tools build · steelman · summary", "Case outlines, charitable opposing cases, neutral recaps."),
        ("/debate-tools factcheck · evidence", "Check a claim or gather sources from the web."),
        ("/debate-tools fallacy-check · explain-format", "Spot fallacies; learn a format's rules."),
        ("/practice solo · drill · partner", "Self-practice prompts and partner matching."),
        ("/matchmaking join · leave", "Queue up for an opponent."),
        ("/fallacy daily · /glossary · /trivia · /formats · /resources", "Learning references."),
        ("/changemymind · /devilsadvocate · /hottake", "Engagement prompts with reaction buttons."),
    ]),
    "tournaments": ("🏆", "Tournaments", "Tournament Management", [
        ("/tournament create · signup · withdraw", "Open a bracket and manage entries."),
        ("/tournament seed · advance · report", "Seed by record, pair rounds, record results."),
        ("/tournament standings · bracket", "Image cards of the current state."),
        ("/tournament schedule · announce · champion", "Notices and crowning the winner."),
    ]),
    "moderation": ("🛡️", "Moderation", "Moderation Tools", [
        ("/mod warn · warnings · history", "Issue and review warnings and the full record."),
        ("/mod purge · slowmode", "Bulk delete and rate-limit a channel."),
        ("/mute add · config · /unmute", "24-hour mutes. The person only sees their own channel, with a timer."),
        ("/ban · /unban", "Ban with a private notice and appeal link."),
        ("/automod status · config · test · scan_history", "Automated moderation controls and dry-runs."),
        ("Escalation", "3 active warnings → 24h mute · 3 active mute strikes → ban."),
        ("Report DM Advertising", "Right-click a member → Apps to report DM spam."),
        ("/invites who · by · top", "Who invited a member, everyone they invited, and the top inviters."),
    ]),
    "server": ("🧰", "Server Setup", "Roles, Channels & Panels", [
        ("/roles setup_server · catalog", "Create, colour and arrange the 100-role blueprint."),
        ("/roles panel · assign", "Self-assign hub, and staff role granting."),
        ("/automate", "Set up the server changes the owner asked for (owner only)."),
        ("/channels lock · unlock", "Lock a channel with a toggle button."),
        ("/reportpanel · /supportpanel", "Post the private ticket panels."),
        ("/rulespanel · /guidepanel", "Publish the rules and the server guide."),
        ("/faqpanel", "Publish the FAQ as plain text in #faq."),
        ("/rolespanel", "Post the Self-Assign Role Hub in #roles."),
    ]),
    "utility": ("⚙️", "Utilities", "Utilities & Admin", [
        ("/help · /ping", "This menu, and latency/uptime."),
        ("/serverinfo · /userinfo", "Inspect the server or a member."),
        ("/announce", "Publish an announcement with an Acknowledge counter."),
        ("/settings · /setup", "Personal DM reminders, and feature toggles."),
        ("/uptime", "How long the bot has been running since its last restart (admin)."),
        ("/diagnostics", "Admin health check: config, channels, roles, permissions."),
        ("/fetch", "Export every role, channel and permission as a JSON file (admin)."),
        ("/sync", "Re-sync slash commands (admin)."),
    ]),
}

_SECTION_COLORS = {
    "overview": Colors.PRIMARY, "debates": Colors.PRIMARY, "ranks": Colors.SUCCESS,
    "topics": Colors.INFO, "tools": Colors.INFO, "tournaments": Colors.WARNING,
    "moderation": Colors.DANGER, "server": Colors.SUCCESS, "utility": Colors.NEUTRAL,
}


class HelpCenterView(discord.ui.View):
    """Interactive tabbed Help Center covering every command group."""

    def __init__(self, author_id: int) -> None:
        super().__init__(timeout=300)
        self.author_id = author_id
        for index, (key, (emoji, label, _title, _rows)) in enumerate(HELP_SECTIONS.items()):
            self.add_item(
                _HelpSectionButton(
                    key,
                    label=label,
                    emoji=emoji,
                    row=index // 3,
                    style=discord.ButtonStyle.primary
                    if key == "overview"
                    else discord.ButtonStyle.secondary,
                )
            )

    @staticmethod
    def build_page(section: str) -> discord.Embed:
        emoji, label, title, rows = HELP_SECTIONS.get(section, HELP_SECTIONS["overview"])
        if section == "overview":
            lines = [
                "Everything here runs on **slash commands** and **interactive buttons**.",
                "Use them in any chat. The answer comes in **#bot-commands**, and you are pinged there.",
                "Pick a category below to see its commands.",
                "",
            ]
            for key, (sec_emoji, sec_label, sec_title, sec_rows) in HELP_SECTIONS.items():
                if key == "overview":
                    continue
                lines.append(f"{sec_emoji} **{sec_label}** — {sec_title} ({len(sec_rows)} entries)")
            return make_embed(
                title="⚖️ Debate — Command Center",
                description="\n".join(lines),
                color=Colors.PRIMARY,
                footer="Buttons below switch sections • this menu is only usable by you",
            )

        body = "\n".join(f"**{cmd}**\n{desc}" for cmd, desc in rows)
        return make_embed(
            title=f"{emoji} Help — {title}",
            description=body,
            color=_SECTION_COLORS.get(section, Colors.PRIMARY),
            footer="Use the buttons to switch sections",
        )

    async def switch(self, interaction: discord.Interaction, section: str) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Run `/help` yourself to control your own Help Center.", ephemeral=True
            )
            return
        for item in self.children:
            if isinstance(item, _HelpSectionButton):
                item.style = (
                    discord.ButtonStyle.primary
                    if item.section == section
                    else discord.ButtonStyle.secondary
                )
        await interaction.response.edit_message(embed=self.build_page(section), view=self)


class _HelpSectionButton(discord.ui.Button):
    """One Help Center tab."""

    def __init__(self, section: str, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self.section = section

    async def callback(self, interaction: discord.Interaction) -> None:
        view: HelpCenterView = self.view  # type: ignore[assignment]
        await view.switch(interaction, self.section)


def _websocket_time(bot: DebateBot) -> str:
    """How fast Discord answers. Unknown until it has answered once after a start."""
    return f"{round(bot.latency * 1000)} ms" if math.isfinite(bot.latency) else "not measured yet"


def running_for(seconds: float) -> str:
    """3 days 4 hours, 12 minutes 5 seconds, 8 seconds: the two largest units."""
    left, parts = max(0, int(seconds)), []
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute"), (1, "second")):
        amount, left = divmod(left, size)
        if amount:
            parts.append(f"{amount} {unit}{'' if amount == 1 else 's'}")
    return " ".join(parts[:2]) or "0 seconds"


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
        uptime = int(time.time() - self.bot.started_at)
        embed = make_embed(
            title="🏓 Pong!",
            description=(
                f"**WebSocket:** `{_websocket_time(self.bot)}`\n"
                f"**API Round-trip:** `{api_ms} ms`\n"
                f"**Uptime:** `{uptime}s`"
            ),
            color=Colors.SUCCESS,
        )
        await interaction.edit_original_response(embed=embed, view=self)


class ServerInfoView(CardView):
    """Interactive inspection buttons for /serverinfo."""

    def __init__(self, guild: discord.Guild) -> None:
        super().__init__()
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


class UserInfoView(CardView):
    """Shortcut button to inspect a member's debate stats from /userinfo."""

    def __init__(self, bot: DebateBot, target: discord.Member) -> None:
        super().__init__()
        self.bot = bot
        self.target = target

    @discord.ui.button(label="View Debate Profile", emoji="⚖️", style=discord.ButtonStyle.primary)
    async def debate_profile(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not interaction.guild_id or interaction.guild is None:
            return
        from cogs.rankings import MemberCardView

        await interaction.response.defer(ephemeral=True, thinking=True)
        card = await profile_card(self.bot, self.target)
        await MemberCardView(self.bot, self.target, profile_card).send(interaction, card, ephemeral=True)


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


def _fetch_summary(dump: dict[str, Any], hidden: list[discord.abc.GuildChannel]) -> str:
    """The message above a /fetch file: what is in it, and anything it is missing."""
    counts = dump["counts"]
    threads = f"{counts['threads']} open thread{'' if counts['threads'] == 1 else 's'}"
    lines = [
        f"**{discord.utils.escape_markdown(dump['server']['name'])}**: "
        f"{counts['roles']} roles, {counts['categories']} categories, {counts['channels']} channels "
        f"and {threads}{', with all their permissions' if dump['complete'] else ''}."
    ]
    if hidden:
        # The bot cannot name these, but Discord shows the name to an admin who can see them.
        shown = " ".join(f"<#{channel.id}>" for channel in hidden[:20])
        more = f" and {len(hidden) - 20} more" if len(hidden) > 20 else ""
        lines.append(
            f"⚠️ **{len(hidden)} hidden from me:** {shown}{more}\n"
            "Discord won't tell me their names or permissions, so the file only has their IDs. "
            "Give my role **View Channel** there, or **Administrator**, then run `/fetch` again."
        )
    unread = dump["missing"][1:] if hidden else dump["missing"]
    if unread:
        lines.append(f"⚠️ Discord would not give me the {' or the '.join(unread)}.")
    return "\n".join(lines)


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
        uptime = int(time.time() - self.bot.started_at)
        embed = make_embed(
            title="🏓 Pong!",
            description=f"**WebSocket:** `{_websocket_time(self.bot)}`\n**Uptime:** `{uptime}s`",
            color=Colors.SUCCESS,
        )
        await interaction.response.send_message(embed=embed, view=PingView(self.bot))

    @app_commands.command(name="uptime", description="Admin: how long the bot has been running since its last restart")
    @app_commands.default_permissions(administrator=True)  # Hides it from everyone else.
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def uptime_cmd(self, interaction: discord.Interaction) -> None:
        started = self.bot.started_at
        await interaction.response.send_message(
            f"⏱️ The bot has been running for **{running_for(time.time() - started)}**.\n"
            f"Last restart: {discord_ts(started, 'F')}",
            ephemeral=True,
        )

    @app_commands.command(name="serverinfo", description="Display server info with inspection buttons")
    @app_commands.guild_only()
    async def serverinfo_cmd(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        assert guild is not None
        await interaction.response.defer()
        # The ID is in the message, because nobody can copy it out of a picture
        await ServerInfoView(guild).send(
            interaction, await server_info_card(guild), content=f"Server ID: `{guild.id}`"
        )

    @app_commands.command(name="userinfo", description="The facts about an account: when it joined, its roles, its ID")
    @app_commands.describe(member="Member to inspect (defaults to you)")
    @app_commands.guild_only()
    async def userinfo_cmd(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        target = member or interaction.user
        if not isinstance(target, discord.Member):
            await interaction.response.send_message("Member not found.", ephemeral=True)
            return
        await interaction.response.defer()
        # Nothing in a picture can be clicked or copied, so the member and the ID are in the message too
        await UserInfoView(self.bot, target).send(
            interaction, await user_info_card(target), content=f"{target.mention} `{target.id}`",
            allowed_mentions=discord.AllowedMentions.none(),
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

    @app_commands.command(
        name="diagnostics",
        description="Admin health check: config IDs, roles, permissions, and services",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def diagnostics_cmd(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        assert guild is not None
        await interaction.response.defer(ephemeral=True)

        cfg = self.bot.config
        ok, warn, bad = [], [], []

        # --- Configured channel IDs actually resolve in this guild ---
        channel_fields = {
            "Mod log": cfg.moderation_log_channel_id,
            "Warning log": cfg.warning_log_channel_id,
            "Mute log": cfg.mute_log_channel_id,
            "Ban log": cfg.ban_log_channel_id,
            "AI review log": cfg.ai_review_log_channel_id,
            "Promotion log": cfg.promotion_log_channel_id,
            "Language log": cfg.language_mod_log_channel_id,
            "Mod actions log": cfg.mod_actions_log_channel_id,
            "Bot log": cfg.bot_log_channel_id,
            "Welcome": cfg.welcome_channel_id,
            "Server guide": cfg.server_guide_channel_id,
            "Member milestones": cfg.member_milestones_channel_id,
            "Join-to-create hub": cfg.create_room_hub_channel_id,
        }
        unset = [name for name, cid in channel_fields.items() if not cid]
        broken = [
            f"{name} (`{cid}`)"
            for name, cid in channel_fields.items()
            if cid and guild.get_channel(cid) is None
        ]
        resolved = len(channel_fields) - len(unset) - len(broken)
        ok.append(f"**Log/system channels:** `{resolved}/{len(channel_fields)}` resolved")
        if unset:
            warn.append(f"**Not configured:** {', '.join(unset)}")
        if broken:
            bad.append(f"**Channel IDs not found in this server:** {', '.join(broken)}")

        named = len(cfg.channel_ids) + len(cfg.forum_ids)
        missing_named = [
            key
            for key, cid in {**cfg.channel_ids, **cfg.forum_ids}.items()
            if guild.get_channel(cid) is None
        ]
        ok.append(f"**Named channels/forums mapped by ID:** `{named - len(missing_named)}/{named}`")
        if missing_named:
            bad.append(f"**Mapped IDs missing:** {', '.join(missing_named[:10])}")
        if named == 0:
            warn.append(
                "**No channel IDs set** — resolution falls back to name matching, "
                "which is ambiguous when two channels share a name."
            )

        # --- Role wiring and hierarchy ---
        me = guild.me
        muted = get_muted_role(guild, cfg)
        if muted is None:
            bad.append("**Muted role not found** — role mutes cannot be applied.")
        elif me is not None and muted >= me.top_role:
            bad.append(
                f"**Muted ({muted.mention}) is at or above my top role** "
                f"({me.top_role.mention}) — mutes will fail."
            )
        else:
            ok.append(f"**Muted role:** {muted.mention} (below my top role)")
            if find_muted_category(guild, cfg) is None:
                warn.append("**No Muted category.** I will make one when somebody is muted.")
            visible = [
                channel.mention for channel in guild.channels
                if not isinstance(channel, discord.CategoryChannel) and channel.permissions_for(muted).view_channel
            ]
            if visible:
                warn.append(f"**Muted members can see {len(visible)} channel(s):** {', '.join(visible[:10])}")

        rank_present, rank_above = 0, []
        for index in range(len(PROGRESSION_RANKS)):
            role = progression_role(guild, cfg, index)
            if role is None:
                continue
            rank_present += 1
            if me is not None and role >= me.top_role:
                rank_above.append(role.name)
        ok.append(f"**Progression roles found:** `{rank_present}/{len(PROGRESSION_RANKS)}`")
        if rank_present < len(PROGRESSION_RANKS):
            warn.append("Some progression rank roles are missing; run `/roles setup_server`.")
        if rank_above:
            bad.append(f"**Rank roles above my top role:** {', '.join(rank_above)}")

        # --- My own permissions ---
        needed = {
            "manage_roles": "assign ranks & mutes",
            "manage_channels": "channel setup & locks",
            "manage_messages": "delete violations",
            "manage_threads": "debate arenas",
            "moderate_members": "moderation commands",
            "ban_members": "bans & appeals",
            "read_message_history": "context & backfill",
            "embed_links": "all embeds",
            "attach_files": "profile & ranking cards",
        }
        perms = me.guild_permissions if me is not None else discord.Permissions.none()
        lacking = [f"`{name}` ({why})" for name, why in needed.items() if not getattr(perms, name, False)]
        if lacking:
            bad.append("**Missing permissions:** " + ", ".join(lacking))
        else:
            ok.append("**Permissions:** all required permissions granted")

        # --- Services ---
        groq = getattr(self.bot, "groq_moderator", None)
        if groq is None or not groq.is_configured:
            bad.append("**GROQ_API_KEY not set** — AI moderation and all AI tools are disabled.")
        else:
            stats = groq.stats
            ok.append(
                f"**Groq:** `{groq.active_text_model}` / `{groq.active_safety_model}` • "
                f"calls `{stats['text_calls']}` • cache `{stats['cache_hits']}` • "
                f"retries `{stats['retries']}` • failures `{stats['failures']}`"
            )
        ok.append(
            f"**Web search:** keyless (Google News RSS + DuckDuckGo) • "
            f"`{cfg.web_search_max_results}` results, `{cfg.web_search_extract_articles}` extracted • "
            f"cache `{cfg.search_cache_hours}h` • `{cfg.search_user_daily_cap}`/day per member"
        )

        automod = self.bot.get_cog("AIModerationCog")
        if automod is not None:
            ok.append(f"**Moderation queue:** `{automod.queue.qsize()}` job(s) pending")

        settings = await self.bot.db.get_guild_settings(guild.id)
        ok.append(
            f"**Automod enabled:** `{bool(settings.get('ai_mod_enabled', 1))}` • "
            f"sensitivity `{settings.get('ai_sensitivity', 'balanced')}`"
        )
        ok.append(
            f"**Escalation:** `{cfg.warnings_before_mute}` warnings "
            f"(`{cfg.warning_active_minutes}`m window) → mute → "
            f"`{cfg.mute_strikes_before_ban}` strikes → ban"
        )
        ladder = ", ".join(f"{t:,}" for _n, t, _a in PROGRESSION_RANKS)
        ok.append(f"**Rank ladder:** `{ladder}`")
        ok.append(f"**Slash commands synced:** `{self.bot.synced_command_count}`")

        # --- Render ---
        if bad:
            colour, headline = Colors.DANGER, f"❌ {len(bad)} problem(s) need attention"
        elif warn:
            colour, headline = Colors.WARNING, f"⚠️ {len(warn)} warning(s)"
        else:
            colour, headline = Colors.SUCCESS, "✅ Everything checks out"

        embed = make_embed(
            title="🩺 Bot Diagnostics",
            description=headline,
            color=colour,
            footer=f"{guild.name} • {len(guild.channels)} channels • {len(guild.roles)} roles",
        )
        for title, items, limit in (
            ("❌ Problems", bad, 1024),
            ("⚠️ Warnings", warn, 1024),
            ("✅ Healthy", ok, 1024),
        ):
            if not items:
                continue
            text = "\n".join(f"• {line}" for line in items)
            embed.add_field(name=title, value=text[:limit], inline=False)

        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(
        name="fetch",
        description="Admin: post a JSON file of every role, channel and permission in this chat",
    )
    @app_commands.default_permissions(administrator=True)  # Hides it from everyone else.
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def fetch_cmd(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        assert guild is not None
        await interaction.response.defer()
        try:
            dump, hidden = await collect_server_dump(self.bot, guild, interaction.user)
        except discord.HTTPException as exc:
            log.warning("/fetch could not read guild %s: %s", guild.id, exc)
            await interaction.followup.send(
                f"Discord did not return the server data (error {exc.status}). "
                "Run `/fetch` again in a minute."
            )
            return

        data = render_json(dump).encode("utf-8")
        if len(data) > interaction.filesize_limit:
            data = json.dumps(dump, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            await interaction.followup.send(
                _fetch_summary(dump, hidden),
                file=discord.File(io.BytesIO(data), filename=dump_filename(dump)),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException as exc:
            log.warning("/fetch could not upload to channel %s: %s", interaction.channel_id, exc)
            await interaction.followup.send(
                f"Discord refused the file here: {exc.text or exc.status}. "
                "Check that I have **Attach Files** in this channel, then run `/fetch` again."
            )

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
