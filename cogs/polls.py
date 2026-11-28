"""Interactive polls cog using slash commands and persistent buttons."""

from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.embeds import Colors, discord_ts, make_embed, pct, progress_bar

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger(__name__)

OPTION_EMOJIS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣"]


def build_poll_embed(
    poll: dict[str, Any], counts: list[int], total_voters: int
) -> discord.Embed:
    """Build a styled poll embed with live Unicode progress bars."""
    total_votes = sum(counts)
    options: list[str] = poll["options"]
    closed: bool = poll["closed"]

    lines: list[str] = []
    for idx, label in enumerate(options):
        c = counts[idx] if idx < len(counts) else 0
        bar = progress_bar(c, total_votes, width=12)
        p = pct(c, total_votes)
        emoji = OPTION_EMOJIS[idx] if idx < len(OPTION_EMOJIS) else "•"
        lines.append(f"{emoji} **{label}**\n`{bar}` **{p}%** ({c} vote{'s' if c != 1 else ''})")

    status_parts = [
        "🔒 **Closed**" if closed else "🟢 **Open**",
        "Multi-select" if poll["multi_select"] else "Single choice",
        f"{total_voters} voter{'s' if total_voters != 1 else ''}",
    ]
    if poll["ends_at"] and not closed:
        status_parts.append(f"Ends {discord_ts(poll['ends_at'], 'R')}")

    embed = make_embed(
        title=f"📊 {poll['question']}",
        description="\n\n".join(lines),
        color=Colors.NEUTRAL if closed else Colors.PRIMARY,
        footer=f"Poll #{poll['id']} • Created by user ID {poll['creator_id']}",
    )
    embed.add_field(name="Status", value=" • ".join(status_parts), inline=False)
    return embed


class PollActionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"poll:(?P<action>opt_\d+|close|refresh):(?P<poll_id>\d+)",
):
    """Persistent button handler for poll option votes, close, and refresh."""

    def __init__(
        self,
        action: str,
        poll_id: int,
        *,
        label: str | None = None,
        emoji: str | None = None,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        disabled: bool = False,
        row: int | None = None,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"poll:{action}:{poll_id}",
                disabled=disabled,
                row=row,
            )
        )
        self.action = action
        self.poll_id = poll_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> PollActionButton:
        return cls(
            action=match.group("action"),
            poll_id=int(match.group("poll_id")),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
            disabled=item.disabled,
            row=item.row,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: DebateBot = interaction.client  # type: ignore[assignment]
        poll = await bot.db.get_poll(self.poll_id)
        if not poll:
            await interaction.response.send_message(
                "This poll could not be found.", ephemeral=True
            )
            return

        if self.action == "close":
            is_mod = bool(
                isinstance(interaction.user, discord.Member)
                and interaction.user.guild_permissions.manage_messages
            )
            if interaction.user.id != poll["creator_id"] and not is_mod:
                await interaction.response.send_message(
                    "Only the poll creator or a moderator can close this poll.",
                    ephemeral=True,
                )
                return
            closed_poll = await bot.db.close_poll(self.poll_id)
            if not closed_poll:
                await interaction.response.send_message(
                    "This poll is already closed.", ephemeral=True
                )
                return
            await self._update_poll_message(interaction, bot, closed_poll, reply="Poll closed.")
            return

        if self.action == "refresh":
            await self._update_poll_message(interaction, bot, poll, reply="Poll results refreshed.")
            return

        if self.action.startswith("opt_"):
            option_idx = int(self.action.split("_", 1)[1])
            ok, msg = await bot.db.toggle_poll_vote(
                self.poll_id, interaction.user.id, option_idx
            )
            updated_poll = await bot.db.get_poll(self.poll_id)
            if ok and updated_poll:
                await self._update_poll_message(interaction, bot, updated_poll, reply=msg)
            else:
                await interaction.response.send_message(msg, ephemeral=True)

    async def _update_poll_message(
        self,
        interaction: discord.Interaction,
        bot: DebateBot,
        poll: dict[str, Any],
        reply: str,
    ) -> None:
        counts, voters = await bot.db.get_poll_results(
            poll["id"], len(poll["options"])
        )
        embed = build_poll_embed(poll, counts, voters)
        view = build_poll_view(poll)
        if interaction.message:
            try:
                await interaction.message.edit(embed=embed, view=view)
            except discord.HTTPException:
                pass
        await interaction.response.send_message(reply, ephemeral=True)


def build_poll_view(poll: dict[str, Any]) -> discord.ui.View:
    """Build the persistent button view for a poll."""
    view = discord.ui.View(timeout=None)
    closed = poll["closed"]
    for idx, label in enumerate(poll["options"]):
        short_label = label[:70] + ("…" if len(label) > 70 else "")
        emoji = OPTION_EMOJIS[idx] if idx < len(OPTION_EMOJIS) else None
        view.add_item(
            PollActionButton(
                action=f"opt_{idx}",
                poll_id=poll["id"],
                label=short_label,
                emoji=emoji,
                style=discord.ButtonStyle.primary,
                disabled=closed,
                row=idx // 3,
            )
        )

    control_row = (len(poll["options"]) - 1) // 3 + 1
    view.add_item(
        PollActionButton(
            action="refresh",
            poll_id=poll["id"],
            label="Refresh",
            emoji="🔄",
            style=discord.ButtonStyle.secondary,
            disabled=False,
            row=control_row,
        )
    )
    view.add_item(
        PollActionButton(
            action="close",
            poll_id=poll["id"],
            label="Close Poll",
            emoji="🔒",
            style=discord.ButtonStyle.danger,
            disabled=closed,
            row=control_row,
        )
    )
    return view


class PollsCog(commands.GroupCog, group_name="poll", description="Create interactive polls with buttons"):
    """Slash commands and background expiry task for interactive polls."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.expire_polls_task.start()

    async def cog_unload(self) -> None:
        self.expire_polls_task.cancel()

    @tasks.loop(seconds=20)
    async def expire_polls_task(self) -> None:
        due = await self.bot.db.get_due_polls(time.time())
        for poll in due:
            closed_poll = await self.bot.db.close_poll(poll["id"])
            if not closed_poll or not closed_poll["message_id"]:
                continue
            channel = self.bot.get_channel(closed_poll["channel_id"])
            if channel is None:
                try:
                    channel = await self.bot.fetch_channel(closed_poll["channel_id"])
                except discord.HTTPException:
                    continue
            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                continue
            try:
                msg = await channel.fetch_message(closed_poll["message_id"])
                counts, voters = await self.bot.db.get_poll_results(
                    closed_poll["id"], len(closed_poll["options"])
                )
                await msg.edit(
                    embed=build_poll_embed(closed_poll, counts, voters),
                    view=build_poll_view(closed_poll),
                )
            except discord.HTTPException as exc:
                log.debug("Could not update expired poll %s: %s", poll["id"], exc)

    @expire_polls_task.before_loop
    async def before_expire_polls(self) -> None:
        await self.bot.wait_until_ready()

    @app_commands.command(name="create", description="Create a multi-option poll with live buttons")
    @app_commands.describe(
        question="The poll question",
        option1="First option",
        option2="Second option",
        option3="Third option (optional)",
        option4="Fourth option (optional)",
        option5="Fifth option (optional)",
        multi_select="Allow voters to pick multiple options",
        duration_minutes="Auto-close after N minutes (optional)",
    )
    @app_commands.guild_only()
    async def poll_create(
        self,
        interaction: discord.Interaction,
        question: app_commands.Range[str, 3, 200],
        option1: app_commands.Range[str, 1, 80],
        option2: app_commands.Range[str, 1, 80],
        option3: app_commands.Range[str, 1, 80] | None = None,
        option4: app_commands.Range[str, 1, 80] | None = None,
        option5: app_commands.Range[str, 1, 80] | None = None,
        multi_select: bool = False,
        duration_minutes: app_commands.Range[int, 1, 10080] | None = None,
    ) -> None:
        options = [opt for opt in (option1, option2, option3, option4, option5) if opt]
        await self._publish_poll(
            interaction, question, options, multi_select=multi_select, duration_minutes=duration_minutes
        )

    @app_commands.command(name="quick", description="Create an instant Yes / No / Abstain poll")
    @app_commands.describe(
        question="The question to vote on",
        duration_minutes="Auto-close after N minutes (optional)",
    )
    @app_commands.guild_only()
    async def poll_quick(
        self,
        interaction: discord.Interaction,
        question: app_commands.Range[str, 3, 200],
        duration_minutes: app_commands.Range[int, 1, 10080] | None = None,
    ) -> None:
        await self._publish_poll(
            interaction,
            question,
            ["Yes", "No", "Abstain"],
            multi_select=False,
            duration_minutes=duration_minutes,
        )

    async def _publish_poll(
        self,
        interaction: discord.Interaction,
        question: str,
        options: list[str],
        *,
        multi_select: bool,
        duration_minutes: int | None,
    ) -> None:
        assert interaction.guild_id is not None
        assert interaction.channel_id is not None

        poll = await self.bot.db.create_poll(
            guild_id=interaction.guild_id,
            channel_id=interaction.channel_id,
            question=question,
            creator_id=interaction.user.id,
            options=options,
            multi_select=multi_select,
            duration_minutes=duration_minutes,
        )
        counts = [0] * len(options)
        embed = build_poll_embed(poll, counts, 0)
        view = build_poll_view(poll)

        await interaction.response.send_message(embed=embed, view=view)
        msg = await interaction.original_response()
        await self.bot.db.set_poll_message(poll["id"], msg.id)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(PollsCog(bot))
