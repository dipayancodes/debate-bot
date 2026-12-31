"""Debate Arena cog: persistent timers, judging, tournaments, AI tools, practice, engagement, archives & settings."""

from __future__ import annotations

import io
import logging
import random
import re
import time
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils import cards
from utils.cards.tournament import STANDINGS_SHOWN
from utils.embeds import Colors, discord_ts, make_embed
from utils.resolvers import resolve_channel, resolve_role
from utils.search_and_ai import DEBATE_FORMATS, run_ai_debate_tool

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.arena")

FALLACIES: tuple[tuple[str, str, str], ...] = (
    ("Strawman", "Misrepresenting an opponent's argument to make it easier to attack.", "Claiming a carbon tax proposal means banning all cars."),
    ("Ad Hominem", "Attacking the speaker's character instead of their argument.", "Ignoring climate data because of the speaker's age."),
    ("False Dilemma", "Presenting two options as the only possibilities when others exist.", "Either we eliminate all regulations or the economy collapses."),
    ("Slippery Slope", "Claiming one small step will inevitably cause an extreme chain reaction without proof.", "Allowing remote work will destroy all human society."),
    ("Appeal to Authority", "Using an authority figure's opinion as proof without supporting evidence.", "It must be true because a celebrity economist tweeted it."),
)

GLOSSARY: dict[str, str] = {
    "motion": "The formal debate proposition (usually 'This house believes that...').",
    "burden of proof": "The obligation on a speaker to provide sufficient evidence for their claim.",
    "poi": "Point of Information — a brief interjection offered during an opponent's speech.",
    "steelman": "Constructing the strongest, most charitable version of an opponent's argument before refuting it.",
    "clash": "The core points of disagreement where two sides directly address each other's arguments.",
    "status quo": "The existing state of affairs prior to any proposed policy change.",
}

TRIVIA_QUESTIONS: tuple[tuple[str, str], ...] = (
    ("In Oxford-style debates, how is the winner usually determined?", "By the largest percentage swing in audience votes from before to after the debate."),
    ("What does 'POI' stand for in Parliamentary debate?", "Point of Information."),
    ("Which fallacy attacks the person rather than their claim?", "Ad Hominem."),
    ("In Lincoln-Douglas debate, what is the primary focus?", "Competing ethical values and philosophical principles."),
)


def _has_judge_role(member: discord.Member, bot: DebateBot) -> bool:
    if member.guild_permissions.administrator or member.guild_permissions.manage_guild:
        return True
    cfg = bot.config
    judge_roles = [
        resolve_role(member.guild, cfg.head_judge_role_id, "Head Judge"),
        resolve_role(member.guild, cfg.chief_adjudicator_role_id, "Chief Adjudicator"),
        resolve_role(member.guild, cfg.judge_role_id, "Judge"),
    ]
    j_ids = {r.id for r in judge_roles if r is not None}
    return any(r.id in j_ids for r in member.roles)


def _has_tournament_role(member: discord.Member, bot: DebateBot) -> bool:
    if member.guild_permissions.administrator or member.guild_permissions.manage_guild:
        return True
    td = resolve_role(member.guild, bot.config.tournament_director_role_id, "Tournament Director")
    return td is not None and any(r.id == td.id for r in member.roles)


class TimerControlButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"timer:(?P<action>pause|next|poi|stop):(?P<channel_id>\d+)",
):
    """Persistent speech timer controls."""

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
                label=label, emoji=emoji, style=style, custom_id=f"timer:{action}:{channel_id}"
            )
        )
        self.action = action
        self.channel_id = channel_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ) -> TimerControlButton:
        return cls(
            action=match.group("action"),
            channel_id=int(match.group("channel_id")),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: DebateBot = interaction.client  # type: ignore[assignment]
        timer = await bot.db.get_timer_by_channel(self.channel_id)
        if not timer:
            await interaction.response.send_message("No active timer in this channel.", ephemeral=True)
            return

        if self.action == "poi":
            await interaction.response.send_message(
                f"✋ **Point of Information (POI)** requested by {interaction.user.mention}!"
            )
            return

        if self.action == "stop":
            await bot.db.delete_timer(timer["id"])
            await interaction.response.edit_message(
                embed=make_embed(title="⏹️ Timer Stopped", description=f"Stopped by {interaction.user.mention}.", color=Colors.NEUTRAL),
                view=None,
            )
            return

        if self.action == "pause":
            paused = not bool(timer["paused"])
            rem = (
                max(0, int(timer["ends_at"] - time.time()))
                if (not timer["paused"] and timer["ends_at"])
                else timer["seconds_left"]
            )
            updated = await bot.db.create_or_update_timer(
                guild_id=timer["guild_id"],
                channel_id=timer["channel_id"],
                message_id=timer["message_id"],
                format_name=timer["format_name"],
                phase_name=timer["phase_name"],
                seconds_left=rem,
                paused=paused,
                side=timer["side"],
            )
            await interaction.response.edit_message(
                embed=build_timer_embed(updated), view=build_timer_view(self.channel_id)
            )
            return

        if self.action == "next":
            phases = DEBATE_FORMATS.get(timer["format_name"], DEBATE_FORMATS["Oxford"])["phases"]
            idx = next((i for i, (p, _) in enumerate(phases) if p == timer["phase_name"]), 0)
            nxt_name, nxt_secs = phases[(idx + 1) % len(phases)]
            updated = await bot.db.create_or_update_timer(
                guild_id=timer["guild_id"],
                channel_id=timer["channel_id"],
                message_id=timer["message_id"],
                format_name=timer["format_name"],
                phase_name=nxt_name,
                seconds_left=nxt_secs,
                paused=False,
                side=timer["side"],
            )
            await interaction.response.edit_message(
                embed=build_timer_embed(updated), view=build_timer_view(self.channel_id)
            )


def build_timer_embed(timer: dict[str, Any]) -> discord.Embed:
    status = "⏸️ Paused" if timer["paused"] else f"⏱️ Ends {discord_ts(timer['ends_at'], 'R')}"
    return make_embed(
        title=f"⏱️ {timer['format_name']} Timer — {timer['phase_name']}",
        description=(
            f"**Side:** `{timer['side']}`\n"
            f"**Remaining:** `{timer['seconds_left']}s`\n"
            f"**Status:** {status}"
        ),
        color=Colors.WARNING if timer["paused"] else Colors.PRIMARY,
        footer="Warnings trigger automatically at 30s and 10s.",
    )


def build_timer_view(channel_id: int) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(TimerControlButton("pause", channel_id, label="Pause/Resume", emoji="⏯️", style=discord.ButtonStyle.primary))
    view.add_item(TimerControlButton("next", channel_id, label="Next Phase", emoji="⏭️", style=discord.ButtonStyle.secondary))
    view.add_item(TimerControlButton("poi", channel_id, label="POI", emoji="✋", style=discord.ButtonStyle.secondary))
    view.add_item(TimerControlButton("stop", channel_id, label="Stop", emoji="⏹️", style=discord.ButtonStyle.danger))
    return view


class ChangeMyMindButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"cmm:credit:(?P<author_id>\d+):(?P<count>\d+)",
):
    """Persistent 'Mind Changed' button crediting a persuader."""

    def __init__(self, author_id: int, count: int = 0) -> None:
        super().__init__(
            discord.ui.Button(
                label=f"Mind Changed ({count})",
                emoji="🧠",
                style=discord.ButtonStyle.success,
                custom_id=f"cmm:credit:{author_id}:{count}",
            )
        )
        self.author_id = author_id
        self.count = count

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ) -> ChangeMyMindButton:
        return cls(author_id=int(match.group("author_id")), count=int(match.group("count")))

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        bot: DebateBot = interaction.client  # type: ignore[assignment]
        if interaction.user.id != self.author_id:
            await bot.db.award_achievement(
                interaction.guild.id,
                interaction.user.id,
                "mind_changer",
                "Mind Changer",
                "Persuaded someone in Change My Mind.",
            )
        view = discord.ui.View(timeout=None)
        view.add_item(ChangeMyMindButton(self.author_id, self.count + 1))
        await interaction.response.edit_message(view=view)


class HotTakeView(discord.ui.View):
    """Interactive Agree / Disagree / Depends buttons for /hottake."""

    def __init__(self, bot: DebateBot, statement: str) -> None:
        super().__init__(timeout=300)
        self.bot = bot
        self.statement = statement
        self.votes: dict[int, str] = {}

    def _build_embed(self) -> discord.Embed:
        a = sum(1 for v in self.votes.values() if v == "agree")
        d = sum(1 for v in self.votes.values() if v == "disagree")
        dep = sum(1 for v in self.votes.values() if v == "depends")
        return make_embed(
            title=f"🔥 Hot Take: {self.statement[:180]}",
            description=f"👍 **Agree:** `{a}`  •  👎 **Disagree:** `{d}`  •  🤔 **Depends:** `{dep}`",
            color=Colors.WARNING,
        )

    async def _vote(self, interaction: discord.Interaction, choice: str) -> None:
        self.votes[interaction.user.id] = choice
        await interaction.response.edit_message(embed=self._build_embed(), view=self)

    @discord.ui.button(label="Agree", emoji="👍", style=discord.ButtonStyle.success)
    async def agree_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._vote(i, "agree")

    @discord.ui.button(label="Disagree", emoji="👎", style=discord.ButtonStyle.danger)
    async def disagree_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._vote(i, "disagree")

    @discord.ui.button(label="Depends", emoji="🤔", style=discord.ButtonStyle.secondary)
    async def depends_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._vote(i, "depends")

    @discord.ui.button(label="Summary", emoji="📝", style=discord.ButtonStyle.primary)
    async def ai_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await i.response.defer(ephemeral=True)
        res = await run_ai_debate_tool(
            self.bot.db, self.bot.config, tool_kind="summary", user_input=self.statement, user_id=i.user.id
        )
        await i.followup.send(res["text"], ephemeral=True)


class JudgeBallotModal(discord.ui.Modal, title="Submit Judge Ballot"):
    for_score = discord.ui.TextInput(label="FOR Score (0-100)", default="80", max_length=3)
    against_score = discord.ui.TextInput(label="AGAINST Score (0-100)", default="75", max_length=3)
    winner = discord.ui.TextInput(label="Winner (for, against, or draw)", default="for", max_length=10)
    feedback = discord.ui.TextInput(label="Adjudication Feedback", style=discord.TextStyle.paragraph, max_length=500)

    def __init__(self, bot: DebateBot, debate_id: int) -> None:
        super().__init__()
        self.bot = bot
        self.debate_id = debate_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        w = self.winner.value.strip().lower()
        if w not in ("for", "against", "draw"):
            await interaction.response.send_message("Winner must be `for`, `against`, or `draw`.", ephemeral=True)
            return
        try:
            fs = max(0, min(100, int(self.for_score.value.strip())))
            ags = max(0, min(100, int(self.against_score.value.strip())))
        except ValueError:
            await interaction.response.send_message("Scores must be integers 0–100.", ephemeral=True)
            return
        bid = await self.bot.db.save_judge_ballot(
            self.debate_id, interaction.user.id, fs, ags, w, self.feedback.value.strip()
        )
        await interaction.response.send_message(
            f"✅ Ballot `#{bid}` recorded for Debate #{self.debate_id} (**Winner:** `{w.upper()}`, `{fs}-{ags}`).",
            ephemeral=True,
        )


class ArenaCog(commands.Cog):
    """Timers, Judging, Tournaments, AI Tools, Practice, Engagement, Archives & Settings."""

    timer_group = app_commands.Group(name="timer", description="Manage live debate speech timers")
    judge_group = app_commands.Group(name="judge", description="Adjudication ballots, panels, and results")
    audience_group = app_commands.Group(name="audience", description="Audience voting commands")
    ai_group = app_commands.Group(name="debate-tools", description="Debate practice, coaching, and research tools")
    tournament_group = app_commands.Group(name="tournament", description="Manage debate tournaments")
    matchmaking_group = app_commands.Group(name="matchmaking", description="Find a debate opponent")
    practice_group = app_commands.Group(name="practice", description="Solo and partner debate practice")
    fallacy_group = app_commands.Group(name="fallacy", description="Logical fallacy learning tools")
    archive_group = app_commands.Group(name="archive", description="Save, search, and export debate archives")

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.timer_tick_task.start()

    async def cog_unload(self) -> None:
        self.timer_tick_task.cancel()

    @tasks.loop(seconds=5)
    async def timer_tick_task(self) -> None:
        now = time.time()
        for t in await self.bot.db.list_active_timers():
            if not t.get("ends_at"):
                continue
            rem = int(t["ends_at"] - now)
            ch = self.bot.get_channel(t["channel_id"])
            if ch is None:
                continue
            if 0 < rem <= 30 and not t["warned_30"]:
                await self.bot.db.mark_timer_warned(t["id"], 30)
                if isinstance(ch, (discord.TextChannel, discord.Thread)):
                    await ch.send("⏳ **30 seconds remaining!**")
            elif 0 < rem <= 10 and not t["warned_10"]:
                await self.bot.db.mark_timer_warned(t["id"], 10)
                if isinstance(ch, (discord.TextChannel, discord.Thread)):
                    await ch.send("🔔 **10 seconds remaining!**")
            elif rem <= 0:
                await self.bot.db.delete_timer(t["id"])
                if isinstance(ch, (discord.TextChannel, discord.Thread)):
                    await ch.send(f"⏰ **Time's up** for **{t['phase_name']}** ({t['side']})!")

    @timer_tick_task.before_loop
    async def before_timer_tick(self) -> None:
        await self.bot.wait_until_ready()

    # ---- /timer & /poi ----

    @timer_group.command(name="start", description="Start a live-updating debate timer")
    @app_commands.describe(format_name="Debate format", seconds="Custom duration in seconds (optional)")
    @app_commands.choices(format_name=[app_commands.Choice(name=k, value=k) for k in DEBATE_FORMATS])
    @app_commands.guild_only()
    async def timer_start(
        self,
        interaction: discord.Interaction,
        format_name: app_commands.Choice[str] | None = None,
        seconds: app_commands.Range[int, 10, 3600] | None = None,
    ) -> None:
        assert interaction.guild_id is not None and interaction.channel_id is not None
        fmt = format_name.value if format_name else "Oxford"
        phase_name, default_secs = DEBATE_FORMATS[fmt]["phases"][0]
        dur = seconds or default_secs
        timer = await self.bot.db.create_or_update_timer(
            guild_id=interaction.guild_id,
            channel_id=interaction.channel_id,
            message_id=None,
            format_name=fmt,
            phase_name=phase_name,
            seconds_left=dur,
        )
        await interaction.response.send_message(
            embed=build_timer_embed(timer), view=build_timer_view(interaction.channel_id)
        )

    @timer_group.command(name="next", description="Advance to the next speech phase")
    @app_commands.guild_only()
    async def timer_next(self, interaction: discord.Interaction) -> None:
        assert interaction.channel_id is not None
        timer = await self.bot.db.get_timer_by_channel(interaction.channel_id)
        if not timer:
            await interaction.response.send_message("No active timer in this channel.", ephemeral=True)
            return
        phases = DEBATE_FORMATS.get(timer["format_name"], DEBATE_FORMATS["Oxford"])["phases"]
        idx = next((i for i, (p, _) in enumerate(phases) if p == timer["phase_name"]), 0)
        nxt_name, nxt_secs = phases[(idx + 1) % len(phases)]
        updated = await self.bot.db.create_or_update_timer(
            guild_id=timer["guild_id"],
            channel_id=timer["channel_id"],
            message_id=timer["message_id"],
            format_name=timer["format_name"],
            phase_name=nxt_name,
            seconds_left=nxt_secs,
        )
        await interaction.response.send_message(embed=build_timer_embed(updated), view=build_timer_view(interaction.channel_id))

    @timer_group.command(name="skip", description="Skip the current timer phase")
    @app_commands.guild_only()
    async def timer_skip(self, interaction: discord.Interaction) -> None:
        await self.timer_next.callback(self, interaction)

    @timer_group.command(name="pause", description="Pause or resume the current timer")
    @app_commands.guild_only()
    async def timer_pause(self, interaction: discord.Interaction) -> None:
        assert interaction.channel_id is not None
        timer = await self.bot.db.get_timer_by_channel(interaction.channel_id)
        if not timer:
            await interaction.response.send_message("No timer in this channel.", ephemeral=True)
            return
        paused = not bool(timer["paused"])
        rem = max(0, int(timer["ends_at"] - time.time())) if (not timer["paused"] and timer["ends_at"]) else timer["seconds_left"]
        updated = await self.bot.db.create_or_update_timer(
            guild_id=timer["guild_id"],
            channel_id=timer["channel_id"],
            message_id=timer["message_id"],
            format_name=timer["format_name"],
            phase_name=timer["phase_name"],
            seconds_left=rem,
            paused=paused,
            side=timer["side"],
        )
        await interaction.response.send_message(embed=build_timer_embed(updated), view=build_timer_view(interaction.channel_id))

    @timer_group.command(name="prep", description="Start preparation time for a side")
    @app_commands.describe(side="For or Against", seconds="Prep seconds (default 120)")
    @app_commands.guild_only()
    async def timer_prep(
        self, interaction: discord.Interaction, side: str = "For", seconds: app_commands.Range[int, 15, 600] = 120
    ) -> None:
        assert interaction.guild_id is not None and interaction.channel_id is not None
        timer = await self.bot.db.create_or_update_timer(
            guild_id=interaction.guild_id,
            channel_id=interaction.channel_id,
            message_id=None,
            format_name="Prep Time",
            phase_name="Preparation",
            seconds_left=seconds,
            side=side,
        )
        await interaction.response.send_message(embed=build_timer_embed(timer), view=build_timer_view(interaction.channel_id))

    @app_commands.command(name="poi", description="Offer a Point of Information during a debate speech")
    @app_commands.guild_only()
    async def poi_cmd(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            f"✋ **Point of Information** requested by {interaction.user.mention}!"
        )

    # ---- /judge & /audience ----

    @judge_group.command(name="ballot", description="Submit a rubric ballot for a debate (Judges only)")
    @app_commands.describe(debate_id="Debate ID")
    @app_commands.guild_only()
    async def judge_ballot(self, interaction: discord.Interaction, debate_id: int) -> None:
        if not isinstance(interaction.user, discord.Member) or not _has_judge_role(interaction.user, self.bot):
            await interaction.response.send_message("Only Judges/Adjudicators can submit ballots.", ephemeral=True)
            return
        await interaction.response.send_modal(JudgeBallotModal(self.bot, debate_id))

    @judge_group.command(name="panel", description="View active/voting debates awaiting adjudication")
    @app_commands.guild_only()
    async def judge_panel(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        debates = await self.bot.db.list_debates(interaction.guild_id, limit=10)
        lines = [f"**#{d['id']}** [{d['status'].upper()}] — {d['topic']}" for d in debates]
        await interaction.response.send_message(
            embed=make_embed(
                title="⚖️ Judges Panel",
                description="\n".join(lines) if lines else "No active debates right now.",
                color=Colors.INFO,
            ),
            ephemeral=True,
        )

    @judge_group.command(name="result", description="Finalize a debate result and post to #results-and-scores")
    @app_commands.describe(debate_id="Debate ID", winner="Winning side (for, against, draw)")
    @app_commands.choices(
        winner=[
            app_commands.Choice(name="For", value="for"),
            app_commands.Choice(name="Against", value="against"),
            app_commands.Choice(name="Draw", value="draw"),
        ]
    )
    @app_commands.guild_only()
    async def judge_result(
        self, interaction: discord.Interaction, debate_id: int, winner: app_commands.Choice[str]
    ) -> None:
        if not isinstance(interaction.user, discord.Member) or not _has_judge_role(interaction.user, self.bot):
            await interaction.response.send_message("Only Judges/Adjudicators can finalize results.", ephemeral=True)
            return
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        finished, counts, deltas = await self.bot.db.finish_debate(debate_id, forced_winner=winner.value)
        if not finished:
            await interaction.followup.send("Debate not found or already finished.", ephemeral=True)
            return
        res_ch = resolve_channel(interaction.guild, "results-and-scores", self.bot.config)
        embed = make_embed(
            title=f"🏆 Official Adjudication — Debate #{debate_id}",
            description=(
                f"**Motion:** {finished['topic']}\n"
                f"**Official Decision:** `{winner.value.upper()}` (Adjudicator: {interaction.user.mention})\n"
                f"**Audience Vote:** 🟢 `{counts['for']}` vs 🔴 `{counts['against']}`"
            ),
            color=Colors.SUCCESS,
        )
        if isinstance(res_ch, discord.TextChannel):
            await res_ch.send(embed=embed)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @judge_group.command(name="feedback", description="Send structured feedback for a debater")
    @app_commands.guild_only()
    async def judge_feedback(
        self, interaction: discord.Interaction, debate_id: int, member: discord.Member, notes: str
    ) -> None:
        if not isinstance(interaction.user, discord.Member) or not _has_judge_role(interaction.user, self.bot):
            await interaction.response.send_message("Judges only.", ephemeral=True)
            return
        await interaction.response.send_message(
            embed=make_embed(
                title=f"📝 Judge Feedback — Debate #{debate_id}",
                description=f"**Debater:** {member.mention}\n**Judge:** {interaction.user.mention}\n**Notes:** {notes}",
                color=Colors.INFO,
            )
        )

    @audience_group.command(name="vote", description="Cast an audience vote on a debate in voting phase")
    @app_commands.choices(
        side=[app_commands.Choice(name="For", value="for"), app_commands.Choice(name="Against", value="against")]
    )
    @app_commands.guild_only()
    async def audience_vote(
        self, interaction: discord.Interaction, debate_id: int, side: app_commands.Choice[str]
    ) -> None:
        ok, msg = await self.bot.db.cast_debate_vote(debate_id, interaction.user.id, side.value)
        await interaction.response.send_message(msg, ephemeral=True)

    # ---- /ai tools ----

    async def _run_ai_cmd(self, interaction: discord.Interaction, tool_kind: str, title: str, text: str) -> None:
        await interaction.response.defer()
        res = await run_ai_debate_tool(
            self.bot.db, self.bot.config, tool_kind=tool_kind, user_input=text, user_id=interaction.user.id
        )
        embed = make_embed(
            title=title,
            description=res["text"],
            color=Colors.PRIMARY,
            footer="Live web sources" if res["is_live"] else "Background reference (not live)",
        )
        if res["sources"]:
            embed.add_field(name="Sources", value="\n".join(res["sources"][:4]), inline=False)
        await interaction.followup.send(embed=embed)

    @ai_group.command(name="practice", description="Practice a debate against a responsive opponent")
    async def ai_practice(self, interaction: discord.Interaction, argument: str) -> None:
        await self._run_ai_cmd(interaction, "practice", "Debate Sparring Partner", argument)

    @ai_group.command(name="coach", description="Get neutral debate coaching on your speech")
    async def ai_coach(self, interaction: discord.Interaction, speech: str) -> None:
        await self._run_ai_cmd(interaction, "coach", "🎓 Debate Coach", speech)

    @ai_group.command(name="fallacy-check", description="Check an argument for logical fallacies")
    async def ai_fallacy_check(self, interaction: discord.Interaction, argument: str) -> None:
        await self._run_ai_cmd(interaction, "fallacy-check", "🧠 Fallacy Analysis", argument)

    @ai_group.command(name="factcheck", description="Check a claim against current web sources")
    async def ai_factcheck(self, interaction: discord.Interaction, claim: str) -> None:
        await self._run_ai_cmd(interaction, "factcheck", "🔎 Claim Check", claim)

    @ai_group.command(name="build", description="Build a balanced debate case outline")
    async def ai_build(self, interaction: discord.Interaction, motion: str) -> None:
        await self._run_ai_cmd(interaction, "build", "🏗️ Case Outline", motion)

    @ai_group.command(name="rebuttal", description="Generate structured counter-rebuttal ideas")
    async def ai_rebuttal(self, interaction: discord.Interaction, opponent_point: str) -> None:
        await self._run_ai_cmd(interaction, "rebuttal", "⚔️ Rebuttal Builder", opponent_point)

    @ai_group.command(name="steelman", description="Steelman an opposing viewpoint charitably")
    async def ai_steelman(self, interaction: discord.Interaction, position: str) -> None:
        await self._run_ai_cmd(interaction, "steelman", "🛡️ Steelman Analysis", position)

    @ai_group.command(name="summary", description="Summarize a debate exchange neutrally")
    async def ai_summary(self, interaction: discord.Interaction, text: str) -> None:
        await self._run_ai_cmd(interaction, "summary", "📝 Neutral Debate Summary", text)

    @ai_group.command(name="evidence", description="Gather empirical evidence and sources for a claim")
    async def ai_evidence(self, interaction: discord.Interaction, claim: str) -> None:
        await self._run_ai_cmd(interaction, "evidence", "📚 Evidence Finder", claim)

    @ai_group.command(name="explain-format", description="Explain a debate format's rules and strategy")
    async def ai_explain_format(self, interaction: discord.Interaction, format_name: str) -> None:
        await self._run_ai_cmd(interaction, "explain-format", f"📖 Format Guide: {format_name}", format_name)

    # ---- /tournament ----

    @tournament_group.command(name="create", description="Create a new server tournament")
    @app_commands.choices(
        format_type=[
            app_commands.Choice(name="Single Elimination", value="single_elim"),
            app_commands.Choice(name="Double Elimination", value="double_elim"),
            app_commands.Choice(name="Round Robin", value="round_robin"),
            app_commands.Choice(name="Swiss", value="swiss"),
        ]
    )
    @app_commands.guild_only()
    async def tourney_create(
        self,
        interaction: discord.Interaction,
        name: str,
        format_type: app_commands.Choice[str],
        debate_format: str = "Oxford",
    ) -> None:
        if not isinstance(interaction.user, discord.Member) or not _has_tournament_role(interaction.user, self.bot):
            await interaction.response.send_message("Tournament Directors / Admins only.", ephemeral=True)
            return
        assert interaction.guild_id is not None
        t = await self.bot.db.create_tournament(interaction.guild_id, name, format_type.value, debate_format)
        await interaction.response.send_message(
            embed=make_embed(
                title=f"🏆 Tournament Created: {t['name']} (#{t['id']})",
                description=f"**Bracket:** `{t['format_type']}` • **Format:** `{t['debate_format']}`\nUse `/tournament signup` to enter!",
                color=Colors.SUCCESS,
            )
        )

    @tournament_group.command(name="signup", description="Sign up for the active tournament")
    @app_commands.guild_only()
    async def tourney_signup(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        t = await self.bot.db.get_active_tournament(interaction.guild_id)
        if not t or t["status"] != "open":
            await interaction.response.send_message("No tournament is open for signups.", ephemeral=True)
            return
        created = await self.bot.db.tournament_signup(t["id"], interaction.user.id)
        await interaction.response.send_message(
            f"✅ Signed up for **{t['name']}**!" if created
            else f"You are already signed up for **{t['name']}**.",
            ephemeral=True,
        )

    @tournament_group.command(name="withdraw", description="Withdraw from the active tournament")
    @app_commands.guild_only()
    async def tourney_withdraw(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        t = await self.bot.db.get_active_tournament(interaction.guild_id)
        if not t:
            await interaction.response.send_message("No active tournament.", ephemeral=True)
            return
        removed = await self.bot.db.tournament_withdraw(t["id"], interaction.user.id)
        await interaction.response.send_message(
            f"Withdrew from **{t['name']}**." if removed
            else f"You were not signed up for **{t['name']}**.",
            ephemeral=True,
        )

    @tournament_group.command(name="seed", description="Seed tournament participants by ELO")
    @app_commands.guild_only()
    async def tourney_seed(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member) or not _has_tournament_role(interaction.user, self.bot):
            await interaction.response.send_message("Tournament Directors / Admins only.", ephemeral=True)
            return
        assert interaction.guild_id is not None
        t = await self.bot.db.get_active_tournament(interaction.guild_id)
        if not t:
            await interaction.response.send_message("No active tournament.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        participants = await self.bot.db.list_tournament_participants(t["id"])
        scored: list[tuple[int, int, int, int]] = []
        for row in participants:
            uid = int(row["user_id"])
            st = await self.bot.db.get_user_stats(interaction.guild_id, uid)
            messages = await self.bot.db.get_debate_message_count(uid)
            # Seed on real debate record, not the retired ELO column.
            scored.append((st["wins"], messages, st["debates_joined"], uid))
        scored.sort(reverse=True)
        count = await self.bot.db.set_tournament_seeds(t["id"], [uid for *_, uid in scored])
        await interaction.followup.send(
            f"Seeded **{count}** participant(s) by debate record "
            "(wins, then counted debate messages, then debates joined).",
            ephemeral=True,
        )

    @tournament_group.command(name="advance", description="Pair next round matches and create match threads")
    @app_commands.guild_only()
    async def tourney_advance(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member) or not _has_tournament_role(interaction.user, self.bot):
            await interaction.response.send_message("Tournament Directors / Admins only.", ephemeral=True)
            return
        assert interaction.guild is not None
        await interaction.response.defer(ephemeral=True)
        t = await self.bot.db.get_active_tournament(interaction.guild.id)
        if not t:
            await interaction.followup.send("No active tournament.", ephemeral=True)
            return
        rows = await self.bot.db.list_tournament_participants(t["id"], active_only=True)
        active = [int(r["user_id"]) for r in sorted(rows, key=lambda r: (r["seed"] or 9999, -r["points"]))]
        if len(active) < 2:
            await interaction.followup.send("Need at least 2 active participants.", ephemeral=True)
            return
        nxt_round = t["current_round"] + 1
        await self.bot.db.set_tournament_round(t["id"], nxt_round, status="active")
        t_chat = resolve_channel(interaction.guild, "tournament-chat", self.bot.config)
        created_matches = 0
        for idx in range(0, len(active) - 1, 2):
            p1, p2 = active[idx], active[idx + 1]
            tid: int | None = None
            if isinstance(t_chat, discord.TextChannel):
                try:
                    th = await t_chat.create_thread(
                        name=f"{t['name']} R{nxt_round} Match {created_matches + 1}",
                        type=discord.ChannelType.public_thread,
                    )
                    tid = th.id
                    await th.send(f"⚔️ **Round {nxt_round}:** <@{p1}> vs <@{p2}>! Format: `{t['debate_format']}`")
                except discord.HTTPException:
                    pass
            await self.bot.db.create_tournament_match(
                tournament_id=t["id"],
                round_number=nxt_round,
                match_index=created_matches + 1,
                player1_id=p1,
                player2_id=p2,
                thread_id=tid,
            )
            created_matches += 1
        await interaction.followup.send(f"Paired **{created_matches}** match(es) for Round {nxt_round}.", ephemeral=True)

    @tournament_group.command(name="report", description="Report a tournament match winner")
    @app_commands.guild_only()
    async def tourney_report(
        self, interaction: discord.Interaction, match_id: int, winner: discord.Member
    ) -> None:
        if not isinstance(interaction.user, discord.Member) or not _has_tournament_role(interaction.user, self.bot):
            await interaction.response.send_message("Tournament Directors / Admins only.", ephemeral=True)
            return
        m = await self.bot.db.get_tournament_match(match_id)
        if not m:
            await interaction.response.send_message("Match not found.", ephemeral=True)
            return
        if winner.id not in (m["player1_id"], m["player2_id"]):
            await interaction.response.send_message(
                "That member is not a player in this match.", ephemeral=True
            )
            return
        if m["status"] == "finished":
            await interaction.response.send_message(
                f"Match `#{match_id}` already has a recorded result.", ephemeral=True
            )
            return
        loser_id = m["player2_id"] if winner.id == m["player1_id"] else m["player1_id"]
        await self.bot.db.record_tournament_match_result(
            match_id=match_id,
            tournament_id=m["tournament_id"],
            winner_id=winner.id,
            loser_id=loser_id,
        )
        await interaction.response.send_message(f"✅ Match `#{match_id}` winner recorded: {winner.mention}.")

    async def _tournament_for_card(self, interaction: discord.Interaction) -> tuple[dict[str, Any], str] | None:
        """The running tournament, and the line that goes under its name."""
        assert interaction.guild is not None
        await interaction.response.defer()
        t = await self.bot.db.get_active_tournament(interaction.guild.id)
        if not t:
            await interaction.followup.send("No active tournament.", ephemeral=True)
            return None
        bracket = {"single_elim": "Single elimination", "double_elim": "Double elimination",
                   "round_robin": "Round robin", "swiss": "Swiss"}.get(t["format_type"], t["format_type"])
        stage = "open for sign-ups" if not t["current_round"] else f"round {t['current_round']}"
        return t, f"{bracket}, {t['debate_format']} format, {stage}"

    @tournament_group.command(name="standings", description="Who is ahead in the tournament, and who is out")
    @app_commands.guild_only()
    async def tourney_standings(self, interaction: discord.Interaction) -> None:
        found = await self._tournament_for_card(interaction)
        if found is None or interaction.guild is None:
            return
        t, subtitle = found
        rows = await self.bot.db.list_tournament_participants(t["id"])
        members = [interaction.guild.get_member(row["user_id"]) for row in rows]
        shown = min(len(rows), STANDINGS_SHOWN)
        pictures = await cards.avatars_of(members[:shown])
        contestants, place = [], 0
        for index, (row, member) in enumerate(zip(rows, members)):
            # The same record is the same place
            if not index or any(row[key] != rows[index - 1][key] for key in ("points", "wins", "losses")):
                place = index + 1
            contestants.append(cards.Contestant(
                place, member.display_name if member else "Former member", member.name if member else "",
                pictures[index] if index < shown else None, row["wins"], row["losses"], row["points"],
                out=bool(row["eliminated"]),
            ))
        card = cards.Card(
            cards.render_standings_card, dict(title=t["name"], subtitle=subtitle, contestants=contestants),
            "standings.png", f"Standings: {t['name']}",
            [subtitle] + [
                f"{person.place}. {person.name}, {person.wins} won, {person.losses} lost" + (", out" if person.out else "")
                for person in contestants
            ],
        )
        await interaction.followup.send(**await card.payload())

    @tournament_group.command(name="bracket", description="Who met whom in each round, and who won")
    @app_commands.guild_only()
    async def tourney_bracket(self, interaction: discord.Interaction) -> None:
        found = await self._tournament_for_card(interaction)
        if found is None or interaction.guild is None:
            return
        t, subtitle = found
        guild = interaction.guild

        def name_of(user_id: int | None) -> str:
            member = guild.get_member(user_id) if user_id else None
            return member.display_name if member else "Former member"

        matches = [
            cards.Match(
                row["id"], row["round_number"], name_of(row["player1_id"]), name_of(row["player2_id"]),
                row["player1_id"], row["player2_id"], row["winner_id"],
            )
            for row in await self.bot.db.list_tournament_matches(t["id"])
        ]
        signed_up = len(await self.bot.db.list_tournament_participants(t["id"]))
        card = cards.Card(
            cards.render_bracket_card,
            dict(title=t["name"], subtitle=subtitle, matches=matches, signed_up=signed_up,
                 knockout=t["format_type"] == "single_elim"),
            "bracket.png", f"Bracket: {t['name']}",
            [subtitle] + [
                f"Round {match.round}, match {match.number}: {match.first} against {match.second}"
                + (f", won by {name_of(match.winner_id)}" if match.winner_id else "")
                for match in matches
            ],
        )
        await interaction.followup.send(**await card.payload())

    @tournament_group.command(name="schedule", description="Post tournament schedule notice")
    @app_commands.guild_only()
    async def tourney_schedule(self, interaction: discord.Interaction, details: str) -> None:
        if not isinstance(interaction.user, discord.Member) or not _has_tournament_role(interaction.user, self.bot):
            await interaction.response.send_message("Tournament Directors / Admins only.", ephemeral=True)
            return
        await interaction.response.send_message(
            embed=make_embed(title="🗓️ Tournament Schedule", description=details, color=Colors.INFO)
        )

    @tournament_group.command(name="announce", description="Post an announcement to #tournament-announcements")
    @app_commands.guild_only()
    async def tourney_announce(self, interaction: discord.Interaction, message: str) -> None:
        if not isinstance(interaction.user, discord.Member) or not _has_tournament_role(interaction.user, self.bot):
            await interaction.response.send_message("Tournament Directors / Admins only.", ephemeral=True)
            return
        assert interaction.guild is not None
        ch = resolve_channel(interaction.guild, "tournament-announcements", self.bot.config)
        embed = make_embed(title="📢 Tournament Announcement", description=message, color=Colors.PRIMARY)
        if isinstance(ch, discord.TextChannel):
            await ch.send(embed=embed)
            await interaction.response.send_message(f"Posted in {ch.mention}.", ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed)

    @tournament_group.command(name="champion", description="Crown the tournament champion and post to #hall-of-champions")
    @app_commands.guild_only()
    async def tourney_champion(self, interaction: discord.Interaction, member: discord.Member) -> None:
        if not isinstance(interaction.user, discord.Member) or not _has_tournament_role(interaction.user, self.bot):
            await interaction.response.send_message("Tournament Directors / Admins only.", ephemeral=True)
            return
        assert interaction.guild is not None
        t = await self.bot.db.get_active_tournament(interaction.guild.id)
        if t:
            await self.bot.db.finish_tournament(t["id"], member.id)
        await self.bot.db.award_achievement(
            interaction.guild.id, member.id, "tournament_champion", "Tournament Champion", "Won a server tournament."
        )
        hall = resolve_channel(interaction.guild, "hall-of-champions", self.bot.config)
        embed = make_embed(
            title="👑 Tournament Champion Crowned!",
            description=f"Congratulations to {member.mention} for winning **{t['name'] if t else 'the tournament'}**!",
            color=Colors.SUCCESS,
        )
        if isinstance(hall, discord.TextChannel):
            await hall.send(embed=embed)
        await interaction.response.send_message(embed=embed)

    # ---- /matchmaking & /practice ----

    @matchmaking_group.command(name="join", description="Join the debate opponent matchmaking queue")
    @app_commands.guild_only()
    async def mm_join(self, interaction: discord.Interaction, format_name: str = "1v1") -> None:
        assert interaction.guild_id is not None
        opponent_id = await self.bot.db.matchmaking_join(
            interaction.guild_id, interaction.user.id, format_name
        )
        if opponent_id is not None:
            await interaction.response.send_message(
                f"⚔️ Match found! {interaction.user.mention} vs <@{opponent_id}> (`{format_name}`)."
            )
        else:
            await interaction.response.send_message(
                f"🔍 Joined `{format_name}` matchmaking queue! You'll be paired as soon as someone else joins.",
                ephemeral=True,
            )

    @matchmaking_group.command(name="leave", description="Leave the matchmaking queue")
    @app_commands.guild_only()
    async def mm_leave(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        removed = await self.bot.db.matchmaking_leave(interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(
            "Left matchmaking queue." if removed else "You were not in the matchmaking queue.",
            ephemeral=True,
        )

    @practice_group.command(name="solo", description="Get a solo debate prompt for self-practice")
    async def practice_solo(self, interaction: discord.Interaction, topic: str = "AI regulation") -> None:
        await self._run_ai_cmd(interaction, "practice", "🎯 Solo Practice Prompt", topic)

    @practice_group.command(name="drill", description="Get a 2-minute rebuttal drill")
    async def practice_drill(self, interaction: discord.Interaction, claim: str = "Universal basic income reduces poverty") -> None:
        await self._run_ai_cmd(interaction, "rebuttal", "🏋️ Rebuttal Drill", claim)

    @practice_group.command(name="partner", description="Find a practice partner in matchmaking")
    @app_commands.guild_only()
    async def practice_partner(self, interaction: discord.Interaction) -> None:
        await self.mm_join.callback(self, interaction, "Practice")

    # ---- Engagement ----

    @app_commands.command(name="changemymind", description="Post a Change My Mind prompt with a 'Mind Changed' credit button")
    @app_commands.guild_only()
    async def changemymind_cmd(self, interaction: discord.Interaction, claim: str) -> None:
        view = discord.ui.View(timeout=None)
        view.add_item(ChangeMyMindButton(interaction.user.id, 0))
        await interaction.response.send_message(
            embed=make_embed(
                title="🧠 Change My Mind",
                description=f"**{interaction.user.display_name}:**\n> {claim}",
                color=Colors.INFO,
                footer="Click 'Mind Changed' if someone persuaded you!",
            ),
            view=view,
        )

    @app_commands.command(name="devilsadvocate", description="Explore the strongest case from the other side")
    async def devilsadvocate_cmd(self, interaction: discord.Interaction, position: str) -> None:
        await self._run_ai_cmd(interaction, "steelman", "😈 Devil's Advocate", position)

    @app_commands.command(name="hottake", description="Post a hot take with Agree / Disagree / Depends buttons")
    @app_commands.guild_only()
    async def hottake_cmd(self, interaction: discord.Interaction, statement: str) -> None:
        view = HotTakeView(self.bot, statement)
        await interaction.response.send_message(embed=view._build_embed(), view=view)

    @fallacy_group.command(name="daily", description="Learn today's logical fallacy")
    async def fallacy_daily(self, interaction: discord.Interaction) -> None:
        name, desc, ex = random.choice(FALLACIES)
        await interaction.response.send_message(
            embed=make_embed(
                title=f"🧠 Logical Fallacy: {name}",
                description=f"**Definition:** {desc}\n**Example:** *{ex}*",
                color=Colors.INFO,
            )
        )

    @app_commands.command(name="trivia", description="Answer a quick debate trivia question")
    async def trivia_cmd(self, interaction: discord.Interaction) -> None:
        q, ans = random.choice(TRIVIA_QUESTIONS)
        await interaction.response.send_message(
            embed=make_embed(title="❓ Debate Trivia", description=f"**Q:** {q}\n\n**A:** ||{ans}||", color=Colors.PRIMARY)
        )

    @app_commands.command(name="glossary", description="Look up common debate terms")
    async def glossary_cmd(self, interaction: discord.Interaction, term: str | None = None) -> None:
        if term and term.lower() in GLOSSARY:
            desc = f"**{term.title()}:** {GLOSSARY[term.lower()]}"
        else:
            desc = "\n".join(f"• **{k.title()}:** {v}" for k, v in GLOSSARY.items())
        await interaction.response.send_message(
            embed=make_embed(title="📖 Debate Glossary", description=desc, color=Colors.INFO),
            ephemeral=True,
        )

    @app_commands.command(name="resources", description="Useful debate learning resources")
    async def resources_cmd(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            embed=make_embed(
                title="📚 Debate Learning Resources",
                description=(
                    "• Use `/formats` for debate format guides\n"
                    "• Use `/debate-tools coach` for feedback on a speech\n"
                    "• Use `/debate-tools factcheck` to compare a claim with web sources\n"
                    "• Use `/practice solo` or `/practice drill` anytime!"
                ),
                color=Colors.INFO,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="formats", description="View all supported debate formats")
    async def formats_cmd(self, interaction: discord.Interaction) -> None:
        desc = "\n".join(f"• **{name}:** {info['desc']}" for name, info in DEBATE_FORMATS.items())
        await interaction.response.send_message(
            embed=make_embed(title="⚖️ Supported Debate Formats", description=desc, color=Colors.PRIMARY),
            ephemeral=True,
        )

    # ---- /archive, /setup, /settings ----

    @archive_group.command(name="save", description="Save a debate summary to #debate-archive")
    @app_commands.guild_only()
    async def archive_save(
        self, interaction: discord.Interaction, topic: str, summary: str, category: str = "open-topics", winner_side: str = "draw"
    ) -> None:
        assert interaction.guild is not None
        aid = await self.bot.db.save_debate_archive(
            guild_id=interaction.guild.id,
            debate_id=None,
            topic=topic,
            category=category,
            format_name="Oxford",
            summary=summary,
            winner_side=winner_side,
            channel_id=interaction.channel_id,
            thread_id=interaction.channel_id if isinstance(interaction.channel, discord.Thread) else None,
        )
        await interaction.response.send_message(f"📁 Saved debate archive `#{aid}`.", ephemeral=True)

    @archive_group.command(name="search", description="Search archived debates")
    @app_commands.guild_only()
    async def archive_search(self, interaction: discord.Interaction, query: str) -> None:
        assert interaction.guild_id is not None
        rows = await self.bot.db.search_archives(interaction.guild_id, query)
        lines = [f"`#{r['id']}` **{r['topic']}** ({r['winner_side']}) — {r['summary'][:80]}" for r in rows]
        await interaction.response.send_message(
            embed=make_embed(
                title=f"🔍 Archive Search: {query}",
                description="\n".join(lines) if lines else "No matching archives found.",
                color=Colors.INFO,
            ),
            ephemeral=True,
        )

    @archive_group.command(name="export", description="Export archived debates as a text summary")
    @app_commands.guild_only()
    async def archive_export(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        rows = await self.bot.db.search_archives(interaction.guild_id, "", limit=25)
        content = "\n".join(f"#{r['id']} | {r['topic']} | {r['winner_side']} | {r['summary']}" for r in rows) or "No archives."
        await interaction.response.send_message(
            file=discord.File(io.BytesIO(content.encode("utf-8")), filename="debate_archives.txt"),
            ephemeral=True,
        )

    @app_commands.command(name="setup", description="Configure debate feature toggles and channels")
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def setup_cmd(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        s = await self.bot.db.get_guild_settings(interaction.guild_id)
        debate_ch = f"<#{s['debate_channel_id']}>" if s.get("debate_channel_id") else "Default"
        ai_state = "ON" if s.get("ai_mod_enabled", 1) else "OFF"
        await interaction.response.send_message(
            embed=make_embed(
                title="⚙️ Debate Feature Configuration",
                description=(
                    f"**Debate Channel:** {debate_ch}\n"
                    f"**Round Minutes:** `{s['default_round_minutes']}` • **Rounds:** `{s['default_rounds']}` • **Voting:** `{s['voting_minutes']}m`\n"
                    f"**AI Moderation:** `{ai_state}`"
                ),
                color=Colors.INFO,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="settings", description="Toggle personal DM debate reminder notifications")
    @app_commands.describe(dm_reminders="Receive DM reminders for upcoming debates")
    @app_commands.guild_only()
    async def settings_cmd(self, interaction: discord.Interaction, dm_reminders: bool) -> None:
        assert interaction.guild_id is not None
        await self.bot.db.set_dm_reminders(interaction.guild_id, interaction.user.id, dm_reminders)
        await interaction.response.send_message(
            f"✅ DM debate reminders set to **{'Enabled' if dm_reminders else 'Disabled'}**.",
            ephemeral=True,
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(ArenaCog(bot))
