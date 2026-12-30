"""Home Turf: voice rooms with their own hosts, and how to become one.

Applying
    The panels in host-applications have one button per room. A button opens a
    five-question form, and the answers go into a private thread that only the
    reviewers can see. From there they let the applicant in to talk, accept
    them, or say no.

Hosting
    A host's powers come from permissions on their own room, set by
    /automate. Discord applies a voice mute to the whole server, though, so
    this cog remembers which mutes came from a host and lifts them when the
    member moves on.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands

from utils.automation import Blocked, Context, Plan, Step, undoes
from utils.embeds import Colors, discord_ts
from utils.invite_tracking import describe_source
from utils.registry import HOST_APPLICATIONS, registered_id

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.home_turf")

REVIEWERS = ("community-manager", "head-moderator")
MAX_OPEN = 2
WAIT_AFTER_NO_SECONDS = 7 * 86400
ANSWER_LIMIT = 900

QUESTIONS: tuple[tuple[str, str], ...] = (
    ("Why do you want to host this room?", "A few sentences are enough."),
    ("What do you know about this subject?", "Study, work, reading or a long interest all count."),
    ("Have you moderated or debated before?", "Say where. It is fine if you have not."),
    ("Which days and times are you active?", "Include your time zone, for example: weekdays 6-10 PM IST."),
    ("What if a debate turns into insults?", "Tell us what you would do, step by step."),
)
PANELS = (("host-panel-subjects", "subjects"), ("host-panel-viewpoints", "viewpoints"))


def _running(interaction: discord.Interaction) -> HomeTurfCog | None:
    """The loaded cog, by name. The library loads a cog file as a fresh copy,
    so isinstance against this module's class would always say no."""
    return interaction.client.get_cog("HomeTurfCog")  # type: ignore[attr-defined, return-value]


def split_name(name: str) -> tuple[str | None, str]:
    """``"🌊┊The Deep End"`` becomes ``("🌊", "The Deep End")``."""
    emoji, separator, label = name.partition("┊")
    return (emoji.strip() or None, label.strip()) if separator else (None, name.strip())


@dataclass(frozen=True, slots=True)
class Room:
    channel_id: int
    role_id: int
    name: str

    @property
    def label(self) -> str:
        return split_name(self.name)[1]


def find_room(bot: DebateBot, guild: discord.Guild, channel_id: int) -> Room | None:
    role_id = bot.config.home_turf_rooms.get(channel_id)
    channel = guild.get_channel(channel_id)
    if role_id is None or channel is None or guild.get_role(role_id) is None:
        return None
    return Room(channel_id, role_id, channel.name)


def is_reviewer(member: discord.Member | discord.User, bot: DebateBot) -> bool:
    if not isinstance(member, discord.Member):
        return False
    wanted = {bot.config.role_ids.get(key) for key in REVIEWERS}
    return member.guild_permissions.administrator or any(role.id in wanted for role in member.roles)


# ---------------------------------------------------------------------------
# The panels
# ---------------------------------------------------------------------------


def panel(
    bot: DebateBot, kind: str, names: dict[int, str]
) -> tuple[discord.Embed, discord.ui.View]:
    """One panel: its text and a button for every room."""
    rooms = (
        bot.config.home_turf_subject_rooms if kind == "subjects" else bot.config.home_turf_viewpoint_rooms
    )
    if kind == "subjects":
        ticket = bot.config.channel_ids.get("create-ticket")
        embed = discord.Embed(
            title="🏠 Host a Home Turf room",
            description=(
                "Home Turf is a set of voice rooms, each about one subject. A Room Host keeps the talk "
                "going and keeps it friendly.\n\n"
                "**In their own room, a host can**\n"
                "• mute people, or remove them from the room\n"
                "• delete messages in the room's chat\n"
                "• set the room's status\n\n"
                "**How to apply**\n"
                "1. Press the button for the room you want.\n"
                "2. Answer five short questions.\n"
                "3. The team reads your answers. They may open a private chat with you here.\n\n"
                "You can have two applications open at a time. If the answer is no, you can apply for that "
                "room again after 7 days."
                + (f"\n\nWant to join the staff team instead? Open a ticket in <#{ticket}>." if ticket else "")
            ),
            color=Colors.PRIMARY,
        )
        embed.set_footer(text="Subjects")
    else:
        embed = discord.Embed(
            title="🏠 Host a faith or viewpoint room",
            description=(
                "These rooms are for explaining a belief or a point of view, and for asking about it.\n"
                "Hosts know their subject well and stay kind to people who disagree."
            ),
            color=Colors.PRIMARY,
        )
        embed.set_footer(text="Faith and viewpoints")
    view = discord.ui.View(timeout=None)
    for channel_id, _role_id in rooms:
        if channel_id in names:
            view.add_item(HostApplyButton(channel_id, names[channel_id]))
    return embed, view


class HostApplyButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"hostapp:apply:(?P<room_id>\d+)"
):
    def __init__(self, room_id: int, name: str | None = None) -> None:
        emoji, label = split_name(name) if name else (None, "Apply")
        super().__init__(discord.ui.Button(
            label=label[:80], emoji=emoji, style=discord.ButtonStyle.secondary,
            custom_id=f"hostapp:apply:{room_id}",
        ))
        self.room_id = room_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ) -> HostApplyButton:
        return cls(int(match["room_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = _running(interaction)
        if cog is not None:
            await cog.start_application(interaction, self.room_id)


class HostApplicationForm(discord.ui.Modal):
    def __init__(self, cog: HomeTurfCog, room: Room) -> None:
        super().__init__(title=f"Host {room.label}"[:45])
        self.cog, self.room = cog, room
        self.inputs: list[discord.ui.TextInput] = []
        for question, hint in QUESTIONS:
            box = discord.ui.TextInput(
                style=discord.TextStyle.paragraph, min_length=2, max_length=ANSWER_LIMIT, required=True
            )
            self.inputs.append(box)
            self.add_item(discord.ui.Label(text=question, description=hint, component=box))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.submit(interaction, self.room.channel_id, [box.value for box in self.inputs])

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.exception("A Room Host application could not be sent", exc_info=error)
        text = "Something went wrong and your application was not sent. Please try again."
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)


# ---------------------------------------------------------------------------
# Reviewing
# ---------------------------------------------------------------------------


def review_view(application_id: int, *, allowed: bool = False) -> discord.ui.View:
    view = discord.ui.View(timeout=None)
    view.add_item(HostReviewButton("allow", application_id, disabled=allowed))
    view.add_item(HostReviewButton("accept", application_id))
    view.add_item(HostReviewButton("reject", application_id))
    return view


class HostReviewButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"hostapp:(?P<action>allow|accept|reject):(?P<application_id>\d+)",
):
    LOOKS = {
        "allow": ("Allow into this chat", "💬", discord.ButtonStyle.primary),
        "accept": ("Accept", "✅", discord.ButtonStyle.success),
        "reject": ("Reject", "✖️", discord.ButtonStyle.danger),
    }

    def __init__(self, action: str, application_id: int, *, disabled: bool = False) -> None:
        label, emoji, style = self.LOOKS[action]
        super().__init__(discord.ui.Button(
            label="In this chat" if disabled else label, emoji=emoji, style=style, disabled=disabled,
            custom_id=f"hostapp:{action}:{application_id}",
        ))
        self.action, self.application_id = action, application_id

    @classmethod
    async def from_custom_id(
        cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]
    ) -> HostReviewButton:
        return cls(match["action"], int(match["application_id"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = _running(interaction)
        if cog is not None:
            await cog.review(interaction, self.action, self.application_id)


class RejectForm(discord.ui.Modal, title="Reject this application"):
    def __init__(self, cog: HomeTurfCog, application_id: int) -> None:
        super().__init__()
        self.cog, self.application_id = cog, application_id
        self.note = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, required=False, max_length=500,
        )
        self.add_item(discord.ui.Label(
            text="A note for them (optional)",
            description="They get a polite message either way. Anything you write here is added to it.",
            component=self.note,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await self.cog.reject(interaction, self.application_id, self.note.value.strip())


class ConfirmAcceptView(discord.ui.View):
    def __init__(self, cog: HomeTurfCog, application_id: int, reviewer_id: int) -> None:
        super().__init__(timeout=120)
        self.cog, self.application_id, self.reviewer_id = cog, application_id, reviewer_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.reviewer_id

    @discord.ui.button(label="Yes, make them a host", style=discord.ButtonStyle.success)
    async def yes(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        self.stop()
        await self.cog.accept(interaction, self.application_id)

    @discord.ui.button(label="Not yet", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, _button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="Nothing was changed.", view=None)


class HomeTurfCog(commands.Cog):
    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self._host_mutes: dict[tuple[int, int], int] = {}  # (server, member) -> room
        self._panel_refresh: asyncio.Task[None] | None = None

    async def cog_load(self) -> None:
        if self.bot.config.guild_id:
            for row in await self.bot.db.list_host_mutes(self.bot.config.guild_id):
                self._host_mutes[(int(row["guild_id"]), int(row["user_id"]))] = int(row["room_id"])

    async def cog_unload(self) -> None:
        if self._panel_refresh is not None:
            self._panel_refresh.cancel()

    # ------------------------------------------------------------------
    # Applying
    # ------------------------------------------------------------------

    async def why_not(self, member: discord.Member, room: Room | None) -> str | None:
        """Why this member cannot apply for this room right now, if they can't."""
        if room is None:
            return "This room is not open for applications right now."
        roles = {role.id for role in member.roles}
        if room.role_id in roles:
            return f"You already host **{room.label}**."
        restricted = {self.bot.config.role_ids.get(key) for key in ("muted", "restricted-access")}
        if roles & restricted or member.is_timed_out():
            return "You can't apply while you are muted or restricted."
        applications = await self.bot.db.list_host_applications(member.guild.id, member.id)
        waiting = [item for item in applications if item["status"] == "open"]
        if any(item["room_id"] == room.channel_id for item in waiting):
            return f"You already applied for **{room.label}**. The team will get back to you."
        if len(waiting) >= MAX_OPEN:
            return "You already have two applications open. Wait for an answer to one of them first."
        for item in applications:
            if item["room_id"] == room.channel_id and item["status"] == "rejected":
                again = float(item["decided_at"]) + WAIT_AFTER_NO_SECONDS
                if again > time.time():
                    return f"You can apply for **{room.label}** again {discord_ts(again)}."
        return None

    async def start_application(self, interaction: discord.Interaction, room_id: int) -> None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return
        room = find_room(self.bot, interaction.guild, room_id)
        reason = await self.why_not(interaction.user, room)
        if reason is not None or room is None:
            await interaction.response.send_message(reason, ephemeral=True)
            return
        await interaction.response.send_modal(HostApplicationForm(self, room))

    async def submit(self, interaction: discord.Interaction, room_id: int, answers: list[str]) -> None:
        guild, member = interaction.guild, interaction.user
        if guild is None or not isinstance(member, discord.Member):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        # Checked again: the form can stay open for a long time.
        room = find_room(self.bot, guild, room_id)
        reason = await self.why_not(member, room)
        channel = self.bot.registry.channel(guild, HOST_APPLICATIONS)
        if reason is None and not isinstance(channel, discord.TextChannel):
            reason = "Applications are closed right now."
        if reason is not None or room is None:
            await interaction.followup.send(reason, ephemeral=True)
            return
        assert isinstance(channel, discord.TextChannel)

        application_id = await self.bot.db.create_host_application(
            guild_id=guild.id, user_id=member.id, room_id=room.channel_id, role_id=room.role_id,
            answers=answers,
        )
        if application_id is None:
            await interaction.followup.send(
                f"You already applied for **{room.label}**. The team will get back to you.", ephemeral=True
            )
            return
        thread: discord.Thread | None = None
        try:
            thread = await channel.create_thread(
                name=f"{room.label} - {member.name}"[:100], type=discord.ChannelType.private_thread,
                invitable=False, auto_archive_duration=10080,
                reason=f"Room Host application by {member}",
            )
            message = await thread.send(
                content=self._reviewer_ping(guild),
                embed=await self._application_embed(member, room, answers),
                view=review_view(application_id),
                allowed_mentions=discord.AllowedMentions(everyone=False, users=True, roles=True),
            )
        except discord.HTTPException:
            # Without its thread nobody would ever see it, so do not let it
            # sit there blocking a second try.
            await self.bot.db.delete_host_application(application_id)
            log.exception("Could not open a Room Host application thread")
            if thread is not None:
                try:
                    await thread.delete(reason="The application could not be posted")
                except discord.HTTPException:
                    pass
            await interaction.followup.send(
                "Something went wrong and your application was not sent. Please try again later.", ephemeral=True
            )
            return
        await self.bot.db.update_host_application(
            application_id, thread_id=thread.id, message_id=message.id
        )
        await interaction.followup.send(
            f"Your application for **{room.label}** was sent. The team will message you, so keep your DMs open.",
            ephemeral=True,
        )

    def _reviewer_ping(self, guild: discord.Guild) -> str:
        roles = [guild.get_role(self.bot.config.role_ids.get(key) or 0) for key in REVIEWERS]
        filled = [role.mention for role in roles if role is not None and role.members]
        return " ".join(filled) or f"<@{guild.owner_id}>"

    async def _application_embed(
        self, member: discord.Member, room: Room, answers: list[str]
    ) -> discord.Embed:
        guild = member.guild
        warnings = await self.bot.db.get_warnings(guild.id, member.id)
        active = sum(1 for warning in warnings if warning.get("active"))
        visits = await self.bot.db.get_member_joins(guild.id, member.id)
        hosted = [
            hosted_room.label for room_id, role_id in self.bot.config.home_turf_rooms.items()
            if member.get_role(role_id) and (hosted_room := find_room(self.bot, guild, room_id))
        ]
        joined = discord_ts(member.joined_at.timestamp(), "D") if member.joined_at else "unknown"
        embed = discord.Embed(
            title=f"{room.name}",
            description=(
                f"**{member.mention}** wants to host this room.\n\n"
                f"**Joined:** {joined}\n"
                f"**Account made:** {discord_ts(member.created_at.timestamp(), 'D')}\n"
                f"**Invited by:** {describe_source(visits[0] if visits else None)}\n"
                f"**Warnings:** {len(warnings)} in total, {active} active\n"
                f"**Already hosts:** {', '.join(hosted) or 'no room'}"
            ),
            color=Colors.INFO, timestamp=discord.utils.utcnow(),
        )
        embed.set_author(name=str(member), icon_url=member.display_avatar.url)
        for number, ((question, _hint), answer) in enumerate(zip(QUESTIONS, answers), start=1):
            embed.add_field(name=f"{number}. {question}", value=answer[:1024] or "(empty)", inline=False)
        embed.set_footer(text=f"ID {member.id} · Only reviewers can see this until you press Allow")
        return embed

    # ------------------------------------------------------------------
    # Deciding
    # ------------------------------------------------------------------

    async def _open_application(
        self, interaction: discord.Interaction, application_id: int
    ) -> dict[str, Any] | None:
        """The application, if this person may decide it. Answers them if not."""
        application = await self.bot.db.get_host_application(application_id)
        problem = None
        if application is None or application["status"] != "open":
            problem = "This application was already decided."
        elif not is_reviewer(interaction.user, self.bot):
            problem = "Only admins, the Community Manager and the Head Moderator can decide this."
        elif interaction.user.id == application["user_id"] and (
            interaction.guild is None or interaction.user.id != interaction.guild.owner_id
        ):
            problem = "Somebody else has to decide your own application."
        if problem is None:
            return application
        if interaction.response.is_done():
            await interaction.followup.send(problem, ephemeral=True)
        else:
            await interaction.response.send_message(problem, ephemeral=True)
        return None

    async def review(self, interaction: discord.Interaction, action: str, application_id: int) -> None:
        application = await self._open_application(interaction, application_id)
        if application is None or interaction.guild is None:
            return
        if action == "reject":
            await interaction.response.send_modal(RejectForm(self, application_id))
            return
        if action == "accept":
            await interaction.response.send_message(
                f"Make <@{application['user_id']}> the host of <#{application['room_id']}>? They get the "
                f"<@&{application['role_id']}> role and a message.",
                view=ConfirmAcceptView(self, application_id, interaction.user.id), ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        await self._allow(interaction, application)

    async def _allow(self, interaction: discord.Interaction, application: dict[str, Any]) -> None:
        guild = interaction.guild
        assert guild is not None
        member = guild.get_member(application["user_id"])
        if member is None or not isinstance(interaction.channel, discord.Thread):
            await interaction.response.send_message("They are not on the server any more.", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            await interaction.channel.add_user(member)
        except discord.HTTPException as exc:
            await interaction.followup.send(f"I could not add them: {exc.text or exc.status}", ephemeral=True)
            return
        await self.bot.db.update_host_application(application["id"], allowed=1)
        await interaction.edit_original_response(view=review_view(application["id"], allowed=True))
        await interaction.channel.send(
            f"{member.mention}, thank you for applying. The team would like to talk with you here first.",
            allowed_mentions=discord.AllowedMentions(users=[member]),
        )

    async def accept(self, interaction: discord.Interaction, application_id: int) -> None:
        guild = interaction.guild
        application = await self._open_application(interaction, application_id)
        if application is None or guild is None:
            return
        await interaction.response.defer()

        async def say(text: str) -> None:
            await interaction.edit_original_response(content=text, view=None)

        member = guild.get_member(application["user_id"])
        role = guild.get_role(application["role_id"])
        if member is None:
            await say("They are not on the server any more.")
            return
        if role is None or guild.me is None or role >= guild.me.top_role:
            await say("I can't give out that role. Check that it still exists and is below mine.")
            return
        # Claimed first, so two reviewers pressing at once cannot both decide.
        if not await self.bot.db.decide_host_application(application_id, "accepted", interaction.user.id):
            await say("This application was already decided.")
            return
        try:
            await member.add_roles(role, reason=f"Room Host application accepted by {interaction.user}")
        except discord.HTTPException as exc:
            await self.bot.db.reopen_host_application(application_id)
            await say(f"I could not give them the role: {exc.text or exc.status}")
            return
        room = find_room(self.bot, guild, application["room_id"])
        lines = [
            f"Good news! You are now the Room Host of **{room.label if room else 'your room'}** in "
            f"**{guild.name}**: <#{application['room_id']}>",
            "",
            "In your room you can mute people, remove them, delete messages in its chat, and set its status. "
            "A mute you give ends when that person leaves your room.",
        ]
        if guild.mfa_level == discord.MFALevel.require_2fa:
            lines.append("To delete messages you need two-factor authentication on your Discord account.")
        delivered = await self._message(member, "\n".join(lines))
        await say(f"Done. {member.mention} hosts the room now.")
        await self._close(interaction, application, "✅ Accepted", Colors.SUCCESS, delivered)

    async def reject(self, interaction: discord.Interaction, application_id: int, note: str) -> None:
        guild = interaction.guild
        application = await self._open_application(interaction, application_id)
        if application is None or guild is None:
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        if not await self.bot.db.decide_host_application(application_id, "rejected", interaction.user.id):
            await interaction.followup.send("This application was already decided.", ephemeral=True)
            return
        room = find_room(self.bot, guild, application["room_id"])
        again = time.time() + WAIT_AFTER_NO_SECONDS
        text = (
            f"Thank you for applying to host **{room.label if room else 'a room'}** in **{guild.name}**. "
            "The team read your answers and decided not to go ahead this time.\n\n"
            + (f"**From the team:** {note}\n\n" if note else "")
            + f"You can apply for this room again {discord_ts(again)}, and you are welcome in it at any time."
        )
        member = guild.get_member(application["user_id"])
        delivered = await self._message(member, text) if member is not None else True
        await interaction.followup.send("Rejected. They got a polite message.", ephemeral=True)
        await self._close(interaction, application, "✖️ Rejected", Colors.DANGER, delivered, note)

    @staticmethod
    async def _message(member: discord.Member, text: str) -> bool:
        try:
            await member.send(text)
        except discord.HTTPException:
            return False
        return True

    async def _close(
        self, interaction: discord.Interaction, application: dict[str, Any], verdict: str,
        color: discord.Color, delivered: bool, note: str = "",
    ) -> None:
        """Mark the application as decided and put its thread away."""
        thread = interaction.channel
        if not isinstance(thread, discord.Thread):
            return
        # With the applicant in the thread this is read by them as well, so it
        # says no more than their own message did.
        lines = [f"{verdict} by {interaction.user.mention}."]
        if note:
            lines.append(f"> {note}")
        if not delivered:
            lines.append("I could not message them, because their DMs are closed. Please tell them yourself.")
        try:
            if application["message_id"]:
                original = await thread.fetch_message(application["message_id"])
                embed = original.embeds[0].copy() if original.embeds else discord.Embed()
                embed.title = f"{verdict}: {embed.title or ''}"[:256]
                embed.color = color
                await original.edit(embed=embed, view=None)
            await thread.send("\n".join(lines), allowed_mentions=discord.AllowedMentions.none())
            await thread.edit(archived=True, locked=True, reason=f"Application decided by {interaction.user}")
        except discord.HTTPException:
            log.warning("Could not tidy up application thread %s", thread.id, exc_info=True)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        """An applicant who leaves withdraws whatever they had open."""
        for item in await self.bot.db.list_host_applications(member.guild.id, member.id):
            if item["status"] != "open":
                continue
            if not await self.bot.db.decide_host_application(item["id"], "withdrawn", None):
                continue
            thread = member.guild.get_thread(item["thread_id"] or 0)
            if thread is None:
                continue
            try:
                await thread.send("They left the server, so this application is closed.")
                await thread.edit(archived=True, locked=True, reason="The applicant left the server")
            except discord.HTTPException:
                log.warning("Could not close application thread %s", thread.id)

    # ------------------------------------------------------------------
    # Room names on the buttons
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_guild_channel_update(
        self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel
    ) -> None:
        """Keep the buttons in step when the owner renames a room."""
        if before.name == after.name or after.id not in self.bot.config.home_turf_rooms:
            return
        if registered_id(self.bot, after.guild.id, PANELS[0][0]) is None:
            return
        if self._panel_refresh is None or self._panel_refresh.done():
            self._panel_refresh = asyncio.create_task(self._refresh_panels(after.guild))

    async def _refresh_panels(self, guild: discord.Guild) -> None:
        await asyncio.sleep(10)  # several rooms are often renamed in a row
        channel_id = registered_id(self.bot, guild.id, HOST_APPLICATIONS)
        if channel_id is None:
            return
        names = {
            room_id: channel.name for room_id in self.bot.config.home_turf_rooms
            if (channel := guild.get_channel(room_id)) is not None
        }
        for key, kind in PANELS:
            message_id = registered_id(self.bot, guild.id, key)
            if message_id is None:
                continue
            embed, view = panel(self.bot, kind, names)
            try:
                await self.bot.get_partial_messageable(channel_id).get_partial_message(message_id).edit(
                    embed=embed, view=view
                )
            except discord.HTTPException as exc:
                log.warning("Could not refresh the %s application panel: %s", kind, exc)

    # ------------------------------------------------------------------
    # A host's mute ends when the member leaves the room
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        if entry.action is not discord.AuditLogAction.member_update:
            return
        muted = getattr(entry.after, "mute", None)
        target, host = entry.target, entry.user
        if muted is None or target is None:
            return
        key = (entry.guild.id, target.id)
        if not muted:
            await self._forget_mute(key)
            return
        if not isinstance(host, discord.Member) or host.guild_permissions.mute_members:
            return  # staff mutes are meant to last
        rooms = [
            room_id for room_id, role_id in self.bot.config.home_turf_rooms.items()
            if host.get_role(role_id) is not None
        ]
        voice = getattr(target, "voice", None)
        here = voice.channel.id if voice is not None and voice.channel is not None else None
        if not rooms or (here is not None and here not in rooms):
            return  # muted with some other channel's permission
        room_id = here if here is not None else rooms[0]
        self._host_mutes[key] = room_id
        await self.bot.db.add_host_mute(entry.guild.id, target.id, room_id, host.id)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        # Discord only allows changing somebody who is in a voice channel, so
        # for a member who hung up this happens when they next join one.
        if after.channel is None or before.channel == after.channel:
            return
        if (member.guild.id, member.id) in self._host_mutes:
            await self._lift(member)

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Lift mutes from rooms that people left while the bot was off."""
        for (guild_id, user_id), room_id in list(self._host_mutes.items()):
            guild = self.bot.get_guild(guild_id)
            member = guild.get_member(user_id) if guild is not None else None
            if member is not None and member.voice and member.voice.channel and member.voice.channel.id != room_id:
                await self._lift(member)

    async def _lift(self, member: discord.Member) -> None:
        try:
            await member.edit(mute=False, reason="A Room Host's mute only counts in their own room")
        except discord.HTTPException as exc:
            log.warning("Could not lift a Room Host's mute from %s: %s", member.id, exc)
            return
        await self._forget_mute((member.guild.id, member.id))

    async def _forget_mute(self, key: tuple[int, int]) -> None:
        if self._host_mutes.pop(key, None) is not None:
            await self.bot.db.clear_host_mute(*key)


# ---------------------------------------------------------------------------
# The /automate step that posts the panels
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class PostApplicationPanels(Step):
    section: str

    async def _missing(self, ctx: Context) -> list[tuple[str, str]]:
        channel_id = ctx.find(HOST_APPLICATIONS)
        missing = []
        for key, kind in PANELS:
            message_id = ctx.bot.registry.id(ctx.guild.id, key)
            if channel_id is not None and message_id is not None:
                try:
                    await ctx.rest.message(channel_id, message_id)
                    continue
                except discord.NotFound:
                    pass
            missing.append((key, kind))
        return missing

    async def plan(self, ctx: Context) -> Plan:
        subjects = len(ctx.bot.config.home_turf_subject_rooms)
        viewpoints = len(ctx.bot.config.home_turf_viewpoint_rooms)
        line = f"Post two application panels: {subjects} subject rooms, {viewpoints} faith and viewpoint rooms"
        if ctx.find(HOST_APPLICATIONS) is None and HOST_APPLICATIONS not in ctx.coming:
            return Plan("blocked", line, ("the applications channel is not ready",))
        return Plan("todo" if await self._missing(ctx) else "done", line)

    async def apply(self, ctx: Context) -> None:
        channel_id = ctx.find(HOST_APPLICATIONS)
        if channel_id is None:
            raise Blocked("the applications channel is not ready")
        older = [
            message for message in await ctx.rest.messages(channel_id, limit=50)
            if int(message["id"]) not in {ctx.bot.registry.id(ctx.guild.id, key) for key, _ in PANELS}
        ]
        if older:
            ctx.notes.append(
                f"host-applications still has {len(older)} older message(s). Delete them if they are about "
                "joining the staff team."
            )
        names = {
            room_id: str(ctx.channels[room_id]["name"]) for room_id in ctx.bot.config.home_turf_rooms
            if room_id in ctx.channels
        }
        target = ctx.bot.get_partial_messageable(channel_id, guild_id=ctx.guild.id)
        for key, kind in await self._missing(ctx):
            embed, view = panel(ctx.bot, kind, names)
            message = await target.send(embed=embed, view=view)
            await ctx.record(
                f"Post the {kind} panel",
                {"op": "delete_message", "key": key, "channel_id": channel_id, "message_id": message.id},
            )
            await ctx.bot.registry.set(ctx.guild.id, key, message.id)


@undoes("delete_message")
async def _undo_panel(ctx: Context, undo: dict[str, Any]) -> str | None:
    target = ctx.bot.get_partial_messageable(int(undo["channel_id"]), guild_id=ctx.guild.id)
    try:
        await target.get_partial_message(int(undo["message_id"])).delete()
    except discord.NotFound:
        pass
    if ctx.bot.registry.id(ctx.guild.id, str(undo["key"])) == int(undo["message_id"]):
        await ctx.bot.registry.remove(ctx.guild.id, str(undo["key"]))
    return None


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(HomeTurfCog(bot))
