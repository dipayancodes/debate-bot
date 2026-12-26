"""PNG-rendered rankings, profiles, stats, head-to-head, achievements, and season commands."""

from __future__ import annotations

import io
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import Colors, make_embed
from utils.image_cards import (
    fetch_avatar_bytes,
    render_head_to_head_card_sync,
    render_in_thread,
    render_leaderboard_card_sync,
    render_profile_card_sync,
    render_simple_summary_card_sync,
)
from utils.progression import (
    PROGRESSION_RANKS,
    VOICE_SECONDS_PER_POINT,
    progression_role,
    rank_index_for_count,
)

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.rankings")


async def build_profile_attachment(
    bot: DebateBot, guild_id: int, member: discord.Member
) -> tuple[discord.File | None, discord.Embed | None]:
    """Generate a profile PNG File, or fallback Embed if rendering fails."""
    stats = await bot.db.get_user_stats(guild_id, member.id)
    achievements = await bot.db.get_user_achievements(guild_id, member.id)
    # The score, not the raw message count. The rank role is granted from
    # get_rank_score (messages plus credited voice), so showing the message
    # count here made the card disagree with the role the member actually
    # holds, and made voice time look like it counted for nothing.
    message_count = await bot.db.get_rank_score(
        member.id, seconds_per_point=VOICE_SECONDS_PER_POINT
    )
    saved_roles = await bot.db.get_muted_member_roles(guild_id, member.id)
    assigned_ids = set(saved_roles) if saved_roles is not None else {role.id for role in member.roles}
    rank_index = rank_index_for_count(message_count)
    for index in range(len(PROGRESSION_RANKS)):
        role = progression_role(member.guild, bot.config, index)
        if role is not None and role.id in assigned_ids:
            rank_index = max(rank_index, index)
    rank_name = PROGRESSION_RANKS[rank_index][0]
    rank_floor = PROGRESSION_RANKS[rank_index][1]
    if rank_index + 1 < len(PROGRESSION_RANKS):
        next_rank_name, next_rank_count, _ = PROGRESSION_RANKS[rank_index + 1]
        progress = max(0.0, min(1.0, (message_count - rank_floor) / (next_rank_count - rank_floor)))
    else:
        next_rank_name, next_rank_count, progress = "", None, 1.0
    progress_line = (
        f"**Progress:** `{message_count - rank_floor:,} / {next_rank_count - rank_floor:,}` toward `{next_rank_name}`\n"
        if next_rank_count
        else "**Highest progression rank**\n"
    )
    avatar_bytes = await fetch_avatar_bytes(member.display_avatar.with_size(256).url)
    try:
        png = await render_in_thread(
            render_profile_card_sync,
            username=member.display_name,
            avatar_bytes=avatar_bytes,
            stats=stats,
            achievements=achievements,
            debate_messages=message_count,
            progression_rank=rank_name,
            next_rank_name=next_rank_name,
            next_rank_count=next_rank_count,
            rank_progress=progress,
            font_path=bot.config.font_path,
            bold_path=bot.config.font_bold_path,
        )
        return discord.File(io.BytesIO(png), filename="profile.png"), None
    except Exception as exc:
        log.warning("Profile PNG rendering failed; falling back to embed: %s", exc)
        embed = make_embed(
            title=f"⚖️ {member.display_name} — {rank_name}",
            description=(
                f"**Progression rank:** `{rank_name}`\n"
                f"**Rank points (messages + voice):** `{message_count:,}`\n"
                + progress_line
                + f"**Record:** `{stats['wins']}W - {stats['losses']}L - {stats['draws']}D`\n"
                + f"**Streak:** `{stats.get('current_streak', 0)}` (Best: `{stats.get('best_streak', 0)}`)"
            ),
            color=Colors.PRIMARY,
        )
        return None, embed


class ImageLeaderboardView(discord.ui.View):
    """Paginated & sortable PNG Leaderboard view."""

    PER_PAGE = 10

    def __init__(self, bot: DebateBot, guild: discord.Guild, sort_by: str = "messages") -> None:
        super().__init__(timeout=180)
        self.bot = bot
        self.guild = guild
        self.sort_by = sort_by
        self.page = 0

    async def render_payload(self) -> tuple[discord.File | None, discord.Embed | None]:
        if self.sort_by == "messages":
            rows = await self.bot.db.get_debate_message_leaderboard(limit=100)
        else:
            rows = await self.bot.db.get_leaderboard(self.guild.id, sort_by=self.sort_by, limit=100)
        total_pages = max(1, (len(rows) + self.PER_PAGE - 1) // self.PER_PAGE)
        self.page = max(0, min(self.page, total_pages - 1))
        chunk = rows[self.page * self.PER_PAGE : (self.page + 1) * self.PER_PAGE]
        self.prev_btn.disabled = self.page == 0
        self.next_btn.disabled = self.page >= total_pages - 1

        title_map = {
            "messages": "DEBATE LEADERBOARD — MOST DEBATE MESSAGES",
            "wins": "DEBATE LEADERBOARD — MOST WINS",
            "active": "DEBATE LEADERBOARD — MOST ACTIVE",
        }
        entries: list[dict[str, Any]] = []
        start_rank = self.page * self.PER_PAGE + 1
        for offset, r in enumerate(chunk):
            member = self.guild.get_member(r["user_id"])
            name = member.display_name if member else f"User {r['user_id']}"
            av_url = member.display_avatar.with_size(128).url if member else None
            av_bytes = await fetch_avatar_bytes(av_url)
            stats = await self.bot.db.get_user_stats(self.guild.id, r["user_id"])
            message_count = int(r.get("message_count", 0)) if self.sort_by == "messages" else await self.bot.db.get_debate_message_count(r["user_id"])
            rank_index = rank_index_for_count(message_count)
            if member:
                assigned_ids = {role.id for role in member.roles}
                saved_ids = await self.bot.db.get_muted_member_roles(self.guild.id, member.id)
                if saved_ids is not None:
                    assigned_ids = set(saved_ids)
                for index in range(len(PROGRESSION_RANKS)):
                    rank_role = progression_role(self.guild, self.bot.config, index)
                    if rank_role and rank_role.id in assigned_ids:
                        rank_index = max(rank_index, index)
            entries.append(
                {
                    "rank": start_rank + offset,
                    "name": name,
                    "avatar_bytes": av_bytes,
                    "rank_name": PROGRESSION_RANKS[rank_index][0],
                    "debate_messages": message_count,
                    "wins": stats["wins"],
                    "losses": stats["losses"],
                    "draws": stats["draws"],
                }
            )

        try:
            png = await render_in_thread(
                render_leaderboard_card_sync,
                title=title_map.get(self.sort_by, "DEBATE LEADERBOARD"),
                entries=entries,
                page=self.page,
                total_pages=total_pages,
                font_path=self.bot.config.font_path,
                bold_path=self.bot.config.font_bold_path,
            )
            return discord.File(io.BytesIO(png), filename="leaderboard.png"), None
        except Exception as exc:
            log.warning("Leaderboard PNG rendering failed: %s", exc)
            lines = [
                f"**#{e['rank']}** {e['name']} — **{e['rank_name']}** · `{e['debate_messages']:,}` debate messages (`{e['wins']}W-{e['losses']}L`)"
                for e in entries
            ]
            return None, make_embed(
                title=title_map.get(self.sort_by, "Leaderboard"),
                description="\n".join(lines) if lines else "No recorded matches yet.",
                color=Colors.PRIMARY,
            )

    async def _refresh(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        file, embed = await self.render_payload()
        if file:
            await interaction.edit_original_response(attachments=[file], embed=None, view=self)
        else:
            await interaction.edit_original_response(attachments=[], embed=embed, view=self)

    @discord.ui.button(label="Debate Messages", emoji="🏆", style=discord.ButtonStyle.primary, row=0)
    async def sort_messages(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.sort_by = "messages"
        self.page = 0
        await self._refresh(i)

    @discord.ui.button(label="Most Wins", emoji="🥇", style=discord.ButtonStyle.secondary, row=0)
    async def sort_wins(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.sort_by = "wins"
        self.page = 0
        await self._refresh(i)

    @discord.ui.button(label="Most Active", emoji="🔥", style=discord.ButtonStyle.secondary, row=0)
    async def sort_active(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.sort_by = "active"
        self.page = 0
        await self._refresh(i)

    @discord.ui.button(label="◀ Prev", style=discord.ButtonStyle.secondary, row=1)
    async def prev_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.page = max(0, self.page - 1)
        await self._refresh(i)

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary, row=1)
    async def next_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.page += 1
        await self._refresh(i)


class ProfileCardView(discord.ui.View):
    """Interactive buttons attached to /profile & /rank PNG cards."""

    def __init__(self, bot: DebateBot, guild: discord.Guild, member: discord.Member) -> None:
        super().__init__(timeout=180)
        self.bot = bot
        self.guild = guild
        self.member = member

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def refresh_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer()
        file, embed = await build_profile_attachment(self.bot, self.guild.id, self.member)
        if file:
            await interaction.edit_original_response(attachments=[file], embed=None, view=self)
        else:
            await interaction.edit_original_response(attachments=[], embed=embed, view=self)

    @discord.ui.button(label="Leaderboard", emoji="🏆", style=discord.ButtonStyle.primary)
    async def lb_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.defer(ephemeral=True)
        view = ImageLeaderboardView(self.bot, self.guild)
        file, embed = await view.render_payload()
        if file:
            await interaction.followup.send(file=file, view=view, ephemeral=True)
        else:
            await interaction.followup.send(embed=embed, view=view, ephemeral=True)


class RankingsCog(commands.Cog):
    """PNG-rendered ranking, profile, stats, achievements, and season commands."""

    stats_group = app_commands.Group(name="stats", description="View debater statistics and head-to-head records")
    season_group = app_commands.Group(name="season", description="View debate season information")

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    async def _send_profile(self, interaction: discord.Interaction, member: discord.Member | None) -> None:
        assert interaction.guild is not None
        target = member or interaction.user
        if not isinstance(target, discord.Member):
            await interaction.response.send_message("Member not found.", ephemeral=True)
            return
        await interaction.response.defer()
        file, embed = await build_profile_attachment(self.bot, interaction.guild.id, target)
        view = ProfileCardView(self.bot, interaction.guild, target)
        if file:
            await interaction.followup.send(file=file, view=view)
        else:
            await interaction.followup.send(embed=embed, view=view)

    @app_commands.command(name="profile", description="View a member's PNG debater profile card")
    @app_commands.describe(member="Member to inspect (defaults to you)")
    @app_commands.guild_only()
    async def profile_cmd(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        await self._send_profile(interaction, member)

    @app_commands.command(name="rank", description="View a member's debate-message progression card")
    @app_commands.describe(member="Member to inspect (defaults to you)")
    @app_commands.guild_only()
    async def rank_cmd(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        await self._send_profile(interaction, member)

    @app_commands.command(name="leaderboard", description="View the server's PNG debate leaderboard")
    @app_commands.describe(sort_by="Ranking sort order")
    @app_commands.choices(
        sort_by=[
            app_commands.Choice(name="Most Debate Messages", value="messages"),
            app_commands.Choice(name="Most Wins", value="wins"),
            app_commands.Choice(name="Most Active", value="active"),
        ]
    )
    @app_commands.guild_only()
    async def leaderboard_cmd(
        self,
        interaction: discord.Interaction,
        sort_by: app_commands.Choice[str] | None = None,
    ) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        view = ImageLeaderboardView(
            self.bot, interaction.guild, sort_by=sort_by.value if sort_by else "messages"
        )
        file, embed = await view.render_payload()
        if file:
            await interaction.followup.send(file=file, view=view)
        else:
            await interaction.followup.send(embed=embed, view=view)

    @app_commands.command(name="achievements", description="View unlocked debate achievements as a PNG card")
    @app_commands.describe(member="Member to inspect (defaults to you)")
    @app_commands.guild_only()
    async def achievements_cmd(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        assert interaction.guild is not None
        target = member or interaction.user
        if not isinstance(target, discord.Member):
            return
        await interaction.response.defer()
        achs = await self.bot.db.get_user_achievements(interaction.guild.id, target.id)
        rows = [(f"★ {a['title']}", a["description"]) for a in achs] or [
            ("No achievements unlocked yet", "Join and win debates to earn badges!")
        ]
        try:
            png = await render_in_thread(
                render_simple_summary_card_sync,
                title=f"ACHIEVEMENTS — {target.display_name.upper()}",
                subtitle=f"Total Unlocked: {len(achs)}",
                rows=rows,
                font_path=self.bot.config.font_path,
                bold_path=self.bot.config.font_bold_path,
            )
            await interaction.followup.send(file=discord.File(io.BytesIO(png), filename="achievements.png"))
        except Exception as exc:
            log.warning("Achievements PNG failed: %s", exc)
            await interaction.followup.send(
                embed=make_embed(
                    title=f"★ Achievements — {target.display_name}",
                    description="\n".join(f"**{l}** — {r}" for l, r in rows),
                    color=Colors.PRIMARY,
                )
            )

    @app_commands.command(name="history", description="View a member's debate progression and match history")
    @app_commands.describe(member="Member to inspect (defaults to you)")
    @app_commands.guild_only()
    async def history_cmd(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        await self._send_profile(interaction, member)

    @stats_group.command(name="overview", description="View a member's PNG stats card")
    @app_commands.describe(member="Member to inspect (defaults to you)")
    @app_commands.guild_only()
    async def stats_overview(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        await self._send_profile(interaction, member)

    @stats_group.command(name="head-to-head", description="Compare two debaters in a PNG head-to-head card")
    @app_commands.describe(
        member_a="First debater",
        member_b="Second debater (defaults to you)",
    )
    @app_commands.guild_only()
    async def stats_h2h(
        self,
        interaction: discord.Interaction,
        member_a: discord.Member,
        member_b: discord.Member | None = None,
    ) -> None:
        assert interaction.guild is not None
        other = member_b or interaction.user
        if not isinstance(other, discord.Member):
            return
        await interaction.response.defer()
        h2h = await self.bot.db.get_head_to_head(interaction.guild.id, member_a.id, other.id)
        count_a = await self.bot.db.get_debate_message_count(member_a.id)
        count_b = await self.bot.db.get_debate_message_count(other.id)
        rank_a, progress_a = await self._member_progress(member_a, count_a)
        rank_b, progress_b = await self._member_progress(other, count_b)
        av_a = await fetch_avatar_bytes(member_a.display_avatar.with_size(256).url)
        av_b = await fetch_avatar_bytes(other.display_avatar.with_size(256).url)
        try:
            png = await render_in_thread(
                render_head_to_head_card_sync,
                name_a=member_a.display_name,
                avatar_a=av_a,
                rank_a=rank_a,
                messages_a=count_a,
                progress_a=progress_a,
                name_b=other.display_name,
                avatar_b=av_b,
                rank_b=rank_b,
                messages_b=count_b,
                progress_b=progress_b,
                h2h=h2h,
                font_path=self.bot.config.font_path,
                bold_path=self.bot.config.font_bold_path,
            )
            await interaction.followup.send(file=discord.File(io.BytesIO(png), filename="head_to_head.png"))
        except Exception as exc:
            log.warning("H2H PNG failed: %s", exc)
            await interaction.followup.send(
                embed=make_embed(
                    title=f"⚔️ {member_a.display_name} vs {other.display_name}",
                    description=(
                        f"**{member_a.display_name}:** {rank_a} · `{count_a:,}` debate messages\n"
                        f"**{other.display_name}:** {rank_b} · `{count_b:,}` debate messages\n"
                        f"Wins: `{h2h['a_wins']}` - `{h2h['b_wins']}` (Draws: `{h2h['draws']}`)"
                    ),
                    color=Colors.PRIMARY,
                )
            )

    async def _member_progress(self, member: discord.Member, count: int) -> tuple[str, float]:
        index = rank_index_for_count(count)
        saved = await self.bot.db.get_muted_member_roles(member.guild.id, member.id)
        assigned = set(saved) if saved is not None else {role.id for role in member.roles}
        for rank_index in range(len(PROGRESSION_RANKS)):
            role = progression_role(member.guild, self.bot.config, rank_index)
            if role is not None and role.id in assigned:
                index = max(index, rank_index)
        floor = PROGRESSION_RANKS[index][1]
        if index == len(PROGRESSION_RANKS) - 1:
            return PROGRESSION_RANKS[index][0], 1.0
        ceiling = PROGRESSION_RANKS[index + 1][1]
        progress = max(0.0, min(1.0, (count - floor) / (ceiling - floor)))
        return PROGRESSION_RANKS[index][0], progress

    @season_group.command(name="info", description="View current debate season information as a PNG card")
    @app_commands.guild_only()
    async def season_info(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        season = await self.bot.db.get_or_create_active_season(interaction.guild.id)
        top = await self.bot.db.get_debate_message_leaderboard(limit=3)
        started = datetime.fromtimestamp(season["started_at"], tz=timezone.utc).strftime("%Y-%m-%d")
        rows: list[tuple[str, str]] = [
            ("Season Status", "Active"),
            ("Started (UTC)", started),
        ]
        for idx, r in enumerate(top, start=1):
            m = interaction.guild.get_member(r["user_id"])
            rows.append((f"#{idx} {m.display_name if m else r['user_id']}", f"{r['message_count']:,} debate messages"))
        try:
            png = await render_in_thread(
                render_simple_summary_card_sync,
                title=f"DEBATE {season['name'].upper()}",
                subtitle=f"Server: {interaction.guild.name}",
                rows=rows,
                font_path=self.bot.config.font_path,
                bold_path=self.bot.config.font_bold_path,
            )
            await interaction.followup.send(file=discord.File(io.BytesIO(png), filename="season.png"))
        except Exception as exc:
            log.warning("Season PNG failed: %s", exc)
            await interaction.followup.send(
                embed=make_embed(
                    title=f"🏆 {season['name']}",
                    description="\n".join(f"**{l}:** {r}" for l, r in rows),
                    color=Colors.PRIMARY,
                )
            )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(RankingsCog(bot))
