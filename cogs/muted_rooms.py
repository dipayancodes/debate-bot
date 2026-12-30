"""A channel of their own for everybody who is muted, and nothing else to see.

The Muted role is kept from seeing any channel, including every channel made
later. Each muted member gets one private channel, named after them, that they
can only read: how long the mute lasts, why, and a timer that runs down.

There are many ways to be muted or unmuted: commands, buttons, automatic
moderation, the role given or taken by hand, the timer. None of them has to
tell this cog. It follows the saved mute and the role, and puts right whatever
does not match. That also covers a restart, somebody who leaves and comes back,
and a channel that was deleted by hand.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import time
import unicodedata
from typing import TYPE_CHECKING, Any

import discord
from discord.ext import commands, tasks

from cogs.server_logs import LOG_READERS
from utils.embeds import discord_ts
from utils.mod_actions import post_bot_log
from utils.role_mutes import find_muted_category, get_muted_role

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.muted_rooms")

TICK_SECONDS = 10
RETRY_SECONDS = 300
LINK_WAIT_SECONDS = 8
CHANNELS_PER_CATEGORY = 50  # Discord's limit
BAR_LENGTH = 20

Person = tuple[int, int]  # (server, member)


# ---------------------------------------------------------------------------
# What it says
# ---------------------------------------------------------------------------


def room_name(member: discord.Member) -> str:
    """The person's name on the server, in a form Discord takes for a channel."""
    for name in (member.display_name, member.name):
        kept = "".join(
            char if unicodedata.category(char)[0] in "LMN" or unicodedata.category(char) == "So" or char == "_" else "-"
            for char in name.lower()
        )
        text = re.sub(r"-{2,}", "-", kept).strip("-")
        if any(char.isalnum() for char in text):
            return f"🔇┊{text}"[:100]
    return f"🔇┊{member.id}"


def length_of(seconds: float) -> str:
    """24 hours, 1 hour, 1 hour 30 minutes."""
    hours, minutes = divmod(max(1, round(seconds / 60)), 60)
    parts = ((hours, "hour"), (minutes, "minute"))
    return " ".join(f"{number} {word}{'' if number == 1 else 's'}" for number, word in parts if number)


def time_left(seconds: float) -> str:
    """23h 41m, then 41m, and in the last two minutes 1m 50s.

    Rounded up, so that it never says less than there is.
    """
    if seconds > 120:
        hours, minutes = divmod(math.ceil(seconds / 60), 60)
        return f"{hours}h {minutes}m" if hours else f"{minutes}m"
    minutes, rest = divmod(math.ceil(seconds / TICK_SECONDS) * TICK_SECONDS, 60)
    return f"{minutes}m {rest}s" if minutes else f"{rest}s"


def notice(mention: str, mute: dict[str, Any], now: float) -> str:
    """The one message in a muted member's channel, as it reads at this moment."""
    ends = float(mute["expires_at"])
    whole = max(1.0, ends - float(mute["muted_at"] or mute["saved_at"]))
    left = min(ends - now, whole)
    reason = " ".join(str(mute["shown_reason"] or "").split()) or "No reason was given."
    lines = [f"## 🔇 {mention}, you are muted for {length_of(whole)}", f"**Reason:** {reason}", ""]
    if left > 0:
        filled = min(BAR_LENGTH, math.ceil(left / whole * BAR_LENGTH))
        lines += [
            f"# ⏳ {time_left(left)} left",
            "▰" * filled + "▱" * (BAR_LENGTH - filled),
            # Discord counts this one down by itself, so it stays right even
            # while the bot is off.
            f"Ends {discord_ts(ends, 'F')} ({discord_ts(ends, 'R')})",
        ]
    else:
        lines += ["# ⏳ Time is up", "You are being unmuted now."]
    lines += [
        "",
        "-# Until then this is the only channel you can see, and you can't write in it.",
        "-# Your roles and channels come back by themselves when the time is up.",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------


class MutedRoomsCog(commands.Cog):
    """Keeps every muted member's channel, and what they can see, in line with their mute."""

    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self._tasks: dict[Person, asyncio.Task[None]] = {}
        self._again: set[Person] = set()
        self._shown: dict[Person, str] = {}
        self._paused: dict[Person, float] = {}  # after a failure, when to try again

    async def cog_load(self) -> None:
        self.tick.start()

    async def cog_unload(self) -> None:
        self.tick.cancel()
        for task in self._tasks.values():
            task.cancel()

    def _is_mine(self, guild: discord.Guild) -> bool:
        """Only the bot's own server, because this changes permissions everywhere."""
        return not guild.unavailable and self.bot.config.guild_id in (None, guild.id)

    # -- when to look ----------------------------------------------------------

    @tasks.loop(seconds=TICK_SECONDS)
    async def tick(self) -> None:
        """Run the timers down, and catch anything that no event told about."""
        for guild in self.bot.guilds:
            try:
                await self._check_everyone(guild)
            except Exception:
                log.exception("Could not check the muted members of server %s", guild.id)

    @tick.before_loop
    async def _before_tick(self) -> None:
        await self.bot.wait_until_ready()

    async def _check_everyone(self, guild: discord.Guild) -> None:
        if not self._is_mine(guild):
            return
        for user_id in await self.bot.db.list_muted_people(guild.id):
            if self._paused.get((guild.id, user_id), 0.0) <= time.monotonic():
                self.wake(guild.id, user_id)

    def wake(self, guild_id: int, user_id: int) -> None:
        """Look at one person now. Asking again while it runs means one more look after."""
        person = (guild_id, user_id)
        self._again.add(person)
        if person not in self._tasks:
            self._tasks[person] = asyncio.create_task(self._work(person))

    async def _work(self, person: Person) -> None:
        try:
            while person in self._again:
                self._again.discard(person)
                await self._settle(*person)
            self._paused.pop(person, None)
        except discord.HTTPException as exc:
            await self._failed(person, exc)
        except Exception:
            log.exception("Could not look after muted member %s", person[1])
        finally:
            self._tasks.pop(person, None)

    async def _failed(self, person: Person, error: discord.HTTPException) -> None:
        """Say it once in the bot log, then keep trying quietly."""
        first = person not in self._paused
        self._paused[person] = time.monotonic() + RETRY_SECONDS
        log.warning("Discord refused a change for muted member %s: %s", person[1], error)
        if first:
            await post_bot_log(
                self.bot, self.bot.get_guild(person[0]), title="⚠️ Muted Member's Channel Failed",
                description=f"Discord refused a change for <@{person[1]}>, who is or was muted: {error}\n"
                            f"I will try again every {RETRY_SECONDS // 60} minutes.",
            )

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        role = get_muted_role(after.guild, self.bot.config)
        if role is not None and before.roles != after.roles and (role in before.roles or role in after.roles):
            self.wake(after.guild.id, after.id)

    @commands.Cog.listener()
    async def on_mute_changed(self, change: dict[str, int]) -> None:
        self.wake(change["guild_id"], change["user_id"])

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        self.wake(member.guild.id, member.id)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        await self._check_everyone(channel.guild)

    # -- hiding every channel --------------------------------------------------

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        """Channels made or opened while the bot was away."""
        for guild in self.bot.guilds:
            for channel in list(guild.channels):
                await self._hide_from_muted(channel)
            await self._hide_unknown_kinds(guild)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        await self._hide_from_muted(channel)
        await self._check_everyone(channel.guild)

    @commands.Cog.listener()
    async def on_guild_channel_update(
        self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel
    ) -> None:
        if before.overwrites != after.overwrites:
            await self._hide_from_muted(after)
            await self._check_everyone(after.guild)

    async def _hide_from_muted(self, channel: discord.abc.GuildChannel) -> None:
        """Keep the Muted role out of a channel it could see.

        A channel where somebody allowed View Channel for the Muted role on
        purpose stays as it is. That never happens by accident.
        """
        role = get_muted_role(channel.guild, self.bot.config)
        if role is None or not self._is_mine(channel.guild):
            return
        overwrite = channel.overwrites_for(role)
        if overwrite.view_channel or not channel.permissions_for(role).view_channel:
            return
        overwrite.view_channel = False
        try:
            await channel.set_permissions(role, overwrite=overwrite, reason="Muted members do not see any channel")
        except discord.HTTPException as exc:
            log.warning("Could not hide %s (%s) from the Muted role: %s", channel.name, channel.id, exc)

    async def _hide_unknown_kinds(self, guild: discord.Guild) -> None:
        """The same for kinds of channel that the Discord library does not know yet.

        It drops them, so they are in none of its lists and cause no events. This
        server has one, "server-hub", which Discord's documentation does not
        mention either.
        """
        role = get_muted_role(guild, self.bot.config)
        if role is None or not self._is_mine(guild):
            return
        view = discord.Permissions(view_channel=True).value
        try:
            for raw in await self.bot.http.get_all_guild_channels(guild.id):
                if guild.get_channel(int(raw["id"])) is not None:
                    continue
                rules = {
                    int(rule["id"]): (int(rule["allow"]), int(rule["deny"]))
                    for rule in raw.get("permission_overwrites") or []
                }
                allow, deny = rules.get(role.id, (0, 0))
                if (allow | deny | rules.get(guild.id, (0, 0))[1]) & view:
                    continue  # already hidden, or allowed on purpose
                await self.bot.http.edit_channel_permissions(
                    raw["id"], role.id, str(allow), str(deny | view), 0, reason="Muted members do not see any channel"
                )
        except discord.HTTPException as exc:
            log.warning("Could not hide every kind of channel from the Muted role: %s", exc)

    async def _hide_rest(
        self, guild: discord.Guild, member: discord.Member, role: discord.Role, own_channel_id: int
    ) -> None:
        """Hide what the Muted role alone does not hide from this one person.

        A role the bot cannot take away, such as Server Booster, and a channel
        that lets somebody in by name, such as their ticket, both count for more
        than what the Muted role is denied.
        """
        def still_visible(person: discord.Member) -> list[discord.abc.GuildChannel]:
            # Not categories: a channel made in one copies its permissions, and
            # nothing would ever take this person's name off that copy.
            return [
                channel for channel in guild.channels
                if channel.id != own_channel_id and not isinstance(channel, discord.CategoryChannel)
                and channel.permissions_for(person).view_channel and not channel.overwrites_for(role).view_channel
            ]

        if not still_visible(member):
            return
        # Right after a mute the bot may still remember the roles from before.
        member = await guild.fetch_member(member.id)
        if member.guild_permissions.administrator:
            return  # nothing can be hidden from an administrator
        for channel in still_visible(member):
            overwrite = channel.overwrites_for(member)
            if overwrite.view_channel is False:
                continue  # hidden a moment ago; noting it again would lose how it was before
            await self.bot.db.add_muted_hidden_channel(
                guild.id, member.id, channel.id, was_allowed=overwrite.view_channel is True
            )
            overwrite.view_channel = False
            await channel.set_permissions(
                member, overwrite=overwrite, reason="Muted members do not see any channel"
            )

    async def _give_back(self, guild: discord.Guild, member: discord.Member) -> None:
        """Undo _hide_rest, and nothing that anybody else changed in between."""
        for row in await self.bot.db.list_muted_hidden_channels(guild.id, member.id):
            channel = guild.get_channel(row["channel_id"])
            overwrite = channel.overwrites_for(member) if channel is not None else None
            if channel is not None and overwrite is not None and overwrite.view_channel is False:
                overwrite.view_channel = True if row["was_allowed"] else None
                await channel.set_permissions(
                    member, overwrite=None if overwrite.is_empty() else overwrite, reason="The mute is over"
                )
            await self.bot.db.delete_muted_hidden_channel(guild.id, member.id, row["channel_id"])

    # -- the channel of one person ---------------------------------------------

    async def _settle(self, guild_id: int, user_id: int) -> None:
        """Bring one person's channel in line with whether they are muted."""
        guild = self.bot.get_guild(guild_id)
        if guild is None or not self._is_mine(guild):
            return
        mute = await self.bot.db.get_active_mute(guild_id, user_id)
        room = await self.bot.db.get_muted_room(guild_id, user_id)
        member = guild.get_member(user_id)
        if member is None and room is not None:
            try:
                member = await guild.fetch_member(user_id)
            except discord.NotFound:
                pass  # they left
        role = get_muted_role(guild, self.bot.config)
        if mute is None or role is None or member is None or role not in member.roles:
            if room is not None:
                await self._close(guild, room)
            if member is not None:
                await self._give_back(guild, member)
            return

        if member.voice is not None and member.voice.channel is not None:
            # Hiding a voice channel does not take anybody out of it.
            try:
                await member.move_to(None, reason="Muted members cannot stay in voice")
            except discord.HTTPException as exc:
                log.warning("Could not take muted member %s out of voice: %s", user_id, exc)
        channel = await self._open(guild, member, role, room)
        await self._show(channel, member, mute)
        await self._hide_rest(guild, member, role, channel.id)

    async def _open(
        self, guild: discord.Guild, member: discord.Member, role: discord.Role, room: dict[str, Any] | None
    ) -> discord.TextChannel:
        """The member's channel: made if it is missing, put right if it was changed."""
        allow, hide = discord.PermissionOverwrite, discord.PermissionOverwrite(view_channel=False)
        overwrites: dict[discord.Role | discord.Member | discord.Object, discord.PermissionOverwrite] = {
            guild.default_role: hide,
            role: hide,
            guild.me: allow(view_channel=True, send_messages=True, read_message_history=True, manage_channels=True),
            member: allow(
                view_channel=True, read_message_history=True,
                send_messages=False, send_messages_in_threads=False, add_reactions=False,
                create_public_threads=False, create_private_threads=False, use_application_commands=False,
            ),
        }
        # The people who can read the mute log.
        for key in LOG_READERS:
            staff = guild.get_role(self.bot.config.role_ids.get(key) or 0)
            if staff is not None:
                overwrites[staff] = allow(view_channel=True, send_messages=True, read_message_history=True)

        channel = guild.get_channel(room["channel_id"]) if room is not None else None
        if isinstance(channel, discord.TextChannel):
            can = channel.permissions_for(member)
            if not can.view_channel or can.send_messages:
                await channel.edit(overwrites=overwrites, reason="Only the muted member sees it, and cannot write")
            return channel

        category = find_muted_category(guild, self.bot.config)
        if category is None:
            category = await guild.create_category(
                "Muted", overwrites={guild.default_role: hide, role: hide}, reason="For the channels of muted members"
            )
        channel = await guild.create_text_channel(
            room_name(member), overwrites=overwrites, reason=f"The channel {member} sees while they are muted",
            category=category if len(category.channels) < CHANNELS_PER_CATEGORY else None,
        )
        await self.bot.db.save_muted_room(guild.id, member.id, channel.id)
        await self._hide_unknown_kinds(guild)
        return channel

    async def _show(self, channel: discord.TextChannel, member: discord.Member, mute: dict[str, Any]) -> None:
        """Post the notice, and from then on keep its timer going."""
        person = (member.guild.id, member.id)
        text = notice(member.mention, mute, time.time())
        room = await self.bot.db.get_muted_room(*person)
        message_id = room["message_id"] if room is not None else None
        if message_id is not None:
            if self._shown.get(person) == text:
                return
            try:
                await channel.get_partial_message(message_id).edit(content=text)
                self._shown[person] = text
                return
            except discord.NotFound:
                pass  # somebody deleted it
        message = await channel.send(
            text, allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False)
        )
        await self.bot.db.save_muted_room(*person, channel.id, message.id)
        self._shown[person] = text

    async def _close(self, guild: discord.Guild, room: dict[str, Any]) -> None:
        channel = guild.get_channel(room["channel_id"])
        if channel is not None:
            try:
                await channel.delete(reason="The mute is over")
            except discord.NotFound:
                pass
        await self.bot.db.delete_muted_room(guild.id, room["user_id"])
        self._shown.pop((guild.id, room["user_id"]), None)

    async def link_for(self, member: discord.Member) -> str | None:
        """A link to somebody's channel. Waits a moment while it is still being made."""
        person = (member.guild.id, member.id)
        if person not in self._paused:
            self.wake(*person)
        for _ in range(LINK_WAIT_SECONDS * 4):
            room = await self.bot.db.get_muted_room(*person)
            if room is not None:
                return f"https://discord.com/channels/{member.guild.id}/{room['channel_id']}"
            if person in self._paused:
                break  # Discord refused, so there is nothing to wait for
            await asyncio.sleep(0.25)
        return None


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(MutedRoomsCog(bot))
