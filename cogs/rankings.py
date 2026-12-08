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
    get_rank_tier,
    render_head_to_head_card_sync,
    render_in_thread,
    render_leaderboard_card_sync,
    render_profile_card_sync,
    render_simple_summary_card_sync,
)

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.rankings")


async def build_profile_attachment(
    bot: DebateBot, guild_id: int, member: discord.Member
) -> tuple[discord.File | None, discord.Embed | None]:
    """Generate a profile PNG File, or fallback Embed if rendering fails."""
    stats = await bot.db.get_user_stats(guild_id, member.id)
    history = await bot.db.get_rating_history(guild_id, member.id, limit=20)
    achievements = await bot.db.get_user_achievements(guild_id, member.id)
    avatar_bytes = await fetch_avatar_bytes(member.display_avatar.with_size(256).url)
    try:
        png = await render_in_thread(
            render_profile_card_sync,
            username=member.display_name,
            avatar_bytes=avatar_bytes,
            stats=stats,
            rating_history=history,
            achievements=achievements,
            font_path=bot.config.font_path,
            bold_path=bot.config.font_bold_path,
        )
        return discord.File(io.BytesIO(png), filename="profile.png"), None
    except Exception as exc:
        log.warning("Profile PNG rendering failed; falling back to embed: %s", exc)
        tier, _, _ = get_rank_tier(stats["elo"])
        embed = make_embed(
            title=f"⚖️ {member.display_name} — {tier}",
            description=(
                f"**ELO:** `{stats['elo']}`\n"
                f"**Record:** `{stats['wins']}W - {stats['losses']}L - {stats['draws']}D`\n"
                f"**Streak:** `{stats.get('current_streak', 0)}` (Best: `{stats.get('best_streak', 0)}`)"
            ),
            color=Colors.PRIMARY,
        )
        return None, embed


class ImageLeaderboardView(discord.ui.View):
    """Paginated & sortable PNG Leaderboard view."""

    PER_PAGE = 10

    def __init__(self, bot: DebateBot, guild: discord.Guild, sort_by: str = "elo") -> None:
        super().__init__(timeout=180)
        self.bot = bot
        self.guild = guild
        self.sort_by = sort_by
        self.page = 0

    async def render_payload(self) -> tuple[discord.File | None, discord.Embed | None]:
        rows = await self.bot.db.get_leaderboard(self.guild.id, sort_by=self.sort_by, limit=100)
        total_pages = max(1, (len(rows) + self.PER_PAGE - 1) // self.PER_PAGE)
        self.page = max(0, min(self.page, total_pages - 1))
        chunk = rows[self.page * self.PER_PAGE : (self.page + 1) * self.PER_PAGE]
        self.prev_btn.disabled = self.page == 0
        self.next_btn.disabled = self.page >= total_pages - 1

        title_map = {
            "elo": "DEBATE LEADERBOARD — TOP ELO",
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
            entries.append(
                {
                    "rank": start_rank + offset,
                    "name": name,
                    "avatar_bytes": av_bytes,
                    "elo": r["elo"],
                    "wins": r["wins"],
                    "losses": r["losses"],
                    "draws": r["draws"],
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
                f"**#{e['rank']}** {e['name']} — `{e['elo']} ELO` (`{e['wins']}W-{e['losses']}L`)"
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

    @discord.ui.button(label="Top ELO", emoji="🏆", style=discord.ButtonStyle.primary, row=0)
    async def sort_elo(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.sort_by = "elo"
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

    @app_commands.command(name="rank", description="View a member's PNG rank and ELO progress card")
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
            app_commands.Choice(name="Top ELO", value="elo"),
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
            self.bot, interaction.guild, sort_by=sort_by.value if sort_by else "elo"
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

    @app_commands.command(name="history", description="View a member's recent rating history card")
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
        sa = await self.bot.db.get_user_stats(interaction.guild.id, member_a.id)
        sb = await self.bot.db.get_user_stats(interaction.guild.id, other.id)
        h2h = await self.bot.db.get_head_to_head(interaction.guild.id, member_a.id, other.id)
        av_a = await fetch_avatar_bytes(member_a.display_avatar.with_size(256).url)
        av_b = await fetch_avatar_bytes(other.display_avatar.with_size(256).url)
        try:
            png = await render_in_thread(
                render_head_to_head_card_sync,
                name_a=member_a.display_name,
                avatar_a=av_a,
                elo_a=sa["elo"],
                name_b=other.display_name,
                avatar_b=av_b,
                elo_b=sb["elo"],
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
                    description=f"Wins: `{h2h['a_wins']}` - `{h2h['b_wins']}` (Draws: `{h2h['draws']}`)",
                    color=Colors.PRIMARY,
                )
            )

    @season_group.command(name="info", description="View current debate season information as a PNG card")
    @app_commands.guild_only()
    async def season_info(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        await interaction.response.defer()
        season = await self.bot.db.get_or_create_active_season(interaction.guild.id)
        top = await self.bot.db.get_leaderboard(interaction.guild.id, sort_by="elo", limit=3)
        started = datetime.fromtimestamp(season["started_at"], tz=timezone.utc).strftime("%Y-%m-%d")
        rows: list[tuple[str, str]] = [
            ("Season Status", "Active"),
            ("Started (UTC)", started),
        ]
        for idx, r in enumerate(top, start=1):
            m = interaction.guild.get_member(r["user_id"])
            rows.append((f"#{idx} {m.display_name if m else r['user_id']}", f"{r['elo']} ELO ({r['wins']}W-{r['losses']}L)"))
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
