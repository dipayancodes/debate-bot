"""Report panel, general support panel, private ticket system, and DM-advertising report context menu."""

from __future__ import annotations

import asyncio
import io
import logging
import re
import time
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import Colors, make_embed
from utils.mod_actions import post_bot_log
from utils.resolvers import resolve_role, slugify_ticket_username
from utils.role_mutes import find_muted_category

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.tickets")


def _staff_roles(guild: discord.Guild, bot: DebateBot) -> list[discord.Role]:
    cfg = bot.config
    candidates = [
        resolve_role(guild, cfg.administrator_role_id, "Administrator"),
        resolve_role(guild, cfg.head_moderator_role_id, "Head Moderator"),
        resolve_role(guild, cfg.moderator_role_id, "Moderator"),
        # The guide tells members that the Support Team answers tickets, and
        # until now they could not open one.
        resolve_role(guild, cfg.role_ids.get("support-team"), "Support Team"),
    ]
    seen: set[int] = set()
    unique: list[discord.Role] = []
    for r in candidates:
        if r is not None and r.id not in seen:
            seen.add(r.id)
            unique.append(r)
    return unique


def _is_ticket_staff(member: discord.Member, bot: DebateBot) -> bool:
    if member.guild_permissions.administrator or member.guild_permissions.manage_messages:
        return True
    staff_ids = {r.id for r in _staff_roles(member.guild, bot)}
    return any(r.id in staff_ids for r in member.roles)


def build_report_panel_embed(bot: DebateBot) -> discord.Embed:
    return make_embed(
        title="🚨 Report a Member",
        description=(
            "If someone is breaking the server rules, harassing members, threatening safety, "
            "or advertising servers in DMs, click **Report a Member** below to open a private report ticket.\n\n"
            "**How it works:**\n"
            "• Clicking the button creates a **private channel** visible only to you and the Moderation Team.\n"
            "• All reports are reviewed fairly, carefully, and confidentially.\n"
            "• **Please note:** Submitting false, malicious, or abusive reports may result in moderation action."
        ),
        color=Colors.DANGER,
        footer=bot.config.embed_footer_text,
    )


def build_support_panel_embed(bot: DebateBot) -> discord.Embed:
    return make_embed(
        title="🎫 General Support & Help Desk",
        description=(
            "Need assistance from the staff team? Click **General Support** below to open a private support ticket.\n\n"
            "**What we can help with:**\n"
            "• Debate rules, formats, ranks, and tournament questions\n"
            "• Technical bot issues or channel/role problems\n"
            "• Moderation appeals and account inquiries\n"
            "• Server partnerships, events, and staff applications\n\n"
            "Only you and the Moderation Team can see your ticket, and we will reply as soon as possible."
        ),
        color=Colors.PRIMARY,
        footer=bot.config.embed_footer_text,
    )


def build_report_panel_view() -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(
        TicketOpenButton(
            "report",
            label="Report a Member",
            emoji="🚨",
            style=discord.ButtonStyle.danger,
        )
    )
    return view


def build_support_panel_view() -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(
        TicketOpenButton(
            "support",
            label="General Support",
            emoji="🎫",
            style=discord.ButtonStyle.primary,
        )
    )
    return view


def build_ticket_controls_view(
    channel_id: int, *, claimed: bool = False, closed: bool = False
) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(
        TicketControlButton(
            "claim",
            channel_id,
            label="Claimed" if claimed else "Claim",
            emoji="🙋",
            style=discord.ButtonStyle.primary,
            disabled=(claimed or closed),
        )
    )
    view.add_item(
        TicketControlButton(
            "close",
            channel_id,
            label="Close Ticket",
            emoji="🔒",
            style=discord.ButtonStyle.danger,
            disabled=closed,
        )
    )
    return view


class TicketOpenButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"ticket:open:(?P<kind>report|support)",
):
    """Persistent button to open a private Report or General Support ticket."""

    def __init__(
        self,
        kind: str,
        *,
        label: str | None = None,
        emoji: str | None = None,
        style: discord.ButtonStyle = discord.ButtonStyle.primary,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"ticket:open:{kind}",
            )
        )
        self.kind = kind

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> TicketOpenButton:
        return cls(
            kind=match.group("kind"),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await open_ticket_for_member(interaction, ticket_type=self.kind)


class TicketControlButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"ticket:ctrl:(?P<action>claim|close):(?P<channel_id>\d+)",
):
    """Persistent Claim and Close Ticket buttons inside ticket channels."""

    def __init__(
        self,
        action: str,
        channel_id: int,
        *,
        label: str | None = None,
        emoji: str | None = None,
        style: discord.ButtonStyle = discord.ButtonStyle.secondary,
        disabled: bool = False,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label,
                emoji=emoji,
                style=style,
                custom_id=f"ticket:ctrl:{action}:{channel_id}",
                disabled=disabled,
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
    ) -> TicketControlButton:
        return cls(
            action=match.group("action"),
            channel_id=int(match.group("channel_id")),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
            disabled=item.disabled,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        bot: DebateBot = interaction.client  # type: ignore[assignment]
        ticket = await bot.db.get_ticket_by_channel(self.channel_id)
        if not ticket:
            await interaction.response.send_message(
                "Ticket record not found.", ephemeral=True
            )
            return

        if self.action == "claim":
            if not _is_ticket_staff(interaction.user, bot):
                await interaction.response.send_message(
                    "Only Moderation Team staff can claim tickets.", ephemeral=True
                )
                return
            claimed = await bot.db.claim_ticket(self.channel_id, interaction.user.id)
            if not claimed:
                await interaction.response.send_message(
                    "This ticket has already been claimed.", ephemeral=True
                )
                return
            await interaction.response.defer()
            await interaction.edit_original_response(
                view=build_ticket_controls_view(self.channel_id, claimed=True)
            )
            await interaction.followup.send(
                f"🙋 This ticket is now being handled by {interaction.user.mention}."
            )
            return

        if self.action == "close":
            is_opener = interaction.user.id == ticket["opener_id"]
            if not is_opener and not _is_ticket_staff(interaction.user, bot):
                await interaction.response.send_message(
                    "Only the ticket opener or staff can close this ticket.",
                    ephemeral=True,
                )
                return
            confirm_view = CloseTicketConfirmView(bot, self.channel_id, interaction.user.id)
            await interaction.response.send_message(
                "Are you sure you want to close and delete this ticket?",
                view=confirm_view,
                ephemeral=True,
            )


class CloseTicketConfirmView(discord.ui.View):
    """Confirmation step before deleting a ticket channel."""

    def __init__(self, bot: DebateBot, channel_id: int, author_id: int) -> None:
        super().__init__(timeout=60)
        self.bot = bot
        self.channel_id = channel_id
        self.author_id = author_id

    @discord.ui.button(label="Confirm Close", emoji="✅", style=discord.ButtonStyle.danger)
    async def confirm_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Only the requester can confirm.", ephemeral=True)
            return
        await interaction.response.edit_message(
            content="🔒 Closing ticket in **5 seconds**...", view=None
        )
        await self.bot.db.close_ticket(self.channel_id)
        if isinstance(interaction.channel, discord.TextChannel):
            await save_ticket_copy(self.bot, interaction.channel, interaction.user)
            try:
                await interaction.channel.send(
                    f"🔒 Ticket closed by {interaction.user.mention}. Channel will be deleted in **5 seconds**."
                )
            except discord.HTTPException:
                pass
            await asyncio.sleep(5)
            try:
                await interaction.channel.delete(reason=f"Ticket closed by {interaction.user}")
            except discord.HTTPException as exc:
                await post_bot_log(
                    self.bot,
                    interaction.guild,
                    title="⚠️ Ticket Channel Delete Failed",
                    description=f"Could not delete ticket channel `{self.channel_id}`: {exc}",
                )

    @discord.ui.button(label="Cancel", emoji="✖️", style=discord.ButtonStyle.secondary)
    async def cancel_btn(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if interaction.user.id != self.author_id:
            return
        await interaction.response.edit_message(content="Ticket close cancelled.", view=None)


TRANSCRIPT_MESSAGES = 2000
EVIDENCE_FILES = 10
EVIDENCE_BYTES = 8 * 1024 * 1024
SAVE_TIMEOUT_SECONDS = 60


async def save_ticket_copy(
    bot: DebateBot, channel: discord.TextChannel, closed_by: discord.abc.User
) -> None:
    """Keep a copy of a ticket in ticket-logs before its channel is deleted.

    Closing always goes ahead. A ticket somebody wants closed must not stay
    open because its copy could not be made.
    """
    if bot.log_hub.channel_id(channel.guild, "ticket-logs") is None:
        return
    try:
        await asyncio.wait_for(_save_ticket_copy(bot, channel, closed_by), timeout=SAVE_TIMEOUT_SECONDS)
    except Exception:
        log.exception("Could not save a copy of ticket %s", channel.name)


async def _save_ticket_copy(
    bot: DebateBot, channel: discord.TextChannel, closed_by: discord.abc.User
) -> None:
    ticket: dict[str, Any] = await bot.db.get_ticket_by_channel(channel.id) or {}
    messages = [message async for message in channel.history(limit=TRANSCRIPT_MESSAGES, oldest_first=True)]
    lines: list[str] = []
    attachments: list[discord.Attachment] = []
    for message in messages:
        text = message.content or ""
        for embed in message.embeds:
            text += "".join(f"\n  | {part}" for part in (embed.title, embed.description) if part)
        lines.append(f"[{message.created_at:%Y-%m-%d %H:%M} UTC] {message.author} ({message.author.id}): {text}")
        for attachment in message.attachments:
            lines.append(f"  [file: {attachment.filename}]")
            attachments.append(attachment)

    opened = ticket.get("created_at")
    people = {message.author.id for message in messages if not message.author.bot}
    embed = discord.Embed(
        title=f"🔒 Ticket closed: {channel.name}",
        description="\n".join([
            f"**Opened by:** <@{ticket.get('opener_id', 0)}>",
            f"**Type:** {ticket.get('ticket_type', 'unknown')}",
            "**Handled by:** " + (f"<@{ticket['claimed_by']}>" if ticket.get("claimed_by") else "nobody claimed it"),
            f"**Closed by:** {closed_by.mention}",
            f"**Open for:** <t:{int(opened)}:f> to <t:{int(time.time())}:f>" if opened else "",
            f"**Messages:** {len(messages)} from {len(people)} people",
        ]).strip(),
        color=Colors.NEUTRAL, timestamp=discord.utils.utcnow(),
    )
    copy = discord.File(io.BytesIO("\n".join(lines).encode("utf-8")), filename=f"{channel.name}.txt")
    bot.log_hub.push(channel.guild, "ticket-logs", embed, files=[copy])

    # Discord deletes the screenshots together with the channel, and in a
    # report they are often the whole point, so they are copied across.
    kept: list[discord.File] = []
    for attachment in attachments[:EVIDENCE_FILES]:
        if attachment.size > EVIDENCE_BYTES:
            continue
        try:
            kept.append(await attachment.to_file())
        except discord.HTTPException:
            log.warning("Could not copy %s from ticket %s", attachment.filename, channel.name)
    missing = len(attachments) - len(kept)
    note = f" {missing} more could not be kept (too large or too many)." if missing else ""
    # One file per message keeps every upload inside Discord's size limit.
    for number, file in enumerate(kept, start=1):
        bot.log_hub.push(
            channel.guild, "ticket-logs",
            discord.Embed(
                description=f"📎 File {number} of {len(kept)} from **{channel.name}**.{note if number == 1 else ''}",
                color=Colors.NEUTRAL,
            ),
            files=[file],
        )


def _ticket_category(guild: discord.Guild, bot: DebateBot) -> discord.CategoryChannel | None:
    """The category a new ticket opens in: the one kept for tickets, or that of the ticket button.

    The server's old Reports category became the one for muted members, and a
    settings file from before that still names it. A ticket has no place there.
    """
    cfg = bot.config
    category = guild.get_channel(cfg.report_category_id) if cfg.report_category_id else None
    if isinstance(category, discord.CategoryChannel) and category != find_muted_category(guild, cfg):
        return category
    button = guild.get_channel(cfg.channel_ids.get("create-ticket") or 0)
    return button.category if button is not None else None


async def open_ticket_for_member(
    interaction: discord.Interaction,
    *,
    ticket_type: str,
    reported_user: discord.Member | discord.User | None = None,
) -> None:
    """Create a private report or support ticket."""
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        await interaction.response.send_message(
            "Tickets can only be opened inside a server.", ephemeral=True
        )
        return

    bot: DebateBot = interaction.client  # type: ignore[assignment]
    guild = interaction.guild
    opener = interaction.user

    await interaction.response.defer(ephemeral=True)

    # Enforce one open ticket per member per type
    existing = await bot.db.get_open_ticket(guild.id, opener.id, ticket_type)
    if existing:
        existing_ch = guild.get_channel(existing["channel_id"])
        if existing_ch is not None:
            await interaction.followup.send(
                f"You already have an open **{ticket_type}** ticket: {existing_ch.mention}",
                ephemeral=True,
            )
            return
        # Channel was manually deleted externally; close stale record cleanly
        await bot.db.close_ticket(existing["channel_id"])

    category = _ticket_category(guild, bot)
    staff = _staff_roles(guild, bot)
    overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            manage_channels=True,
            manage_messages=True,
            read_message_history=True,
            embed_links=True,
            attach_files=True,
        ),
        opener: discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            attach_files=True,
            embed_links=True,
        ),
    }
    for r in staff:
        overwrites[r] = discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            read_message_history=True,
            manage_messages=True,
            attach_files=True,
            embed_links=True,
        )

    channel_name = slugify_ticket_username(opener.name, ticket_type)
    try:
        ticket_channel = await guild.create_text_channel(
            name=channel_name,
            category=category,
            overwrites=overwrites,
            reason=f"{ticket_type.title()} ticket opened by {opener}",
        )
    except discord.HTTPException as exc:
        await post_bot_log(
            bot,
            guild,
            title="❌ Ticket Creation Failed",
            description=f"Failed to create `{ticket_type}` ticket for {opener.mention}: {exc}",
        )
        await interaction.followup.send(
            "Sorry, I could not create a ticket channel right now. Please contact a moderator.",
            ephemeral=True,
        )
        return

    await bot.db.create_ticket(
        guild_id=guild.id,
        channel_id=ticket_channel.id,
        opener_id=opener.id,
        ticket_type=ticket_type,
        reported_user_id=reported_user.id if reported_user else None,
    )
    about = f"\n**About:** {reported_user.mention}" if reported_user else ""
    bot.log_hub.push(guild, "ticket-logs", discord.Embed(
        title=f"🎫 Ticket opened: {ticket_channel.name}",
        description=f"**Opened by:** {opener.mention}\n**Type:** {ticket_type}\n"
                    f"**Channel:** {ticket_channel.mention}{about}",
        color=Colors.INFO, timestamp=discord.utils.utcnow(),
    ))

    # Only said when it is true: copies start once ticket-logs exists.
    kept = bot.log_hub.channel_id(guild, "ticket-logs") is not None
    copy_notice = "\n\nThe team keeps a copy of this ticket after it is closed." if kept else ""

    staff_mentions = " ".join(r.mention for r in staff)
    ping_line = f"{opener.mention} {staff_mentions}".strip()

    if ticket_type == "report":
        prefill = (
            f"\n\n**Pre-filled Reported Member:** {reported_user.mention} (`{reported_user.id}`)"
            if reported_user
            else ""
        )
        embed = make_embed(
            title="🚨 Member Report Ticket",
            description=(
                f"Thank you for reaching out, {opener.mention}. The Moderation Team will review your report shortly.\n\n"
                "**Please provide as many of the following details as possible:**\n"
                "1. **Who you are reporting** (username, mention, or Discord user ID)\n"
                "2. **What happened** (clear summary of the rule violation)\n"
                "3. **Where & roughly when** (channel, voice room, debate thread, or timestamp)\n"
                "4. **Evidence** (screenshots, message links, or recordings)\n\n"
                "📩 **Reporting DM Advertising / Server Promotion?**\n"
                "This ticket is also the right place to report unsolicited server invites sent in DMs — "
                "please attach screenshots clearly showing **the sender** and **the message**.\n\n"
                "⚠️ *Please do not share anyone else's private personal information or discuss this report publicly.*"
                f"{copy_notice}"
                f"{prefill}"
            ),
            color=Colors.DANGER,
            footer=bot.config.embed_footer_text,
        )
    else:
        embed = make_embed(
            title="🎫 General Support Ticket",
            description=(
                f"Welcome, {opener.mention}! Thanks for contacting the **Debate** support team.\n\n"
                "**How can we help?** Examples include:\n"
                "• Debate rules, formats, rankings, or tournament questions\n"
                "• Technical issues with channels, roles, or bot commands\n"
                "• Moderation appeals or server partnership inquiries\n\n"
                "Please describe your request in detail (and attach any helpful links or screenshots) — "
                "a staff member will reply as soon as possible."
                f"{copy_notice}"
            ),
            color=Colors.PRIMARY,
            footer=bot.config.embed_footer_text,
        )

    allowed = discord.AllowedMentions(users=[opener], roles=staff)
    await ticket_channel.send(
        content=ping_line,
        embed=embed,
        view=build_ticket_controls_view(ticket_channel.id),
        allowed_mentions=allowed,
    )

    await interaction.followup.send(
        f"Your private **{ticket_type}** ticket is ready: {ticket_channel.mention}",
        ephemeral=True,
    )


class TicketsCog(commands.Cog):
    """Administrator panel commands, context menu, and ticket lifecycle tracking."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self.dm_report_ctx = app_commands.ContextMenu(
            name="Report DM Advertising",
            callback=self.report_dm_advertising,
        )
        self.bot.tree.add_command(self.dm_report_ctx)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.dm_report_ctx.name, type=self.dm_report_ctx.type)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        await self.bot.db.close_ticket(channel.id)

    @app_commands.command(name="reportpanel", description="Post the Member Report ticket panel in this channel")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def reportpanel_cmd(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message("Use this in a text channel.", ephemeral=True)
            return
        await interaction.channel.send(
            embed=build_report_panel_embed(self.bot),
            view=build_report_panel_view(),
        )
        await interaction.response.send_message("Report panel posted.", ephemeral=True)

    @app_commands.command(name="supportpanel", description="Post the General Support ticket panel in this channel")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def supportpanel_cmd(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message("Use this in a text channel.", ephemeral=True)
            return
        await interaction.channel.send(
            embed=build_support_panel_embed(self.bot),
            view=build_support_panel_view(),
        )
        await interaction.response.send_message("Support panel posted.", ephemeral=True)

    @app_commands.guild_only()
    async def report_dm_advertising(
        self, interaction: discord.Interaction, member: discord.Member
    ) -> None:
        await open_ticket_for_member(
            interaction, ticket_type="report", reported_user=member
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(TicketsCog(bot))
