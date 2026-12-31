"""/automate: the owner runs a prepared set of server changes, once.

The owner says what they want, it is written as a job (see ``automations/``),
and this command shows the complete list and waits. Nothing on the server
changes until the owner presses Confirm, and every run can be undone.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from typing import TYPE_CHECKING, Any, Awaitable, Callable

import discord
from discord import app_commands
from discord.ext import commands

from automations import find_job, newest_job
from utils.automation import Context, Job, Outcome, Plan, Rest, Step, plan_job, run_steps, undo_steps
from utils.embeds import Colors, discord_ts, progress_bar
from utils.mod_actions import post_bot_log

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.automate")

PROGRESS_SECONDS = 2.0
PAGE_CHARACTERS = 3900
FIELD_CHARACTERS = 900
OVERVIEW = "overview"
# The last audit entries of a run arrive a moment after the change itself.
SETTLE_SECONDS = 4.0


def _is_owner(interaction: discord.Interaction) -> bool:
    return interaction.guild is not None and interaction.user.id == interaction.guild.owner_id


def _bullets(lines: list[str], limit: int = PAGE_CHARACTERS) -> str:
    shown: list[str] = []
    used = 0
    for index, line in enumerate(lines):
        text = f"• {line}"
        if used + len(text) > limit - 60:
            shown.append(f"… and {len(lines) - index} more, listed in the file")
            break
        shown.append(text)
        used += len(text) + 1
    return "\n".join(shown)


class PlanView(discord.ui.View):
    """The full list of changes, one page per section, with Confirm and Cancel."""

    def __init__(self, cog: AutomateCog, job: Job, planned: list[tuple[Step, Plan]], owner_id: int) -> None:
        super().__init__(timeout=900)
        self.cog, self.job, self.owner_id = cog, job, owner_id
        self.todo: dict[str, list[Plan]] = {}
        self.blocked: list[Plan] = []
        for step, plan in planned:
            if plan.state == "todo":
                self.todo.setdefault(step.section, []).append(plan)
            elif plan.state == "blocked":
                self.blocked.append(plan)
        self.count = sum(map(len, self.todo.values()))
        self.done = sum(plan.state == "done" for _, plan in planned)

        self.pages = discord.ui.Select(
            placeholder="Read the changes, section by section",
            options=[discord.SelectOption(label="Overview", value=OVERVIEW, default=True)] + [
                discord.SelectOption(label=section, value=section, description=f"{len(plans)} change(s)")
                for section, plans in self.todo.items()
            ],
        )
        self.pages.callback = self._turn_page
        self.add_item(self.pages)
        self.confirm.label = f"Confirm: make {self.count} change(s)"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    def overview(self) -> discord.Embed:
        embed = discord.Embed(title=self.job.title, description=self.job.summary, color=Colors.PRIMARY)
        embed.add_field(
            name=f"{self.count} change(s) waiting",
            value="\n".join(f"**{section}**: {len(plans)}" for section, plans in self.todo.items()) or "None",
            inline=False,
        )
        if self.done:
            embed.add_field(name="Already in place", value=f"{self.done}, these will be skipped", inline=False)
        if self.blocked:
            text = "\n".join(f"• {plan.line}: {'; '.join(plan.details)}" for plan in self.blocked)
            embed.add_field(name="Can't be done right now", value=text[:1024], inline=False)
        embed.set_footer(
            text="Nothing changes until you press Confirm. It takes a few minutes, and you can undo all of it."
        )
        return embed

    async def _turn_page(self, interaction: discord.Interaction) -> None:
        section = self.pages.values[0]
        for option in self.pages.options:
            option.default = option.value == section
        if section != OVERVIEW:
            embed = discord.Embed(
                title=section, description=_bullets([plan.line for plan in self.todo[section]]),
                color=Colors.PRIMARY,
            )
            embed.set_footer(text="The attached file also lists every permission.")
        else:
            embed = self.overview()
        await interaction.response.edit_message(embed=embed, view=self)

    def as_file(self) -> discord.File:
        lines = [self.job.title, "=" * len(self.job.title), ""]
        for section, plans in self.todo.items():
            lines += [section, "-" * len(section)]
            for plan in plans:
                lines.append(f"* {plan.line}")
                lines += [f"    {detail}" for detail in plan.details]
            lines.append("")
        if self.blocked:
            lines += ["Can't be done right now", "-" * 23]
            lines += [f"* {plan.line}: {'; '.join(plan.details)}" for plan in self.blocked]
        return discord.File(io.BytesIO("\n".join(lines).encode("utf-8")), filename="automate-plan.txt")

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success, row=1)
    async def confirm(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        self.stop()
        await self.cog.run(interaction, self.job)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="Cancelled. Nothing was changed.", embed=None, view=None, attachments=[]
        )


class ConfirmUndoView(discord.ui.View):
    def __init__(self, cog: AutomateCog, job: Job, owner_id: int) -> None:
        super().__init__(timeout=300)
        self.cog, self.job, self.owner_id = cog, job, owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    @discord.ui.button(label="Yes, undo all of it", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        self.stop()
        await self.cog.undo(interaction, self.job)

    @discord.ui.button(label="Keep it", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="Kept. Nothing was changed.", embed=None, view=None)


class AutomateUndoButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"automate:undo:(?P<job_id>[\w-]{1,80})"
):
    """Undo, on the report in automate-logs. Works after restarts."""

    def __init__(self, job_id: str) -> None:
        super().__init__(discord.ui.Button(
            label="Undo", emoji="↩️", style=discord.ButtonStyle.danger, custom_id=f"automate:undo:{job_id}",
        ))
        self.job_id = job_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ) -> AutomateUndoButton:
        return cls(match["job_id"])

    async def callback(self, interaction: discord.Interaction) -> None:
        # By name, not isinstance: a loaded cog's class is a copy of this one.
        cog: AutomateCog | None = interaction.client.get_cog("AutomateCog")  # type: ignore[attr-defined]
        job = find_job(self.job_id)
        if cog is None or job is None:
            await interaction.response.send_message("This run can no longer be undone.", ephemeral=True)
            return
        await cog.ask_undo(interaction, job)


def undo_view(job: Job) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(AutomateUndoButton(job.id))
    return view


class AutomateCog(commands.Cog):
    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self._busy: set[int] = set()

    # ------------------------------------------------------------------
    # Showing the plan
    # ------------------------------------------------------------------

    @app_commands.command(name="automate", description="Set up the changes you asked for (server owner only)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    async def automate_cmd(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        assert guild is not None
        if not _is_owner(interaction):
            await interaction.response.send_message("Only the server owner can use this.", ephemeral=True)
            return
        if guild.id != self.bot.config.guild_id:
            await interaction.response.send_message("This job was written for another server.", ephemeral=True)
            return
        if guild.id in self._busy:
            await interaction.response.send_message("A run is already going. Please wait for it.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        job = newest_job()
        ctx = await self._context(guild, job, interaction.user)
        planned = await plan_job(ctx, job.build(self.bot.config, guild))
        view = PlanView(self, job, planned, interaction.user.id)

        if view.count == 0:
            await interaction.followup.send(embed=await self._nothing_to_do(guild, job, view),
                                            view=undo_view(job), ephemeral=True)
            return
        await interaction.followup.send(embed=view.overview(), view=view, file=view.as_file(), ephemeral=True)

    async def _nothing_to_do(self, guild: discord.Guild, job: Job, view: PlanView) -> discord.Embed:
        embed = view.overview()
        embed.clear_fields()
        runs = await self.bot.db.list_automation_runs(guild.id, job.id)
        when = f" It last ran {discord_ts(runs[0]['started_at'])}." if runs else ""
        embed.description = f"Everything in this job is already in place, so there is nothing to run.{when}"
        if view.blocked:
            text = "\n".join(f"• {plan.line}: {'; '.join(plan.details)}" for plan in view.blocked)
            embed.add_field(name="Can't be done right now", value=text[:1024], inline=False)
        embed.color = Colors.SUCCESS
        embed.remove_footer()
        return embed

    async def _context(self, guild: discord.Guild, job: Job, user: discord.abc.User) -> Context:
        ctx = Context(self.bot, guild, job.id, Rest(self.bot, guild.id, f"/automate by {user}"))
        await ctx.refresh()
        return ctx

    # ------------------------------------------------------------------
    # Running
    # ------------------------------------------------------------------

    def _reporter(
        self, interaction: discord.Interaction, title: str
    ) -> Callable[[int, int, str], Awaitable[None]]:
        """Shows progress, at a pace Discord accepts."""
        last = 0.0

        async def report(index: int, total: int, line: str) -> None:
            nonlocal last
            now = time.monotonic()
            if now - last < PROGRESS_SECONDS:
                return
            last = now
            embed = discord.Embed(
                title=title, description=f"{progress_bar(index, total)} {index} of {total}\n{line[:300]}",
                color=Colors.INFO,
            )
            try:
                await interaction.edit_original_response(embed=embed)
            except discord.HTTPException:
                pass  # the run matters more than its progress bar

        return report

    async def run(self, interaction: discord.Interaction, job: Job) -> None:
        guild = interaction.guild
        assert guild is not None
        if not _is_owner(interaction) or guild.id in self._busy:
            await interaction.response.send_message("A run is already going. Please wait for it.", ephemeral=True)
            return
        self._busy.add(guild.id)
        run_id: int | None = None
        outcome = Outcome()
        unfinished: list[str] = []
        try:
            await interaction.response.edit_message(
                embed=discord.Embed(title="Starting…", color=Colors.INFO), view=None, attachments=[]
            )
            with self.bot.log_hub.quiet(guild.id):
                ctx = await self._context(guild, job, interaction.user)
                ctx.run_id = run_id = await self.bot.db.start_automation_run(
                    guild.id, job.id, interaction.user.id
                )
                steps = job.build(self.bot.config, guild)
                outcome = await run_steps(ctx, steps, self._reporter(interaction, "Setting up your server"))
                if outcome.stopped is None:
                    # Look at the server again instead of trusting that it worked.
                    await ctx.refresh()
                    failed = {line for line, _ in outcome.failed}
                    unfinished = [
                        plan.line for _, plan in await plan_job(ctx, steps)
                        if plan.state != "done" and plan.line not in failed
                    ]
                await self.bot.db.finish_automation_run(
                    run_id, "partial" if outcome.failed or unfinished else "done"
                )
                await asyncio.sleep(SETTLE_SECONDS)
        except Exception:
            log.exception("/automate stopped early")
            outcome.stopped = "Something went wrong in the bot, so it stopped there. The details are in bot-errors."
            if run_id is not None:
                await self.bot.db.finish_automation_run(run_id, "partial")
        finally:
            self._busy.discard(guild.id)
        await self._report(interaction, job, outcome, unfinished)

    async def _report(
        self, interaction: discord.Interaction, job: Job, outcome: Outcome, unfinished: list[str]
    ) -> None:
        guild = interaction.guild
        assert guild is not None
        problems = [f"{line}: {why}" for line, why in outcome.failed]
        problems += [f"{line}: it did not stay in place" for line in unfinished]
        complete = not problems and outcome.stopped is None
        embed = discord.Embed(
            title="✅ All done" if complete else "⚠️ Not finished",
            description=f"**{job.title}**\n{len(outcome.done)} change(s) made.",
            color=Colors.SUCCESS if complete else Colors.WARNING,
            timestamp=discord.utils.utcnow(),
        )
        if outcome.stopped is not None:
            embed.add_field(name="Stopped early", value=outcome.stopped, inline=False)
        if problems:
            embed.add_field(
                name=f"Not done: {len(problems)}", value=_bullets(problems, FIELD_CHARACTERS), inline=False
            )
        if not complete:
            embed.add_field(
                name="What to do", value="Run `/automate` again. It does only what is missing.", inline=False
            )
        if outcome.notes:
            embed.add_field(name="Good to know", value=_bullets(outcome.notes, FIELD_CHARACTERS), inline=False)
        try:
            await interaction.edit_original_response(embed=embed, view=undo_view(job))
        except discord.HTTPException:
            log.info("The owner's own copy of the report could not be shown; it is in automate-logs")

        record = embed.copy()
        record.add_field(name="Run by", value=interaction.user.mention)
        text = "\n".join([
            f"{job.title}", "", f"Made ({len(outcome.done)}):", *[f"* {line}" for line in outcome.done],
            "", f"Not done ({len(problems)}):", *[f"* {line}" for line in problems],
            *(["", outcome.stopped] if outcome.stopped else []),
        ])
        self.bot.log_hub.push(
            guild, "automate-logs", record, view=undo_view(job),
            files=[discord.File(io.BytesIO(text.encode("utf-8")), filename="automate-report.txt")],
        )

    # ------------------------------------------------------------------
    # Undoing
    # ------------------------------------------------------------------

    async def ask_undo(self, interaction: discord.Interaction, job: Job) -> None:
        guild = interaction.guild
        assert guild is not None
        if not _is_owner(interaction):
            await interaction.response.send_message("Only the server owner can undo this.", ephemeral=True)
            return
        if guild.id in self._busy:
            await interaction.response.send_message("A run is already going. Please wait for it.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        rows = await self.bot.db.list_automation_steps(guild.id, job.id)
        if not rows:
            await interaction.followup.send("There is nothing to undo.", ephemeral=True)
            return
        made = {
            int(row["undo"]["channel_id"]) for row in rows
            if row["undo"].get("op") == "delete_channel" and row["undo"].get("channel_id")
        }
        ctx = await self._context(guild, job, interaction.user)
        channels = [ctx.channels[channel_id] for channel_id in made if channel_id in ctx.channels]
        logs = self.bot.registry.id(guild.id, "logs-category")
        used = [
            str(raw["name"]) for raw in channels
            if raw.get("last_message_id") and raw.get("parent_id") != str(logs)
        ]
        deletes = f"deletes the **{len(channels)}** channel(s) it made and " if channels else ""
        lines = [
            f"This {deletes}puts back the names, permissions and texts it changed "
            f"(**{len(rows) - len(made)}** thing(s)).",
        ]
        if used:
            lines.append(f"**These have messages in them, which will be lost:** {', '.join(used)}"[:1000])
        if any(raw.get("parent_id") == str(logs) for raw in channels):
            lines.append("Everything in the new log channels will be lost too.")
        lines.append("Anything somebody changed by hand since then is left alone.")
        await interaction.followup.send(
            embed=discord.Embed(title=f"Undo: {job.title}?", description="\n\n".join(lines), color=Colors.DANGER),
            view=ConfirmUndoView(self, job, interaction.user.id), ephemeral=True,
        )

    async def undo(self, interaction: discord.Interaction, job: Job) -> None:
        guild = interaction.guild
        assert guild is not None
        if guild.id in self._busy:
            await interaction.response.send_message("A run is already going. Please wait for it.", ephemeral=True)
            return
        self._busy.add(guild.id)
        outcome = Outcome()
        try:
            await interaction.response.edit_message(
                embed=discord.Embed(title="Undoing…", color=Colors.INFO), view=None
            )
            with self.bot.log_hub.quiet(guild.id):
                ctx = await self._context(guild, job, interaction.user)
                rows: list[dict[str, Any]] = await self.bot.db.list_automation_steps(guild.id, job.id)
                outcome = await undo_steps(ctx, rows, self._reporter(interaction, "Undoing the changes"))
                if not outcome.failed and outcome.stopped is None:
                    for run in await self.bot.db.list_automation_runs(guild.id, job.id):
                        await self.bot.db.finish_automation_run(int(run["id"]), "undone")
                await asyncio.sleep(SETTLE_SECONDS)
        except Exception:
            log.exception("Undoing /automate stopped early")
            outcome.stopped = "Something went wrong in the bot, so it stopped there."
        finally:
            self._busy.discard(guild.id)

        complete = not outcome.failed and outcome.stopped is None
        embed = discord.Embed(
            title="↩️ Undone" if complete else "⚠️ Partly undone",
            description=f"**{job.title}**\n" + (
                "Everything it made or changed was put back."
                if complete else f"{len(outcome.done)} thing(s) were put back."
            ),
            color=Colors.SUCCESS if complete else Colors.WARNING,
        )
        if outcome.stopped is not None:
            embed.add_field(name="Stopped early", value=outcome.stopped, inline=False)
        if outcome.failed:
            embed.add_field(
                name=f"Not undone: {len(outcome.failed)}",
                value=_bullets([f"{line}: {why}" for line, why in outcome.failed], FIELD_CHARACTERS),
                inline=False,
            )
        if not complete:
            embed.add_field(name="What to do", value="Press Undo again. It does only what is left.", inline=False)
        if outcome.notes:
            embed.add_field(name="Left alone", value=_bullets(outcome.notes, FIELD_CHARACTERS), inline=False)
        try:
            await interaction.edit_original_response(embed=embed, view=None if complete else undo_view(job))
        except discord.HTTPException:
            pass
        await post_bot_log(
            self.bot, guild, title="↩️ /automate was undone" if complete else "⚠️ /automate was partly undone",
            description=f"{interaction.user.mention} undid **{job.title}**."
                        + ("" if complete else f" {len(outcome.failed)} thing(s) are still in place."),
            color=Colors.INFO,
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(AutomateCog(bot))
