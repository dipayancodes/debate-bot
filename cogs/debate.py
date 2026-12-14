"""Full-featured Debate Bot cog with slash commands, persistent buttons, modals, and timers."""

from __future__ import annotations

import logging
import random
import re
import time
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.embeds import (
    Colors,
    discord_ts,
    format_mentions,
    make_embed,
    pct,
    progress_bar,
)

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger(__name__)

DEBATE_TOPICS: dict[str, list[str]] = {
    "Tech & AI": [
        "Open-source AI models do more good than harm for society.",
        "Smartphones should be banned in all K-12 schools.",
        "Autonomous vehicles should be legally required to prioritize passenger safety over pedestrians.",
        "Social media algorithms should be regulated like public utilities.",
        "Remote work is permanently better than in-office work for tech teams.",
    ],
    "Philosophy": [
        "Free will is an illusion incompatible with modern neuroscience.",
        "Moral truths are objective rather than culturally constructed.",
        "A life focused on happiness is better than a life focused on meaning.",
        "Privacy is more important than national security in a digital age.",
        "Artificial general intelligence could deserve moral personhood.",
    ],
    "Society": [
        "Four-day workweeks should become the standard full-time schedule.",
        "Higher education should be free and publicly funded for everyone.",
        "Universal basic income is necessary in an automated economy.",
        "Voting in national elections should be mandatory for eligible citizens.",
        "Cities should ban private gas-powered cars from downtown cores.",
    ],
    "Wildcard": [
        "Cereal is technically a cold soup.",
        "Time travel tourism would destroy human history within a decade.",
        "Cats are better roommates than dogs for city apartment living.",
        "Video games are a higher form of storytelling than cinema.",
        "Colonizing Mars is a distraction from fixing Earth.",
    ],
}


def _can_manage_debate(interaction: discord.Interaction, debate: dict[str, Any]) -> bool:
    if interaction.user.id == debate["creator_id"]:
        return True
    if isinstance(interaction.user, discord.Member):
        perms = interaction.user.guild_permissions
        return perms.manage_channels or perms.administrator
    return False


def build_lobby_embed(
    debate: dict[str, Any],
    participants: dict[str, list[int]],
) -> discord.Embed:
    """Render the debate signup / overview embed."""
    status = debate["status"]
    status_map = {
        "open": ("🟢 Open for Signups", Colors.PRIMARY),
        "active": ("🔥 Debate In Progress", Colors.WARNING),
        "voting": ("🗳️ Community Voting Open", Colors.INFO),
        "finished": ("🏆 Finished", Colors.SUCCESS),
        "cancelled": ("✖️ Cancelled", Colors.NEUTRAL),
    }
    status_label, color = status_map.get(status, (status.title(), Colors.PRIMARY))

    desc_parts = []
    if debate["description"]:
        desc_parts.append(debate["description"])
    desc_parts.append(
        f"**Status:** {status_label}\n"
        f"**Format:** `{debate['mode'].upper()}` • `{debate['max_rounds']}` rounds × `{debate['round_minutes']}m`\n"
        f"**Host:** <@{debate['creator_id']}>"
    )
    if debate["thread_id"]:
        desc_parts.append(f"**Arena:** <#{debate['thread_id']}>")
    if debate["winner_side"]:
        winner_text = {
            "for": "🟢 FOR Side",
            "against": "🔴 AGAINST Side",
            "draw": "🤝 Draw",
        }.get(debate["winner_side"], debate["winner_side"])
        desc_parts.append(f"**Result:** {winner_text}")

    embed = make_embed(
        title=f"⚖️ Debate #{debate['id']}: {debate['topic']}",
        description="\n\n".join(desc_parts),
        color=color,
        footer="Use the buttons below to join a side or manage the debate.",
    )
    embed.add_field(
        name=f"🟢 FOR ({len(participants['for'])})",
        value=format_mentions(participants["for"]),
        inline=True,
    )
    embed.add_field(
        name=f"🔴 AGAINST ({len(participants['against'])})",
        value=format_mentions(participants["against"]),
        inline=True,
    )
    return embed


def build_lobby_view(debate: dict[str, Any]) -> discord.ui.View:
    """Build persistent signup and host control buttons for a debate lobby."""
    view = discord.ui.View(timeout=None)
    closed = debate["status"] != "open"
    did = debate["id"]

    view.add_item(
        DebateActionButton(
            action="join_for",
            debate_id=did,
            label="Join FOR",
            emoji="🟢",
            style=discord.ButtonStyle.success,
            disabled=closed,
            row=0,
        )
    )
    view.add_item(
        DebateActionButton(
            action="join_against",
            debate_id=did,
            label="Join AGAINST",
            emoji="🔴",
            style=discord.ButtonStyle.danger,
            disabled=closed,
            row=0,
        )
    )
    view.add_item(
        DebateActionButton(
            action="leave",
            debate_id=did,
            label="Leave Side",
            emoji="↩️",
            style=discord.ButtonStyle.secondary,
            disabled=closed,
            row=0,
        )
    )
    view.add_item(
        DebateActionButton(
            action="start",
            debate_id=did,
            label="Start Debate",
            emoji="▶️",
            style=discord.ButtonStyle.primary,
            disabled=closed,
            row=1,
        )
    )
    view.add_item(
        DebateActionButton(
            action="cancel",
            debate_id=did,
            label="Cancel",
            emoji="✖️",
            style=discord.ButtonStyle.secondary,
            disabled=debate["status"] in ("finished", "cancelled"),
            row=1,
        )
    )
    return view


def build_active_panel_embed(
    debate: dict[str, Any], participants: dict[str, list[int]]
) -> discord.Embed:
    """Render the live round tracker embed inside the debate arena."""
    embed = make_embed(
        title=f"🎙️ Round {debate['current_round']} of {debate['max_rounds']} — {debate['topic']}",
        description=(
            f"**Round Ends:** {discord_ts(debate['round_ends_at'], 'R')} ({discord_ts(debate['round_ends_at'], 't')})\n"
            f"**Format:** `{debate['mode'].upper()}` • `{debate['round_minutes']}m` per round"
        ),
        color=Colors.WARNING,
        footer=f"Debate #{debate['id']} • Host/Mods can advance rounds or open voting anytime.",
    )
    embed.add_field(
        name="🟢 FOR", value=format_mentions(participants["for"], "*None*"), inline=True
    )
    embed.add_field(
        name="🔴 AGAINST",
        value=format_mentions(participants["against"], "*None*"),
        inline=True,
    )
    return embed


def build_active_panel_view(debate: dict[str, Any]) -> discord.ui.View:
    """Build persistent round control buttons."""
    view = discord.ui.View(timeout=None)
    inactive = debate["status"] != "active"
    did = debate["id"]

    next_label = (
        "Finish Rounds → Vote"
        if debate["current_round"] >= debate["max_rounds"]
        else "Next Round"
    )
    view.add_item(
        DebateActionButton(
            action="next_round",
            debate_id=did,
            label=next_label,
            emoji="⏭️",
            style=discord.ButtonStyle.primary,
            disabled=inactive,
        )
    )
    view.add_item(
        DebateActionButton(
            action="call_vote",
            debate_id=did,
            label="Open Voting",
            emoji="🗳️",
            style=discord.ButtonStyle.success,
            disabled=inactive,
        )
    )
    view.add_item(
        DebateActionButton(
            action="end_debate",
            debate_id=did,
            label="End Now",
            emoji="🏁",
            style=discord.ButtonStyle.danger,
            disabled=debate["status"] in ("finished", "cancelled"),
        )
    )
    view.add_item(
        DebateActionButton(
            action="info",
            debate_id=did,
            label="Rules & Info",
            emoji="ℹ️",
            style=discord.ButtonStyle.secondary,
            disabled=False,
        )
    )
    return view


def build_voting_embed(
    debate: dict[str, Any],
    participants: dict[str, list[int]],
    counts: dict[str, int],
) -> discord.Embed:
    """Render the community voting panel with live vote bars."""
    total = counts["for"] + counts["against"]
    closed = debate["status"] != "voting"
    for_bar = progress_bar(counts["for"], total)
    against_bar = progress_bar(counts["against"], total)

    embed = make_embed(
        title=f"🗳️ Vote Now — {debate['topic']}",
        description=(
            f"All rounds are complete! Audience members: cast your vote for who argued best.\n"
            f"**Voting Closes:** {discord_ts(debate['voting_ends_at'], 'R') if not closed else 'Closed'}\n"
            f"**Total Ballots:** `{total}`"
        ),
        color=Colors.NEUTRAL if closed else Colors.INFO,
        footer=f"Debate #{debate['id']} • Debaters cannot vote in their own match.",
    )
    embed.add_field(
        name=f"🟢 FOR ({counts['for']} • {pct(counts['for'], total)}%)",
        value=f"{format_mentions(participants['for'], '*None*')}\n`{for_bar}`",
        inline=True,
    )
    embed.add_field(
        name=f"🔴 AGAINST ({counts['against']} • {pct(counts['against'], total)}%)",
        value=f"{format_mentions(participants['against'], '*None*')}\n`{against_bar}`",
        inline=True,
    )
    return embed


def build_voting_view(debate: dict[str, Any]) -> discord.ui.View:
    """Build persistent voting buttons."""
    view = discord.ui.View(timeout=None)
    closed = debate["status"] != "voting"
    did = debate["id"]

    view.add_item(
        DebateActionButton(
            action="vote_for",
            debate_id=did,
            label="Vote FOR",
            emoji="🟢",
            style=discord.ButtonStyle.success,
            disabled=closed,
        )
    )
    view.add_item(
        DebateActionButton(
            action="vote_against",
            debate_id=did,
            label="Vote AGAINST",
            emoji="🔴",
            style=discord.ButtonStyle.danger,
            disabled=closed,
        )
    )
    view.add_item(
        DebateActionButton(
            action="tally",
            debate_id=did,
            label="Live Tally",
            emoji="📊",
            style=discord.ButtonStyle.secondary,
            disabled=False,
        )
    )
    view.add_item(
        DebateActionButton(
            action="close_vote",
            debate_id=did,
            label="Close & Crown Winner",
            emoji="🏆",
            style=discord.ButtonStyle.primary,
            disabled=closed,
        )
    )
    return view


def build_results_embed(
    debate: dict[str, Any],
    participants: dict[str, list[int]],
    counts: dict[str, int],
    elo_deltas: dict[int, int],
) -> discord.Embed:
    """Render the final match results and ELO changes."""
    winner = debate["winner_side"]
    total = counts["for"] + counts["against"]
    if winner == "for":
        headline = "🏆 Winner: 🟢 FOR Side!"
        color = Colors.SUCCESS
    elif winner == "against":
        headline = "🏆 Winner: 🔴 AGAINST Side!"
        color = Colors.DANGER
    else:
        headline = "🤝 Result: Draw!"
        color = Colors.WARNING

    def _side_lines(uids: list[int]) -> str:
        if not uids:
            return "*None*"
        lines = []
        for uid in uids:
            delta = elo_deltas.get(uid)
            delta_str = f" (`{delta:+d} ELO`)" if delta is not None else ""
            lines.append(f"<@{uid}>{delta_str}")
        return "\n".join(lines)

    embed = make_embed(
        title=headline,
        description=(
            f"**Topic:** {debate['topic']}\n"
            f"**Final Vote:** 🟢 `{counts['for']}` ({pct(counts['for'], total)}%) vs "
            f"🔴 `{counts['against']}` ({pct(counts['against'], total)}%)"
        ),
        color=color,
        footer=f"Debate #{debate['id']} • Check /debate leaderboard for updated rankings!",
    )
    embed.add_field(name="🟢 FOR Team", value=_side_lines(participants["for"]), inline=True)
    embed.add_field(
        name="🔴 AGAINST Team", value=_side_lines(participants["against"]), inline=True
    )
    return embed


class DebateActionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=(
        r"debate:(?P<action>join_for|join_against|leave|start|cancel|"
        r"next_round|call_vote|end_debate|info|vote_for|vote_against|tally|close_vote):"
        r"(?P<debate_id>\d+)"
    ),
):
    """Persistent DynamicItem button handling all debate lifecycle interactions."""

    def __init__(
        self,
        action: str,
        debate_id: int,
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
                custom_id=f"debate:{action}:{debate_id}",
                disabled=disabled,
                row=row,
            )
        )
        self.action = action
        self.debate_id = debate_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> DebateActionButton:
        return cls(
            action=match.group("action"),
            debate_id=int(match.group("debate_id")),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
            disabled=item.disabled,
            row=item.row,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        bot: DebateBot = interaction.client  # type: ignore[assignment]
        debate = await bot.db.get_debate(self.debate_id)
        if not debate:
            await interaction.response.send_message(
                "This debate could not be found.", ephemeral=True
            )
            return

        if self.action in ("join_for", "join_against"):
            side = "for" if self.action == "join_for" else "against"
            ok, msg = await bot.db.join_debate(self.debate_id, interaction.user.id, side)
            if ok:
                await self._refresh_lobby(interaction, bot, msg)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
            return

        if self.action == "leave":
            ok, msg = await bot.db.leave_debate(self.debate_id, interaction.user.id)
            if ok:
                await self._refresh_lobby(interaction, bot, msg)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
            return

        if self.action == "start":
            if not _can_manage_debate(interaction, debate):
                await interaction.response.send_message(
                    "Only the debate host or a moderator can start this debate.",
                    ephemeral=True,
                )
                return
            ok, msg, updated = await bot.db.start_debate(self.debate_id)
            if not ok or not updated:
                await interaction.response.send_message(msg, ephemeral=True)
                return
            await self._handle_start(interaction, bot, updated)
            return

        if self.action == "cancel":
            if not _can_manage_debate(interaction, debate):
                await interaction.response.send_message(
                    "Only the debate host or a moderator can cancel this debate.",
                    ephemeral=True,
                )
                return
            cancelled = await bot.db.cancel_debate(self.debate_id)
            if not cancelled:
                await interaction.response.send_message(
                    "This debate has already finished or been cancelled.",
                    ephemeral=True,
                )
                return
            parts = await bot.db.get_participants(self.debate_id)
            if interaction.message:
                try:
                    await interaction.message.edit(
                        embed=build_lobby_embed(cancelled, parts),
                        view=build_lobby_view(cancelled),
                    )
                except discord.HTTPException:
                    pass
            await interaction.response.send_message(
                f"Debate #{self.debate_id} has been cancelled.", ephemeral=True
            )
            return

        if self.action == "info":
            parts = await bot.db.get_participants(self.debate_id)
            embed = make_embed(
                title=f"ℹ️ Debate #{debate['id']} Rules & Info",
                description=(
                    f"**Topic:** {debate['topic']}\n"
                    f"**Format:** `{debate['mode'].upper()}` • Round `{debate['current_round']}/{debate['max_rounds']}`\n"
                    f"**Round Timer:** {discord_ts(debate['round_ends_at'], 'R')}\n"
                    f"**Rules:** Stay respectful, address arguments directly, and wrap up before the round timer ends."
                ),
                color=Colors.INFO,
            )
            embed.add_field(
                name="🟢 FOR", value=format_mentions(parts["for"], "*None*"), inline=True
            )
            embed.add_field(
                name="🔴 AGAINST",
                value=format_mentions(parts["against"], "*None*"),
                inline=True,
            )
            await interaction.response.send_message(embed=embed, ephemeral=True)
            return

        if self.action in ("next_round", "call_vote"):
            if not _can_manage_debate(interaction, debate):
                await interaction.response.send_message(
                    "Only the debate host or a moderator can advance rounds.",
                    ephemeral=True,
                )
                return
            settings = await bot.db.get_guild_settings(debate["guild_id"])
            voting_mins = settings["voting_minutes"]
            if self.action == "next_round":
                outcome, updated = await bot.db.advance_round(
                    self.debate_id, voting_minutes=voting_mins
                )
            else:
                updated = await bot.db.start_voting(
                    self.debate_id, voting_minutes=voting_mins
                )
                outcome = "voting" if updated else "invalid"

            if outcome == "invalid" or not updated:
                await interaction.response.send_message(
                    "Cannot advance — this debate is no longer active.", ephemeral=True
                )
                return

            parts = await bot.db.get_participants(self.debate_id)
            if outcome == "next_round":
                await interaction.response.send_message(
                    f"🔔 **Round {updated['current_round']} of {updated['max_rounds']}** has begun! "
                    f"Ends {discord_ts(updated['round_ends_at'], 'R')}."
                )
                if interaction.message:
                    try:
                        await interaction.message.edit(
                            embed=build_active_panel_embed(updated, parts),
                            view=build_active_panel_view(updated),
                        )
                    except discord.HTTPException:
                        pass
            else:
                counts = await bot.db.get_vote_counts(self.debate_id)
                await interaction.response.send_message(
                    embed=build_voting_embed(updated, parts, counts),
                    view=build_voting_view(updated),
                )
                vote_msg = await interaction.original_response()
                await bot.db.set_debate_messages(
                    self.debate_id, panel_message_id=vote_msg.id
                )
                if interaction.message:
                    try:
                        await interaction.message.edit(
                            embed=build_active_panel_embed(updated, parts),
                            view=build_active_panel_view(updated),
                        )
                    except discord.HTTPException:
                        pass
                await _sync_lobby_message(bot, updated, parts)
            return

        if self.action in ("vote_for", "vote_against"):
            side = "for" if self.action == "vote_for" else "against"
            ok, msg = await bot.db.cast_debate_vote(
                self.debate_id, interaction.user.id, side
            )
            if not ok:
                await interaction.response.send_message(msg, ephemeral=True)
                return
            parts = await bot.db.get_participants(self.debate_id)
            counts = await bot.db.get_vote_counts(self.debate_id)
            if interaction.message:
                try:
                    await interaction.message.edit(
                        embed=build_voting_embed(debate, parts, counts),
                        view=build_voting_view(debate),
                    )
                except discord.HTTPException:
                    pass
            await interaction.response.send_message(msg, ephemeral=True)
            return

        if self.action == "tally":
            counts = await bot.db.get_vote_counts(self.debate_id)
            total = counts["for"] + counts["against"]
            await interaction.response.send_message(
                f"📊 **Current Tally (Debate #{self.debate_id}):**\n"
                f"🟢 FOR: **{counts['for']}** ({pct(counts['for'], total)}%)\n"
                f"🔴 AGAINST: **{counts['against']}** ({pct(counts['against'], total)}%)",
                ephemeral=True,
            )
            return

        if self.action in ("close_vote", "end_debate"):
            if not _can_manage_debate(interaction, debate):
                await interaction.response.send_message(
                    "Only the debate host or a moderator can end this debate.",
                    ephemeral=True,
                )
                return
            finished, counts, deltas = await bot.db.finish_debate(self.debate_id)
            if not finished:
                await interaction.response.send_message(
                    "This debate is already finished.", ephemeral=True
                )
                return
            parts = await bot.db.get_participants(self.debate_id)
            await interaction.response.send_message(
                embed=build_results_embed(finished, parts, counts, deltas)
            )
            if interaction.message:
                try:
                    if self.action == "close_vote":
                        await interaction.message.edit(
                            embed=build_voting_embed(finished, parts, counts),
                            view=build_voting_view(finished),
                        )
                    else:
                        await interaction.message.edit(
                            embed=build_active_panel_embed(finished, parts),
                            view=build_active_panel_view(finished),
                        )
                except discord.HTTPException:
                    pass
            await _sync_lobby_message(bot, finished, parts)

    async def _refresh_lobby(
        self, interaction: discord.Interaction, bot: DebateBot, reply: str
    ) -> None:
        debate = await bot.db.get_debate(self.debate_id)
        if debate and interaction.message:
            parts = await bot.db.get_participants(self.debate_id)
            try:
                await interaction.message.edit(
                    embed=build_lobby_embed(debate, parts),
                    view=build_lobby_view(debate),
                )
            except discord.HTTPException:
                pass
        await interaction.response.send_message(reply, ephemeral=True)

    async def _handle_start(
        self,
        interaction: discord.Interaction,
        bot: DebateBot,
        debate: dict[str, Any],
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        parts = await bot.db.get_participants(self.debate_id)

        target_channel: discord.abc.Messageable | None = interaction.channel
        thread_id: int | None = None

        if isinstance(interaction.channel, discord.TextChannel) and interaction.message:
            try:
                thread = await interaction.message.create_thread(
                    name=f"Debate #{debate['id']}: {debate['topic'][:75]}",
                    auto_archive_duration=1440,
                )
                target_channel = thread
                thread_id = thread.id
                await bot.db.set_debate_messages(self.debate_id, thread_id=thread_id)
                debate = await bot.db.get_debate(self.debate_id) or debate
            except discord.HTTPException as exc:
                log.debug("Could not create thread for debate %s: %s", debate["id"], exc)

        if interaction.message:
            try:
                await interaction.message.edit(
                    embed=build_lobby_embed(debate, parts),
                    view=build_lobby_view(debate),
                )
            except discord.HTTPException:
                pass

        ping_mentions = " ".join(
            f"<@{uid}>" for uid in (parts["for"] + parts["against"])
        )
        if target_channel is not None:
            panel_msg = await target_channel.send(
                content=f"🔔 Debate #{debate['id']} has started! {ping_mentions}",
                embed=build_active_panel_embed(debate, parts),
                view=build_active_panel_view(debate),
            )
            await bot.db.set_debate_messages(
                self.debate_id, panel_message_id=panel_msg.id
            )

        arena_note = f" in <#{thread_id}>" if thread_id else ""
        await interaction.followup.send(
            f"Debate #{debate['id']} is now live{arena_note}!", ephemeral=True
        )


async def _sync_lobby_message(
    bot: DebateBot, debate: dict[str, Any], parts: dict[str, list[int]]
) -> None:
    if not debate.get("message_id"):
        return
    channel = bot.get_channel(debate["channel_id"])
    if channel is None:
        try:
            channel = await bot.fetch_channel(debate["channel_id"])
        except discord.HTTPException:
            return
    if not isinstance(channel, (discord.TextChannel, discord.Thread)):
        return
    try:
        msg = await channel.fetch_message(debate["message_id"])
        await msg.edit(embed=build_lobby_embed(debate, parts), view=build_lobby_view(debate))
    except discord.HTTPException:
        pass


class CreateDebateModal(discord.ui.Modal, title="Launch a New Debate"):
    """Interactive Modal when creating a debate without inline slash options."""

    topic = discord.ui.TextInput(
        label="Debate Topic / Motion",
        placeholder="e.g. Open-source AI models should remain unrestricted.",
        min_length=5,
        max_length=180,
    )
    mode = discord.ui.TextInput(
        label="Format (1v1, 2v2, or open)",
        default="1v1",
        max_length=10,
    )
    round_minutes = discord.ui.TextInput(
        label="Minutes per Round (1-30)",
        default="5",
        max_length=2,
    )
    rounds = discord.ui.TextInput(
        label="Number of Rounds (1-10)",
        default="3",
        max_length=2,
    )
    description = discord.ui.TextInput(
        label="Context / Rules (optional)",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=400,
    )

    def __init__(self, cog: DebateCog) -> None:
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction) -> None:
        fmt = self.mode.value.strip().lower()
        if fmt not in ("1v1", "2v2", "open"):
            await interaction.response.send_message(
                "Format must be `1v1`, `2v2`, or `open`.", ephemeral=True
            )
            return
        try:
            r_mins = int(self.round_minutes.value.strip())
            r_count = int(self.rounds.value.strip())
        except ValueError:
            await interaction.response.send_message(
                "Round minutes and round count must be numbers.", ephemeral=True
            )
            return
        if not (1 <= r_mins <= 30) or not (1 <= r_count <= 10):
            await interaction.response.send_message(
                "Use `1-30` minutes per round and `1-10` rounds.", ephemeral=True
            )
            return

        await self.cog.publish_debate_lobby(
            interaction=interaction,
            topic=self.topic.value.strip(),
            mode=fmt,
            round_minutes=r_mins,
            rounds=r_count,
            description=self.description.value.strip(),
        )


class DebateTopicsView(discord.ui.View):
    """Interactive topic generator with category filters and one-click debate launch."""

    def __init__(self, cog: DebateCog, author_id: int, category: str = "Tech & AI") -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.author_id = author_id
        self.category = category
        self.current_topic = random.choice(DEBATE_TOPICS[category])

    def build_embed(self) -> discord.Embed:
        return make_embed(
            title=f"💡 Debate Topic Generator — {self.category}",
            description=f"> **{self.current_topic}**",
            color=Colors.INFO,
            footer="Pick a category, shuffle, or click Launch Debate to open a lobby!",
        )

    async def _pick(self, interaction: discord.Interaction, category: str) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message(
                "Run `/debate topics` to spin your own topic picker.", ephemeral=True
            )
            return
        self.category = category
        choices = [t for t in DEBATE_TOPICS[category] if t != self.current_topic]
        self.current_topic = random.choice(choices or DEBATE_TOPICS[category])
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="Tech & AI", emoji="🤖", style=discord.ButtonStyle.secondary, row=0)
    async def tech_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._pick(i, "Tech & AI")

    @discord.ui.button(label="Philosophy", emoji="🧠", style=discord.ButtonStyle.secondary, row=0)
    async def phil_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._pick(i, "Philosophy")

    @discord.ui.button(label="Society", emoji="🌍", style=discord.ButtonStyle.secondary, row=0)
    async def soc_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._pick(i, "Society")

    @discord.ui.button(label="Wildcard", emoji="🃏", style=discord.ButtonStyle.secondary, row=0)
    async def wild_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._pick(i, "Wildcard")

    @discord.ui.button(label="Shuffle", emoji="🎲", style=discord.ButtonStyle.primary, row=1)
    async def shuffle_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._pick(i, self.category)

    @discord.ui.button(label="Launch This Debate", emoji="🚀", style=discord.ButtonStyle.success, row=1)
    async def launch_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        if i.user.id != self.author_id:
            await i.response.send_message(
                "Run `/debate topics` to launch a topic yourself.", ephemeral=True
            )
            return
        assert i.guild_id is not None
        settings = await self.cog.bot.db.get_guild_settings(i.guild_id)
        await self.cog.publish_debate_lobby(
            interaction=i,
            topic=self.current_topic,
            mode="1v1",
            round_minutes=settings["default_round_minutes"],
            rounds=settings["default_rounds"],
            description=f"Category: **{self.category}**",
        )


class DebateListView(discord.ui.View):
    """Interactive status filter buttons for /debate list."""

    def __init__(self, bot: DebateBot, guild_id: int, status: str | None = None) -> None:
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.status = status

    async def build_embed(self) -> discord.Embed:
        debates = await self.bot.db.list_debates(self.guild_id, status=self.status, limit=10)
        label = self.status.title() if self.status else "All Active"
        if not debates:
            return make_embed(
                title=f"📋 Debates ({label})",
                description="No debates match this filter right now. Start one with `/debate create`!",
                color=Colors.NEUTRAL,
            )
        lines = []
        for d in debates:
            jump = (
                f"https://discord.com/channels/{d['guild_id']}/{d['channel_id']}/{d['message_id']}"
                if d.get("message_id")
                else ""
            )
            link = f" • [Jump]({jump})" if jump else ""
            lines.append(
                f"**#{d['id']}** [{d['status'].upper()}] `{d['mode']}` — {d['topic']}{link}"
            )
        return make_embed(
            title=f"📋 Debates ({label})",
            description="\n\n".join(lines),
            color=Colors.PRIMARY,
            footer="Use the filter buttons below to switch views.",
        )

    async def _filter(self, interaction: discord.Interaction, status: str | None) -> None:
        self.status = status
        await interaction.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="All Active", style=discord.ButtonStyle.primary)
    async def all_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._filter(i, None)

    @discord.ui.button(label="Open", emoji="🟢", style=discord.ButtonStyle.secondary)
    async def open_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._filter(i, "open")

    @discord.ui.button(label="In Progress", emoji="🔥", style=discord.ButtonStyle.secondary)
    async def active_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._filter(i, "active")

    @discord.ui.button(label="Voting", emoji="🗳️", style=discord.ButtonStyle.secondary)
    async def voting_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._filter(i, "voting")


class LeaderboardView(discord.ui.View):
    """Sortable, paginated leaderboard view with buttons."""

    PER_PAGE = 10

    def __init__(self, bot: DebateBot, guild_id: int, sort_by: str = "elo") -> None:
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.sort_by = sort_by
        self.page = 0

    async def build_embed(self) -> discord.Embed:
        rows = await self.bot.db.get_leaderboard(self.guild_id, sort_by=self.sort_by)
        total_pages = max(1, (len(rows) + self.PER_PAGE - 1) // self.PER_PAGE)
        self.page = max(0, min(self.page, total_pages - 1))
        chunk = rows[self.page * self.PER_PAGE : (self.page + 1) * self.PER_PAGE]

        title_map = {
            "elo": "🏆 Debate Leaderboard — Top ELO",
            "wins": "🥇 Debate Leaderboard — Most Wins",
            "active": "🔥 Debate Leaderboard — Most Active",
        }
        if not chunk:
            return make_embed(
                title=title_map.get(self.sort_by, "🏆 Debate Leaderboard"),
                description="No recorded matches yet. Start a debate with `/debate create`!",
                color=Colors.NEUTRAL,
            )

        medals = {1: "🥇", 2: "🥈", 3: "🥉"}
        lines = []
        start_rank = self.page * self.PER_PAGE + 1
        for offset, r in enumerate(chunk):
            rank = start_rank + offset
            badge = medals.get(rank, f"`#{rank}`")
            lines.append(
                f"{badge} <@{r['user_id']}> — **{r['elo']} ELO** "
                f"(`{r['wins']}W-{r['losses']}L-{r['draws']}D` • {r['debates_joined']} joined)"
            )

        self.prev_btn.disabled = self.page == 0
        self.next_btn.disabled = self.page >= total_pages - 1
        return make_embed(
            title=title_map.get(self.sort_by, "🏆 Debate Leaderboard"),
            description="\n".join(lines),
            color=Colors.PRIMARY,
            footer=f"Page {self.page + 1}/{total_pages}",
        )

    @discord.ui.button(label="Top ELO", emoji="🏆", style=discord.ButtonStyle.primary, row=0)
    async def sort_elo(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.sort_by = "elo"
        self.page = 0
        await i.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Most Wins", emoji="🥇", style=discord.ButtonStyle.secondary, row=0)
    async def sort_wins(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.sort_by = "wins"
        self.page = 0
        await i.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Most Active", emoji="🔥", style=discord.ButtonStyle.secondary, row=0)
    async def sort_active(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.sort_by = "active"
        self.page = 0
        await i.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="◀ Prev", style=discord.ButtonStyle.secondary, row=1)
    async def prev_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.page = max(0, self.page - 1)
        await i.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary, row=1)
    async def next_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        self.page += 1
        await i.response.edit_message(embed=await self.build_embed(), view=self)


class ProfileView(discord.ui.View):
    """Interactive buttons on /debate profile."""

    def __init__(self, bot: DebateBot, guild_id: int, member: discord.Member) -> None:
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.member = member

    async def build_embed(self) -> discord.Embed:
        s = await self.bot.db.get_user_stats(self.guild_id, self.member.id)
        total = s["wins"] + s["losses"] + s["draws"]
        wr = round((s["wins"] / total) * 100) if total else 0
        embed = make_embed(
            title=f"⚖️ Debater Profile — {self.member.display_name}",
            description=(
                f"**ELO Rating:** `{s['elo']}`\n"
                f"**Record:** `{s['wins']}W - {s['losses']}L - {s['draws']}D` (`{wr}%` win rate)\n"
                f"**Debates Joined:** `{s['debates_joined']}`\n"
                f"**Audience Votes Cast:** `{s['votes_cast']}`"
            ),
            color=Colors.PRIMARY,
        )
        embed.set_thumbnail(url=self.member.display_avatar.url)
        return embed

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def refresh_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await i.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Server Leaderboard", emoji="🏆", style=discord.ButtonStyle.primary)
    async def lb_btn(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        view = LeaderboardView(self.bot, self.guild_id)
        await i.response.send_message(
            embed=await view.build_embed(), view=view, ephemeral=True
        )


class DebateSetupView(discord.ui.View):
    """Quick adjustment buttons for /debate setup."""

    def __init__(self, bot: DebateBot, guild_id: int, author_id: int) -> None:
        super().__init__(timeout=180)
        self.bot = bot
        self.guild_id = guild_id
        self.author_id = author_id

    async def build_embed(self) -> discord.Embed:
        s = await self.bot.db.get_guild_settings(self.guild_id)
        debate_ch = f"<#{s['debate_channel_id']}>" if s["debate_channel_id"] else "*Any channel*"
        mod_ch = f"<#{s['mod_log_channel_id']}>" if s["mod_log_channel_id"] else "*Not set*"
        return make_embed(
            title="⚙️ Debate Server Settings",
            description=(
                f"**Default Debate Channel:** {debate_ch}\n"
                f"**Mod Log Channel:** {mod_ch}\n"
                f"**Default Round Length:** `{s['default_round_minutes']}m`\n"
                f"**Default Rounds:** `{s['default_rounds']}`\n"
                f"**Voting Window:** `{s['voting_minutes']}m`"
            ),
            color=Colors.INFO,
            footer="Use the buttons below to tweak defaults or pass channels to /debate setup.",
        )

    async def _adjust(
        self, interaction: discord.Interaction, field: str, delta: int, lo: int, hi: int
    ) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Admin only.", ephemeral=True)
            return
        cur = await self.bot.db.get_guild_settings(self.guild_id)
        new_val = max(lo, min(hi, cur[field] + delta))
        await self.bot.db.update_guild_settings(self.guild_id, **{field: new_val})
        await interaction.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Round -1m", style=discord.ButtonStyle.secondary)
    async def r_minus(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._adjust(i, "default_round_minutes", -1, 1, 30)

    @discord.ui.button(label="Round +1m", style=discord.ButtonStyle.secondary)
    async def r_plus(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._adjust(i, "default_round_minutes", 1, 1, 30)

    @discord.ui.button(label="Vote -1m", style=discord.ButtonStyle.secondary)
    async def v_minus(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._adjust(i, "voting_minutes", -1, 1, 30)

    @discord.ui.button(label="Vote +1m", style=discord.ButtonStyle.secondary)
    async def v_plus(self, i: discord.Interaction, _: discord.ui.Button) -> None:
        await self._adjust(i, "voting_minutes", 1, 1, 30)


class DebateCog(
    commands.GroupCog, group_name="debate", description="Create, join, and vote on debates"
):
    """Slash commands and background timer loop for the Debate Bot."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.debate_timers_task.start()

    async def cog_unload(self) -> None:
        self.debate_timers_task.cancel()

    async def _resolve_arena_channel(
        self, debate: dict[str, Any]
    ) -> discord.TextChannel | discord.Thread | None:
        target_id = debate.get("thread_id") or debate["channel_id"]
        ch = self.bot.get_channel(target_id)
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(target_id)
            except discord.HTTPException:
                return None
        return ch if isinstance(ch, (discord.TextChannel, discord.Thread)) else None

    @tasks.loop(seconds=15)
    async def debate_timers_task(self) -> None:
        now = time.time()

        for debate in await self.bot.db.get_due_round_debates(now):
            settings = await self.bot.db.get_guild_settings(debate["guild_id"])
            outcome, updated = await self.bot.db.advance_round(
                debate["id"], voting_minutes=settings["voting_minutes"]
            )
            if not updated:
                continue
            parts = await self.bot.db.get_participants(debate["id"])
            arena = await self._resolve_arena_channel(updated)
            if arena is None:
                continue

            if updated.get("panel_message_id"):
                try:
                    panel_msg = await arena.fetch_message(updated["panel_message_id"])
                    await panel_msg.edit(
                        embed=build_active_panel_embed(updated, parts),
                        view=build_active_panel_view(updated),
                    )
                except discord.HTTPException:
                    pass

            if outcome == "next_round":
                await arena.send(
                    f"⏰ Time's up! **Round {updated['current_round']} of {updated['max_rounds']}** "
                    f"has begun — ends {discord_ts(updated['round_ends_at'], 'R')}."
                )
            elif outcome == "voting":
                counts = await self.bot.db.get_vote_counts(updated["id"])
                vote_msg = await arena.send(
                    content="⏰ Final round complete! Audience voting is now open.",
                    embed=build_voting_embed(updated, parts, counts),
                    view=build_voting_view(updated),
                )
                await self.bot.db.set_debate_messages(
                    updated["id"], panel_message_id=vote_msg.id
                )
                await _sync_lobby_message(self.bot, updated, parts)

        for debate in await self.bot.db.get_due_voting_debates(now):
            finished, counts, deltas = await self.bot.db.finish_debate(debate["id"])
            if not finished:
                continue
            parts = await self.bot.db.get_participants(finished["id"])
            arena = await self._resolve_arena_channel(finished)
            if arena is not None:
                if finished.get("panel_message_id"):
                    try:
                        vote_msg = await arena.fetch_message(finished["panel_message_id"])
                        await vote_msg.edit(
                            embed=build_voting_embed(finished, parts, counts),
                            view=build_voting_view(finished),
                        )
                    except discord.HTTPException:
                        pass
                await arena.send(
                    embed=build_results_embed(finished, parts, counts, deltas)
                )
            await _sync_lobby_message(self.bot, finished, parts)

    @debate_timers_task.before_loop
    async def before_debate_timers(self) -> None:
        await self.bot.wait_until_ready()

    async def publish_debate_lobby(
        self,
        interaction: discord.Interaction,
        topic: str,
        mode: str,
        round_minutes: int,
        rounds: int,
        description: str,
    ) -> None:
        assert interaction.guild_id is not None
        assert interaction.channel_id is not None

        settings = await self.bot.db.get_guild_settings(interaction.guild_id)
        target_channel = interaction.channel
        if settings.get("debate_channel_id") and interaction.guild:
            configured = interaction.guild.get_channel(settings["debate_channel_id"])
            if isinstance(configured, discord.TextChannel):
                target_channel = configured

        if not isinstance(target_channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "Debates must be created in a text channel or thread.", ephemeral=True
            )
            return

        debate = await self.bot.db.create_debate(
            guild_id=interaction.guild_id,
            channel_id=target_channel.id,
            topic=topic,
            creator_id=interaction.user.id,
            mode=mode,
            round_minutes=round_minutes,
            max_rounds=rounds,
            description=description,
        )
        parts = {"for": [], "against": []}
        embed = build_lobby_embed(debate, parts)
        view = build_lobby_view(debate)

        if target_channel.id == interaction.channel_id:
            await interaction.response.send_message(embed=embed, view=view)
            msg = await interaction.original_response()
        else:
            msg = await target_channel.send(embed=embed, view=view)
            await interaction.response.send_message(
                f"Debate #{debate['id']} lobby posted in {target_channel.mention}!",
                ephemeral=True,
            )
        await self.bot.db.set_debate_messages(debate["id"], message_id=msg.id)

    @app_commands.command(name="create", description="Create a new debate lobby (leave topic blank for a form)")
    @app_commands.describe(
        topic="Debate motion (leave blank to open an interactive form)",
        mode="Debater slots per side",
        round_minutes="Minutes per round (1-30)",
        rounds="Number of rounds (1-10)",
        description="Optional rules or context",
    )
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="1v1 Duel", value="1v1"),
            app_commands.Choice(name="2v2 Teams", value="2v2"),
            app_commands.Choice(name="Open Floor", value="open"),
        ]
    )
    @app_commands.guild_only()
    async def debate_create(
        self,
        interaction: discord.Interaction,
        topic: app_commands.Range[str, 5, 180] | None = None,
        mode: app_commands.Choice[str] | None = None,
        round_minutes: app_commands.Range[int, 1, 30] | None = None,
        rounds: app_commands.Range[int, 1, 10] | None = None,
        description: app_commands.Range[str, 1, 400] = "",
    ) -> None:
        if topic is None:
            await interaction.response.send_modal(CreateDebateModal(self))
            return

        assert interaction.guild_id is not None
        settings = await self.bot.db.get_guild_settings(interaction.guild_id)
        await self.publish_debate_lobby(
            interaction=interaction,
            topic=topic,
            mode=mode.value if mode else "1v1",
            round_minutes=round_minutes or settings["default_round_minutes"],
            rounds=rounds or settings["default_rounds"],
            description=description,
        )

    @app_commands.command(name="topics", description="Browse random debate topics and launch one with a button")
    @app_commands.guild_only()
    async def debate_topics(self, interaction: discord.Interaction) -> None:
        view = DebateTopicsView(self, interaction.user.id)
        await interaction.response.send_message(embed=view.build_embed(), view=view)

    @app_commands.command(name="list", description="List open, active, and voting debates with filter buttons")
    @app_commands.guild_only()
    async def debate_list(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        view = DebateListView(self.bot, interaction.guild_id)
        await interaction.response.send_message(embed=await view.build_embed(), view=view)

    @app_commands.command(name="profile", description="View a member's PNG debate profile card")
    @app_commands.describe(member="Member to inspect (defaults to you)")
    @app_commands.guild_only()
    async def debate_profile(
        self, interaction: discord.Interaction, member: discord.Member | None = None
    ) -> None:
        from cogs.rankings import ProfileCardView, build_profile_attachment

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

    @app_commands.command(name="leaderboard", description="View the server's PNG debate leaderboard")
    @app_commands.guild_only()
    async def debate_leaderboard(self, interaction: discord.Interaction) -> None:
        from cogs.rankings import ImageLeaderboardView

        assert interaction.guild is not None
        await interaction.response.defer()
        view = ImageLeaderboardView(self.bot, interaction.guild)
        file, embed = await view.render_payload()
        if file:
            await interaction.followup.send(file=file, view=view)
        else:
            await interaction.followup.send(embed=embed, view=view)

    @app_commands.command(name="setup", description="Configure debate channels and default timers")
    @app_commands.describe(
        debate_channel="Default channel for new debate lobbies",
        mod_log_channel="Channel where moderation actions are logged",
        default_round_minutes="Default minutes per round (1-30)",
        default_rounds="Default number of rounds (1-10)",
        voting_minutes="Default audience voting window in minutes (1-30)",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def debate_setup(
        self,
        interaction: discord.Interaction,
        debate_channel: discord.TextChannel | None = None,
        mod_log_channel: discord.TextChannel | None = None,
        default_round_minutes: app_commands.Range[int, 1, 30] | None = None,
        default_rounds: app_commands.Range[int, 1, 10] | None = None,
        voting_minutes: app_commands.Range[int, 1, 30] | None = None,
    ) -> None:
        assert interaction.guild_id is not None
        updates: dict[str, Any] = {}
        if debate_channel is not None:
            updates["debate_channel_id"] = debate_channel.id
        if mod_log_channel is not None:
            updates["mod_log_channel_id"] = mod_log_channel.id
        if default_round_minutes is not None:
            updates["default_round_minutes"] = default_round_minutes
        if default_rounds is not None:
            updates["default_rounds"] = default_rounds
        if voting_minutes is not None:
            updates["voting_minutes"] = voting_minutes

        if updates:
            await self.bot.db.update_guild_settings(interaction.guild_id, **updates)

        view = DebateSetupView(self.bot, interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(
            embed=await view.build_embed(), view=view, ephemeral=True
        )

    @app_commands.command(name="challenge", description="Challenge another member to a 1v1 debate")
    @app_commands.describe(opponent="Member to challenge", topic="Debate motion", category="Topic category")
    @app_commands.guild_only()
    async def debate_challenge(
        self, interaction: discord.Interaction, opponent: discord.Member, topic: str, category: str = "Open Topics"
    ) -> None:
        assert interaction.guild is not None
        if opponent.id == interaction.user.id or opponent.bot:
            await interaction.response.send_message("Choose a valid human opponent.", ephemeral=True)
            return
        settings = await self.bot.db.get_guild_settings(interaction.guild.id)
        debate = await self.bot.db.create_debate(
            guild_id=interaction.guild.id,
            channel_id=interaction.channel_id or 0,
            topic=topic,
            creator_id=interaction.user.id,
            mode="1v1",
            round_minutes=settings["default_round_minutes"],
            max_rounds=settings["default_rounds"],
            description=f"Challenge to {opponent.mention} • Category: {category}",
        )
        await self.bot.db.join_debate(debate["id"], interaction.user.id, "for")
        parts = await self.bot.db.get_participants(debate["id"])
        await interaction.response.send_message(
            content=f"⚔️ {opponent.mention}, {interaction.user.mention} challenges you! Click **Join AGAINST** or `/debate accept {debate['id']}`.",
            embed=build_lobby_embed(debate, parts),
            view=build_lobby_view(debate),
        )
        msg = await interaction.original_response()
        await self.bot.db.set_debate_messages(debate["id"], message_id=msg.id)

    @app_commands.command(name="open", description="Open a debate lobby in the matching topic forum")
    @app_commands.describe(topic="Debate motion", category="Topic category")
    @app_commands.guild_only()
    async def debate_open(
        self, interaction: discord.Interaction, topic: str, category: str = "Open Topics"
    ) -> None:
        from utils.resolvers import resolve_channel
        from utils.search_and_ai import resolve_topic_forum_name

        assert interaction.guild is not None
        forum_name = resolve_topic_forum_name(category, self.bot.config)
        forum = resolve_channel(interaction.guild, forum_name, self.bot.config)
        settings = await self.bot.db.get_guild_settings(interaction.guild.id)
        if isinstance(forum, discord.ForumChannel):
            debate = await self.bot.db.create_debate(
                guild_id=interaction.guild.id,
                channel_id=forum.id,
                topic=topic,
                creator_id=interaction.user.id,
                mode="1v1",
                round_minutes=settings["default_round_minutes"],
                max_rounds=settings["default_rounds"],
                description=f"Category: {category}",
            )
            parts = {"for": [], "against": []}
            th = await forum.create_thread(
                name=f"Debate #{debate['id']}: {topic[:75]}",
                embed=build_lobby_embed(debate, parts),
                view=build_lobby_view(debate),
            )
            await self.bot.db.set_debate_messages(debate["id"], thread_id=th.thread.id, message_id=th.message.id)
            await interaction.response.send_message(f"Opened debate in {th.thread.mention}!", ephemeral=True)
            return
        await self.publish_debate_lobby(
            interaction, topic, "1v1", settings["default_round_minutes"], settings["default_rounds"], f"Category: {category}"
        )

    @app_commands.command(name="accept", description="Accept a debate challenge by ID")
    @app_commands.guild_only()
    async def debate_accept(self, interaction: discord.Interaction, debate_id: int) -> None:
        ok, msg = await self.bot.db.join_debate(debate_id, interaction.user.id, "against")
        await interaction.response.send_message(msg, ephemeral=not ok)

    @app_commands.command(name="decline", description="Decline a debate challenge by ID")
    @app_commands.guild_only()
    async def debate_decline(self, interaction: discord.Interaction, debate_id: int) -> None:
        await interaction.response.send_message(f"Declined challenge for Debate #{debate_id}.", ephemeral=True)

    @app_commands.command(name="coinflip", description="Flip a coin to assign FOR / AGAINST sides")
    async def debate_coinflip(self, interaction: discord.Interaction) -> None:
        side = random.choice(("🟢 FOR (Heads)", "🔴 AGAINST (Tails)"))
        await interaction.response.send_message(f"🪙 Coin flip result: **{side}**!")

    @app_commands.command(name="info", description="Show details and status of a debate")
    @app_commands.guild_only()
    async def debate_info(self, interaction: discord.Interaction, debate_id: int) -> None:
        debate = await self.bot.db.get_debate(debate_id)
        if not debate:
            await interaction.response.send_message("Debate not found.", ephemeral=True)
            return
        parts = await self.bot.db.get_participants(debate_id)
        await interaction.response.send_message(embed=build_lobby_embed(debate, parts), ephemeral=True)

    @app_commands.command(name="cancel", description="Cancel an open or active debate (Host/Staff)")
    @app_commands.guild_only()
    async def debate_cancel(self, interaction: discord.Interaction, debate_id: int) -> None:
        debate = await self.bot.db.get_debate(debate_id)
        if not debate or not _can_manage_debate(interaction, debate):
            await interaction.response.send_message("Not found or unauthorized.", ephemeral=True)
            return
        await self.bot.db.cancel_debate(debate_id)
        await interaction.response.send_message(f"Cancelled Debate #{debate_id}.")

    @app_commands.command(name="forfeit", description="Forfeit an active debate")
    @app_commands.guild_only()
    async def debate_forfeit(self, interaction: discord.Interaction, debate_id: int) -> None:
        parts = await self.bot.db.get_participants(debate_id)
        if interaction.user.id in parts["for"]:
            winner = "against"
        elif interaction.user.id in parts["against"]:
            winner = "for"
        else:
            await interaction.response.send_message("You are not a participant in this debate.", ephemeral=True)
            return
        finished, counts, deltas = await self.bot.db.finish_debate(debate_id, forced_winner=winner)
        if not finished:
            await interaction.response.send_message("Could not forfeit debate.", ephemeral=True)
            return
        await interaction.response.send_message(embed=build_results_embed(finished, parts, counts, deltas))

    @app_commands.command(name="schedule", description="Schedule a future debate notice in #debate-schedule")
    @app_commands.guild_only()
    async def debate_schedule(
        self, interaction: discord.Interaction, topic: str, when_utc: str
    ) -> None:
        from utils.resolvers import resolve_channel

        assert interaction.guild is not None
        sched_ch = resolve_channel(interaction.guild, "debate-schedule", self.bot.config)
        embed = make_embed(
            title="🗓️ Scheduled Debate",
            description=f"**Motion:** {topic}\n**Time (UTC):** `{when_utc}`\n**Host:** {interaction.user.mention}",
            color=Colors.INFO,
        )
        if isinstance(sched_ch, discord.TextChannel):
            await sched_ch.send(embed=embed)
            await interaction.response.send_message(f"Scheduled in {sched_ch.mention}.", ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed)

    @app_commands.command(name="register", description="Register as available for upcoming structured debates")
    @app_commands.guild_only()
    async def debate_register(self, interaction: discord.Interaction, debate_id: int, side: str = "for") -> None:
        ok, msg = await self.bot.db.join_debate(debate_id, interaction.user.id, side.lower())
        await interaction.response.send_message(msg, ephemeral=True)

    @app_commands.command(name="rematch", description="Start a rematch from a finished debate")
    @app_commands.guild_only()
    async def debate_rematch(self, interaction: discord.Interaction, debate_id: int) -> None:
        old = await self.bot.db.get_debate(debate_id)
        if not old:
            await interaction.response.send_message("Original debate not found.", ephemeral=True)
            return
        await self.publish_debate_lobby(
            interaction,
            old["topic"],
            old["mode"],
            old["round_minutes"],
            old["max_rounds"],
            f"Rematch of Debate #{debate_id}",
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(DebateCog(bot))
