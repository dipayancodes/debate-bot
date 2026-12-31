"""Records what happens on the server in the log channels.

Two sources feed it. Discord's audit log says *who* did something, for
anything done with staff permissions. The live events say *what* was in it:
the text of a deleted message, or the name somebody used to have. Where one
event needs both, ``find_entry`` pairs them up.

A log channel shows a message to everyone who can read that log. So a message
is only copied when all of those people could already read the channel it came
from. Otherwise a private conversation would leak through the logs.
"""

from __future__ import annotations

import asyncio
import io
import logging
import time
from collections import defaultdict, deque
from datetime import datetime
from typing import TYPE_CHECKING, Any, Callable, Iterable

import discord
from discord import app_commands
from discord.ext import commands

from utils.automation import permission_names
from utils.command_replies import used_in
from utils.embeds import Colors, discord_ts
from utils.log_hub import ErrorReporter
from utils.registry import LOGS_CATEGORY

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.server_logs")

A = discord.AuditLogAction

# Everyone who can read message-logs, voice-logs and the rest.
LOG_READERS = ("head-moderator", "community-manager", "senior-moderator", "moderator")

ENTRY_MEMORY = 300            # recent audit entries kept to match against events
PAIRING_SECONDS = 1.5         # how long an event waits for its audit entry
REPEAT_DELETE_SECONDS = 300   # Discord adds repeat deletions to one old entry

# Security: this many within a minute, by one person.
BURSTS: dict[Any, tuple[str, int]] = {
    A.channel_delete: ("channels deleted", 3),
    A.role_delete: ("roles deleted", 3),
    A.kick: ("members kicked", 5),
    A.ban: ("members banned", 5),
}
BURST_SECONDS = 60
BURST_QUIET_SECONDS = 300

ATTRIBUTE_NAMES = {
    "slowmode_delay": "slow mode",
    "default_thread_slowmode_delay": "slow mode in threads",
    "nsfw": "age restriction",
    "user_limit": "member limit",
    "rtc_region": "voice region",
    "topic": "description",
    "hoist": "shown separately",
    "mentionable": "anyone can mention it",
    "colour": "color",
    "auto_archive_duration": "closes after (minutes)",
    "available_tags": "tags",
    "applied_tags": "tags",
    "system_channel": "system messages channel",
    "mfa_level": "two-factor rule for moderators",
    "explicit_content_filter": "media filter",
    "default_notifications": "default notifications",
}
SKIPPED_ATTRIBUTES = {
    "id", "type", "flags", "position", "overwrites", "color", "secondary_color", "secondary_colour",
    "tertiary_color", "tertiary_colour", "application_id", "guild", "unicode_emoji", "version", "tags",
}


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def plain(text: str, limit: int) -> str:
    """Somebody's words, shown exactly as written instead of being formatted."""
    return clip(discord.utils.escape_markdown(text), limit)


def person(user_id: int | None, user: Any = None) -> str:
    """A mention plus the name, which is still readable after they have left."""
    if user_id is None:
        return "Discord"
    name = getattr(user, "name", None)
    return f"<@{user_id}> ({plain(name, 40)})" if name else f"<@{user_id}>"


def readable(value: Any) -> str:
    """An audit log value in words."""
    if value is None or value == "" or value == []:
        return "nothing"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, discord.Permissions):
        return ", ".join(permission_names(value.value)) or "none"
    if isinstance(value, discord.Asset):
        return "a picture"
    if isinstance(value, datetime):
        return discord_ts(value.timestamp(), "f")
    if isinstance(value, (list, tuple, set)):
        items = [readable(item) for item in list(value)[:10]]
        return ", ".join(items) + (f" and {len(value) - 10} more" if len(value) > 10 else "")
    mention = getattr(value, "mention", None)
    if isinstance(mention, str):
        return mention
    name = getattr(value, "name", None)
    if isinstance(name, str):
        return plain(name.replace("_", " "), 100)
    if isinstance(value, discord.Object):
        return f"`{value.id}`"
    return plain(str(value), 200)


def differences(entry: discord.AuditLogEntry) -> list[str]:
    """"name: old → new" for each setting an entry changed."""
    before, after = dict(entry.before), dict(entry.after)
    lines = []
    for key in {**before, **after}:
        if key in SKIPPED_ATTRIBUTES or key.startswith("_"):
            continue
        label = ATTRIBUTE_NAMES.get(key, key.replace("_", " "))
        old, new = before.get(key), after.get(key)
        if isinstance(old, discord.Permissions) or isinstance(new, discord.Permissions):
            lines.extend(permission_changes(old, new))
        elif isinstance(new, discord.Asset) or isinstance(old, discord.Asset):
            lines.append(f"{label}: {'changed' if new else 'removed'}")
        elif key not in before or old is None:
            lines.append(f"{label}: {readable(new)}")
        elif key not in after or new is None:
            lines.append(f"{label}: {readable(old)} → nothing")
        elif readable(old) != readable(new):
            lines.append(f"{label}: {readable(old)} → {readable(new)}")
    return lines


def permission_changes(
    old: discord.Permissions | None, new: discord.Permissions | None,
    added_label: str = "can now", removed_label: str = "can no longer",
) -> list[str]:
    before, after = (old.value if old else 0), (new.value if new else 0)
    lines = []
    if after & ~before:
        lines.append(f"{added_label}: {', '.join(permission_names(after & ~before))}")
    if before & ~after:
        lines.append(f"{removed_label}: {', '.join(permission_names(before & ~after))}")
    return lines


class ServerLogsCog(commands.Cog):
    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self.hub = bot.log_hub
        self._recent: dict[int, deque[tuple[float, discord.AuditLogEntry]]] = defaultdict(
            lambda: deque(maxlen=ENTRY_MEMORY)
        )
        self._bursts: dict[tuple[int, int, str], deque[float]] = defaultdict(deque)
        self._last_burst_alert: dict[tuple[int, int, str], float] = {}
        self._last_boost: dict[tuple[int, int], datetime | None] = {}
        self._reporter: ErrorReporter | None = None

    async def cog_load(self) -> None:
        self._reporter = ErrorReporter(self.hub)
        logging.getLogger().addHandler(self._reporter)

    async def cog_unload(self) -> None:
        if self._reporter is not None:
            logging.getLogger().removeHandler(self._reporter)
        await self.hub.flush()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if self._reporter is not None:
            self._reporter.report_early()

    # ------------------------------------------------------------------
    # Who did it
    # ------------------------------------------------------------------

    async def find_entry(
        self,
        guild: discord.Guild,
        actions: Iterable[Any],
        *,
        target_id: int | None = None,
        check: Callable[[discord.AuditLogEntry], bool] | None = None,
        wait: float = PAIRING_SECONDS,
        max_age: float = 15.0,
    ) -> discord.AuditLogEntry | None:
        """The audit entry behind something that just happened, if there is one.

        The event and its audit entry arrive separately and in either order,
        so this looks at recent entries and then waits briefly for a new one.
        """
        wanted = tuple(actions)
        deadline = time.monotonic() + wait
        while True:
            now = time.monotonic()
            for when, entry in reversed(self._recent[guild.id]):
                if now - when > max_age:
                    break
                if entry.action not in wanted:
                    continue
                if target_id is not None and getattr(entry.target, "id", None) != target_id:
                    continue
                if check is None or check(entry):
                    return entry
            if now >= deadline:
                return None
            await asyncio.sleep(0.25)

    # ------------------------------------------------------------------
    # What may be shown to the people who read the logs
    # ------------------------------------------------------------------

    def _readers_can_see(self, channel: Any) -> bool:
        """Whether everyone who reads the logs can already open this channel."""
        if isinstance(channel, discord.Thread):
            if channel.is_private():
                return False
            channel = channel.parent
        if channel is None or not isinstance(channel, discord.abc.GuildChannel):
            return False
        guild = channel.guild
        if channel.category_id is not None and channel.category_id in (
            self.bot.config.report_category_id, self.bot.registry.id(guild.id, LOGS_CATEGORY),
        ):
            return False
        readers = [
            role for key in LOG_READERS
            if (role := guild.get_role(self.bot.config.role_ids.get(key) or 0)) is not None
        ]
        return bool(readers) and all(channel.permissions_for(role).view_channel for role in readers)

    # ------------------------------------------------------------------
    # message-logs
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent) -> None:
        after, before = payload.message, payload.cached_message
        guild = after.guild
        if guild is None or not self.hub.is_active(guild) or after.author.bot or after.webhook_id:
            return
        if before is not None:
            # Discord also reports an edit when a link preview loads or a
            # message is pinned. The text is the same, so nobody edited it.
            if before.content == after.content:
                return
        elif after.edited_at is None or (discord.utils.utcnow() - after.edited_at).total_seconds() > 30:
            return
        if not self._readers_can_see(after.channel):
            return
        old = plain(before.content, 1700) if before is not None else "*not known: sent before the bot started*"
        embed = discord.Embed(
            description=(
                f"✏️ {after.author.mention} edited a [message]({after.jump_url}) in <#{after.channel.id}>\n"
                f"**Before**\n{old or '*no text*'}\n**After**\n{plain(after.content, 1700) or '*no text*'}"
            ),
            color=Colors.WARNING, timestamp=discord.utils.utcnow(),
        )
        self._sign(embed, after.author)
        self.hub.push(guild, "message-logs", embed)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        guild = self.bot.get_guild(payload.guild_id) if payload.guild_id else None
        if guild is None or not self.hub.is_active(guild):
            return
        channel = guild.get_channel_or_thread(payload.channel_id)
        if not self._readers_can_see(channel):
            return
        message = payload.cached_message
        if message is None:
            self.hub.line(
                guild, "message-logs",
                f"🗑️ An older message in <#{payload.channel_id}> was deleted. Its text is not known, "
                "because it was sent before the bot last started.",
            )
            return
        if message.author.bot or message.webhook_id:
            return

        def same_place(entry: discord.AuditLogEntry) -> bool:
            return getattr(getattr(entry.extra, "channel", None), "id", None) == payload.channel_id

        entry = await self.find_entry(
            guild, (A.message_delete,), target_id=message.author.id, check=same_place, max_age=5
        )
        if entry is not None:
            by = f"by {person(entry.user_id, entry.user)}"
        else:
            # Discord lists repeat deletions under the first entry instead of
            # announcing a new one, so this is a real possibility to mention.
            earlier = await self.find_entry(
                guild, (A.message_delete,), target_id=message.author.id, check=same_place,
                wait=0, max_age=REPEAT_DELETE_SECONDS,
            )
            by = "by its author"
            if earlier is not None:
                by += f", or by {person(earlier.user_id, earlier.user)}, who was just deleting their messages"
        parts = [f"🗑️ A message by {message.author.mention} in <#{payload.channel_id}> was deleted {by}"]
        if message.content:
            parts.append(plain(message.content, 3000))
        if message.attachments:
            parts.append("**Files:** " + ", ".join(plain(item.filename, 80) for item in message.attachments))
        if message.stickers:
            parts.append("**Stickers:** " + ", ".join(plain(item.name, 80) for item in message.stickers))
        embed = discord.Embed(
            description=clip("\n".join(parts), 4000), color=Colors.DANGER, timestamp=discord.utils.utcnow()
        )
        self._sign(embed, message.author)
        embed.add_field(name="Sent", value=discord_ts(message.created_at.timestamp(), "f"))
        self.hub.push(guild, "message-logs", embed)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        guild = self.bot.get_guild(payload.guild_id) if payload.guild_id else None
        if guild is None or not self.hub.is_active(guild):
            return
        if not self._readers_can_see(guild.get_channel_or_thread(payload.channel_id)):
            return
        entry = await self.find_entry(guild, (A.message_bulk_delete,), target_id=payload.channel_id)
        by = f" by {person(entry.user_id, entry.user)}" if entry is not None else ""
        known = sorted(payload.cached_messages, key=lambda message: message.id)
        embed = discord.Embed(
            description=(
                f"🧹 {len(payload.message_ids)} messages in <#{payload.channel_id}> were deleted at once{by}"
                + (f"\nThe text of {len(known)} of them is in the file." if known else "")
            ),
            color=Colors.DANGER, timestamp=discord.utils.utcnow(),
        )
        files = []
        if known:
            text = "\n".join(
                f"[{message.created_at:%Y-%m-%d %H:%M:%S} UTC] {message.author} ({message.author.id}): "
                f"{message.content or '(no text)'}"
                + "".join(f" [file: {item.filename}]" for item in message.attachments)
                for message in known
            )
            files.append(discord.File(io.BytesIO(text.encode("utf-8")), filename="deleted-messages.txt"))
        self.hub.push(guild, "message-logs", embed, files=files)

    @staticmethod
    def _sign(embed: discord.Embed, user: discord.abc.User) -> None:
        embed.set_author(name=str(user), icon_url=user.display_avatar.url)
        embed.set_footer(text=f"ID {user.id}")

    # ------------------------------------------------------------------
    # voice-logs
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        if before.channel == after.channel or member.bot or not self.hub.is_active(member.guild):
            return

        def shown(channel: Any) -> Any:
            # Nobody stays in the "Join to Create" channel: the bot moves them
            # straight on to their own room, which is the part worth logging.
            if channel is None or channel.id == self.bot.config.create_room_hub_channel_id:
                return None
            return channel if self._readers_can_see(channel) else None

        left, joined = shown(before.channel), shown(after.channel)
        who = person(member.id, member)
        if left and joined:
            text = f"🔀 {who} moved from **{plain(left.name, 60)}** to **{plain(joined.name, 60)}**"
        elif joined:
            text = f"🟢 {who} joined **{plain(joined.name, 60)}**"
        elif left:
            text = f"🔴 {who} left **{plain(left.name, 60)}**"
        else:
            return
        self.hub.line(member.guild, "voice-logs", text)

    # ------------------------------------------------------------------
    # member-logs
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        guild = after.guild
        if not self.hub.is_active(guild):
            return
        # Everything is read before the first wait. ``after`` is the live
        # member, so by the time an audit entry has been found it may already
        # show the next change, which would then be logged twice.
        who = person(after.id, after)
        old_name, new_name = before.nick or before.display_name, after.nick
        renamed = before.nick != after.nick
        until = after.timed_out_until
        timeout_changed = before.timed_out_until != until
        started = before.premium_since is None and after.premium_since is not None
        stopped = before.premium_since is not None and after.premium_since is None

        # Two quick updates can both arrive with ``after`` already showing the
        # second one, so a boost is only news if it was not just reported.
        boost_key = (guild.id, after.id)
        news = boost_key not in self._last_boost or self._last_boost[boost_key] != after.premium_since
        if (started or stopped) and news:
            self._last_boost[boost_key] = after.premium_since
            text = f"💎 {who} started" if started else f"💔 {who} stopped"
            self.hub.line(guild, "member-logs", f"{text} boosting the server")
        if before.guild_avatar != after.guild_avatar:
            self._picture(guild, after, "server picture")
        if renamed:
            await self._nickname(guild, after.id, who, old_name, new_name)
        if timeout_changed:
            await self._timeout(guild, after.id, who, until)

    async def _nickname(
        self, guild: discord.Guild, member_id: int, who: str, old: str, new: str | None
    ) -> None:
        entry = await self.find_entry(
            guild, (A.member_update,), target_id=member_id, check=lambda e: hasattr(e.after, "nick")
        )
        by = ""
        if entry is not None and entry.user_id not in (None, member_id):
            by = f", changed by {person(entry.user_id, entry.user)}"
        shown = plain(new, 60) if new else "no nickname"
        self.hub.line(guild, "member-logs", f"✏️ {who} nickname: **{plain(old, 60)}** → **{shown}**{by}")

    async def _timeout(
        self, guild: discord.Guild, member_id: int, who: str, until: datetime | None
    ) -> None:
        entry = await self.find_entry(
            guild, (A.member_update,), target_id=member_id, check=lambda e: hasattr(e.after, "timed_out_until")
        )
        by = f" by {person(entry.user_id, entry.user)}" if entry is not None else ""
        why = f"\n> Reason: {plain(entry.reason, 300)}" if entry is not None and entry.reason else ""
        if until is not None and until > discord.utils.utcnow():
            text = f"⏳ {who} was timed out{by} until {discord_ts(until.timestamp(), 'f')}{why}"
        else:
            text = f"✅ {who} is no longer timed out{by and f' (ended{by})'}{why}"
        self.hub.line(guild, "member-logs", text)

    def _picture(self, guild: discord.Guild, user: Any, what: str) -> None:
        embed = discord.Embed(
            description=f"🖼️ {user.mention} changed their {what}", color=Colors.INFO,
            timestamp=discord.utils.utcnow(),
        )
        embed.set_thumbnail(url=user.display_avatar.url)
        self._sign(embed, user)
        self.hub.push(guild, "member-logs", embed)

    @commands.Cog.listener()
    async def on_user_update(self, before: discord.User, after: discord.User) -> None:
        guilds = [guild for guild in after.mutual_guilds if self.hub.is_active(guild)]
        for guild in guilds:
            who = person(after.id, after)
            if before.name != after.name:
                self.hub.line(
                    guild, "member-logs",
                    f"✏️ {who} username: **{plain(before.name, 60)}** → **{plain(after.name, 60)}**",
                )
            if before.global_name != after.global_name:
                old = plain(before.global_name or before.name, 60)
                new = plain(after.global_name or after.name, 60)
                self.hub.line(guild, "member-logs", f"✏️ {who} display name: **{old}** → **{new}**")
            if before.avatar != after.avatar:
                self._picture(guild, after, "profile picture")

    # ------------------------------------------------------------------
    # Audit log: roles, channels, server settings, security
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        guild = entry.guild
        self._recent[guild.id].append((time.monotonic(), entry))
        if not self.hub.is_active(guild):
            return
        mine = self.bot.user is not None and entry.user_id == self.bot.user.id
        if mine and self.hub.is_quiet(guild.id):
            return
        # The bot gives a reason for everything its own features do. A change
        # by the bot without one did not come from this code, which is what a
        # stolen token would look like, so it is treated like anybody else's.
        routine = mine and bool(entry.reason)
        try:
            if not routine:
                self._check_security(guild, entry)
            found = self._describe(guild, entry, routine)
        except Exception:
            log.exception("Could not log audit entry %s (%s)", entry.id, entry.action)
            return
        if found is not None:
            destination, text = found
            why = f"\n> Reason: {plain(entry.reason, 300)}" if entry.reason else ""
            self.hub.line(guild, destination, text + why)

    def _describe(
        self, guild: discord.Guild, entry: discord.AuditLogEntry, routine: bool
    ) -> tuple[str | int | None, str] | None:
        """Which log an audit entry belongs in, and what to write there."""
        action = entry.action
        name = str(action.name)
        by = "the bot" if self.bot.user and entry.user_id == self.bot.user.id else person(entry.user_id, entry.user)
        details = "".join(f"\n> {line}" for line in differences(entry)[:12])

        if action is A.member_role_update:
            target = person(getattr(entry.target, "id", None), entry.target)
            changes = []
            given, taken = getattr(entry.after, "roles", None), getattr(entry.before, "roles", None)
            if given:
                changes.append("got " + ", ".join(f"**{plain(role.name, 60)}**" for role in given))
            if taken:
                changes.append("lost " + ", ".join(f"**{plain(role.name, 60)}**" for role in taken))
            return "role-logs", f"🎭 {target} {' and '.join(changes) or 'had roles changed'}, by {by}"

        if name.startswith("role_"):
            role = plain(self._name(entry), 60)
            verb = {"create": "created", "update": "changed", "delete": "deleted"}[name.rpartition("_")[2]]
            shown = "" if action is A.role_delete else details
            return "role-logs", f"🎭 {by} {verb} the role **{role}**{shown}"

        if name.startswith("overwrite_"):
            if routine:
                return None  # a personal room's owner locking or trusting somebody
            subject = getattr(entry.extra, "name", None) or readable(entry.extra)
            lines = [
                *permission_changes(
                    getattr(entry.before, "allow", None), getattr(entry.after, "allow", None),
                    "now allowed", "no longer allowed",
                ),
                *permission_changes(
                    getattr(entry.before, "deny", None), getattr(entry.after, "deny", None),
                    "now blocked", "no longer blocked",
                ),
            ]
            shown = "".join(f"\n> {line}" for line in lines)
            return "channel-logs", (
                f"🔐 {by} changed what **{plain(str(subject), 60)}** can do in {self._place(entry)}{shown}"
            )

        if name.startswith(("channel_", "thread_")):
            if routine:
                return None  # personal rooms and tickets, which have logs of their own
            kind, _, verb = name.partition("_")
            icon = "🧵" if kind == "thread" else "🧱"
            word = {"create": "created", "update": "changed", "delete": "deleted"}[verb]
            shown = details if verb == "update" else ""
            return "channel-logs", f"{icon} {by} {word} the {kind} {self._place(entry)}{shown}"

        if name.startswith("stage_instance_"):
            verb = {"create": "started", "update": "changed", "delete": "ended"}[name.rpartition("_")[2]]
            place = readable(getattr(entry.extra, "channel", None))
            return "voice-logs", f"🎤 {by} {verb} a stage in {place}{details}"

        if action is A.member_update:
            voice = [
                word for key, on, off in (("mute", "muted", "unmuted"), ("deaf", "deafened", "undeafened"))
                if (value := getattr(entry.after, key, None)) is not None
                for word in ([on] if value else [off])
            ]
            if not voice:
                return None  # nicknames and timeouts are logged from the member event
            target = person(getattr(entry.target, "id", None), entry.target)
            return "voice-logs", f"🔇 {by} {' and '.join(voice)} {target} in voice"

        if action is A.member_move:
            place = readable(getattr(entry.extra, "channel", None))
            return "voice-logs", f"↔️ {by} moved {entry.extra.count} member(s) to {place}"
        if action is A.member_disconnect:
            return "voice-logs", f"🔌 {by} disconnected {entry.extra.count} member(s) from voice"

        if action is A.kick:
            target = person(getattr(entry.target, "id", None), entry.target)
            return self.bot.config.ban_log_channel_id, f"👢 {target} was kicked by {by}"
        if action in (A.ban, A.unban, A.bot_add, A.message_delete, A.message_bulk_delete):
            return None  # already recorded elsewhere, with more detail
        if name.startswith("invite_"):
            return None

        if action in (A.message_pin, A.message_unpin):
            verb = "pinned" if action is A.message_pin else "unpinned"
            channel = getattr(entry.extra, "channel", None)
            if not self._readers_can_see(channel):
                return None
            return "message-logs", f"📌 {by} {verb} a message in {readable(channel)}"
        if name in ("automod_block_message", "automod_flag_message", "automod_timeout_member",
                    "automod_quarantine_user"):
            verb = {
                "automod_block_message": "blocked a message from",
                "automod_flag_message": "flagged a message from",
                "automod_timeout_member": "timed out",
                "automod_quarantine_user": "restricted",
            }[name]
            target = person(getattr(entry.target, "id", None) or entry.user_id, entry.target or entry.user)
            rule = plain(str(getattr(entry.extra, "automod_rule_name", "")), 100)
            return "message-logs", f"🛡️ Discord's AutoMod {verb} {target} (rule: {rule})"

        if name.startswith("unknown_"):
            return None
        if action is A.member_prune:
            removed = getattr(entry.extra, "members_removed", "some")
            return "server-logs", f"✂️ {by} removed {removed} inactive member(s)"
        subject = self._name(entry)
        label = name.replace("_", " ").replace("guild", "server settings")
        for word, past in (("create", "created"), ("update", "changed"), ("delete", "deleted")):
            if label.endswith(word):
                label = f"{past} the {label[: -len(word)].strip()}"
        shown = "" if name.endswith("_delete") else details
        named = f" **{plain(subject, 80)}**" if subject and action is not A.guild_update else ""
        return "server-logs", f"⚙️ {by} {label}{named}{shown}"

    @staticmethod
    def _name(entry: discord.AuditLogEntry) -> str:
        for source in (entry.target, entry.after, entry.before):
            name = getattr(source, "name", None)
            if isinstance(name, str) and name:
                return name
        return ""

    def _place(self, entry: discord.AuditLogEntry) -> str:
        """A channel as a link when it still exists, or by the name it had."""
        name = self._name(entry)
        if getattr(entry.target, "mention", None) and not entry.action.name.endswith("_delete"):
            return f"{entry.target.mention} ({plain(name, 60)})"
        return f"**{plain(name, 60)}**" if name else f"`{getattr(entry.target, 'id', '?')}`"

    # ------------------------------------------------------------------
    # security-alerts
    # ------------------------------------------------------------------

    def _check_security(self, guild: discord.Guild, entry: discord.AuditLogEntry) -> None:
        action = entry.action
        by = person(entry.user_id, entry.user)

        def powerful(role: Any) -> bool:
            permissions = getattr(role, "permissions", None)
            return isinstance(permissions, discord.Permissions) and permissions.administrator

        if action is A.member_role_update:
            for role in getattr(entry.after, "roles", None) or []:
                if powerful(role):
                    target = person(getattr(entry.target, "id", None), entry.target)
                    self._alert(guild, entry, f"{target} was given **{plain(role.name, 60)}**, which has "
                                              f"Administrator, by {by}.")
        elif action in (A.role_create, A.role_update):
            after, before = getattr(entry.after, "permissions", None), getattr(entry.before, "permissions", None)
            gained = isinstance(after, discord.Permissions) and after.administrator
            had = isinstance(before, discord.Permissions) and before.administrator
            if gained and not had:
                self._alert(guild, entry, f"The role **{plain(self._name(entry), 60)}** was given Administrator "
                                          f"by {by}. Everyone with that role can now do anything.")
        elif action is A.bot_add:
            target = person(getattr(entry.target, "id", None), entry.target)
            self._alert(guild, entry, f"The bot {target} was added by {by}.\nCheck which permissions its role got.")
        elif action is A.member_prune:
            removed = int(getattr(entry.extra, "members_removed", 0) or 0)
            if removed >= BURSTS[A.kick][1]:
                self._alert(guild, entry, f"{by} removed **{removed}** members at once with Prune.")

        burst = BURSTS.get(action)
        if burst is None or entry.user_id is None:
            return
        what, limit = burst
        key = (guild.id, entry.user_id, what)
        now = time.monotonic()
        times = self._bursts[key]
        times.append(now)
        while times and now - times[0] > BURST_SECONDS:
            times.popleft()
        if len(times) >= limit and now - self._last_burst_alert.get(key, -BURST_QUIET_SECONDS) >= BURST_QUIET_SECONDS:
            self._last_burst_alert[key] = now
            self._alert(guild, entry, f"**{len(times)} {what}** within a minute by {by}.\n"
                                      "If you don't recognise this, remove their roles now.")

    def _alert(self, guild: discord.Guild, entry: discord.AuditLogEntry, text: str) -> None:
        embed = discord.Embed(
            title="🚨 Security alert", description=text, color=Colors.DANGER, timestamp=discord.utils.utcnow()
        )
        if entry.reason:
            embed.add_field(name="Reason given", value=plain(entry.reason, 500))
        # The owner does not need a ping about something they just did.
        own = entry.user_id == guild.owner_id
        self.hub.push(
            guild, "security-alerts", embed,
            content=None if own else f"<@{guild.owner_id}>",
            mentions=discord.AllowedMentions(users=[discord.Object(guild.owner_id or 0)], roles=False, everyone=False),
        )

    # ------------------------------------------------------------------
    # command-logs
    # ------------------------------------------------------------------

    @staticmethod
    def _command_text(interaction: discord.Interaction) -> str:
        """The command as typed: ``/debate create topic: Should …``."""
        data: dict[str, Any] = dict(interaction.data or {})
        words, options = [str(data.get("name", "?"))], data.get("options") or []
        while options and options[0].get("type") in (1, 2):  # a subcommand, or a group of them
            words.append(str(options[0]["name"]))
            options = options[0].get("options") or []
        if data.get("type") in (2, 3):
            return f"Apps → {words[0]}"  # used from the right-click menu
        filled = " ".join(f"{item['name']}: {clip(str(item.get('value')), 100)}" for item in options)
        return clip(f"/{' '.join(words)} {filled}".strip(), 400).replace("`", "'")

    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction: discord.Interaction, _command: Any) -> None:
        if interaction.guild is not None and self.hub.is_active(interaction.guild):
            self.hub.line(
                interaction.guild, "command-logs",
                f"{person(interaction.user.id, interaction.user)} used `{self._command_text(interaction)}` "
                f"in <#{used_in(interaction)}>",
            )

    @commands.Cog.listener()
    async def on_app_command_failed(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        if interaction.guild is None or not self.hub.is_active(interaction.guild):
            return
        if isinstance(error, (app_commands.CheckFailure, app_commands.CommandOnCooldown)):
            why = f"refused: {clip(str(error), 200)}"
        else:
            why = "it failed; see bot-errors"
        self.hub.line(
            interaction.guild, "command-logs",
            f"⚠️ {person(interaction.user.id, interaction.user)} tried `{self._command_text(interaction)}` "
            f"in <#{used_in(interaction)}> ({why})",
        )

    # ------------------------------------------------------------------
    # debate-logs (sent by the database when something changes state)
    # ------------------------------------------------------------------

    def _debate_line(self, guild_id: int, text: str) -> None:
        guild = self.bot.get_guild(guild_id)
        if guild is not None:
            self.hub.line(guild, "debate-logs", text)

    async def _sides(self, debate_id: int) -> str:
        sides = await self.bot.db.get_participants(debate_id)
        return "\n".join(
            f"> {label}: {', '.join(f'<@{user}>' for user in sides[side]) or 'nobody'}"
            for side, label in (("for", "For"), ("against", "Against"))
        )

    @commands.Cog.listener()
    async def on_debate_opened(self, payload: dict[str, Any]) -> None:
        debate = payload["debate"]
        self._debate_line(debate["guild_id"], (
            f"🆕 Debate #{debate['id']} opened by <@{debate['creator_id']}> in <#{debate['channel_id']}>\n"
            f"> {plain(debate['topic'], 300)}\n> {debate['mode']}, {debate['max_rounds']} round(s) of "
            f"{debate['round_minutes']} minutes"
        ))

    @commands.Cog.listener()
    async def on_debate_started(self, payload: dict[str, Any]) -> None:
        debate = payload["debate"]
        self._debate_line(debate["guild_id"], (
            f"▶️ Debate #{debate['id']} started: {plain(debate['topic'], 300)}\n{await self._sides(debate['id'])}"
        ))

    @commands.Cog.listener()
    async def on_debate_cancelled(self, payload: dict[str, Any]) -> None:
        debate = payload["debate"]
        self._debate_line(
            debate["guild_id"], f"⏹️ Debate #{debate['id']} was cancelled: {plain(debate['topic'], 300)}"
        )

    @commands.Cog.listener()
    async def on_debate_finished(self, payload: dict[str, Any]) -> None:
        debate, votes = payload["debate"], payload["votes"]
        result = {"for": "**For** won", "against": "**Against** won"}.get(debate["winner_side"], "It was a **draw**")
        ratings = ", ".join(f"<@{user}> {change:+d}" for user, change in payload["rating_changes"].items())
        self._debate_line(debate["guild_id"], (
            f"🏁 Debate #{debate['id']} finished: {plain(debate['topic'], 300)}\n"
            f"> {result} ({votes['for']} votes for, {votes['against']} against)\n"
            f"{await self._sides(debate['id'])}" + (f"\n> Rating: {ratings}" if ratings else "")
        ))

    @commands.Cog.listener()
    async def on_judge_ballot_saved(self, payload: dict[str, Any]) -> None:
        debate = await self.bot.db.get_debate(payload["debate_id"])
        if debate is not None:
            self._debate_line(debate["guild_id"], (
                f"⚖️ <@{payload['judge_id']}> scored debate #{debate['id']}: For {payload['for_score']}, "
                f"Against {payload['against_score']}, winner {payload['winner_side']}"
            ))

    @commands.Cog.listener()
    async def on_tournament_created(self, payload: dict[str, Any]) -> None:
        cup = payload["tournament"]
        self._debate_line(cup["guild_id"], f"🏆 Tournament **{plain(cup['name'], 100)}** was created")

    @commands.Cog.listener()
    async def on_tournament_round(self, payload: dict[str, Any]) -> None:
        cup = payload["tournament"]
        self._debate_line(
            cup["guild_id"], f"🏆 **{plain(cup['name'], 100)}**: round {cup['current_round']} started"
        )

    @commands.Cog.listener()
    async def on_tournament_match_reported(self, payload: dict[str, Any]) -> None:
        cup = payload["tournament"]
        against = f" against <@{payload['loser_id']}>" if payload["loser_id"] else ""
        self._debate_line(cup["guild_id"], (
            f"🏆 **{plain(cup['name'], 100)}**: <@{payload['winner_id']}> won match "
            f"#{payload['match_id']}{against}"
        ))

    @commands.Cog.listener()
    async def on_tournament_finished(self, payload: dict[str, Any]) -> None:
        cup = payload["tournament"]
        self._debate_line(
            cup["guild_id"], f"👑 **{plain(cup['name'], 100)}** finished. The champion is <@{cup['winner_id']}>"
        )


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(ServerLogsCog(bot))
