"""Contextual text, forum, and language moderation cog."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import OrderedDict, defaultdict, deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.embeds import Colors, make_embed
from utils.groq_moderator import (
    GroqModerator,
    ModerationDecision,
    extract_promotion_candidates,
)
from utils.languages import detect_language
from utils.mod_actions import (
    CHATS,
    apply_escalation_punishments,
    post_bot_log,
    post_mod_log_embed,
)
from utils.registry import HOST_APPLICATIONS, LOGS_CATEGORY, registered_id
from utils.text_rules import (
    child_safety_tripwire,
    contains_personal_identifiers,
    find_targets,
)

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.ai_cog")

EXEMPT_CHANNEL_NAMES = frozenset({"mod-log", "bot-logs", "moderator-chat", "staff-chat"})

# The chat inside a voice or stage channel. Only the language is checked there.
VOICE_CHATS = (discord.VoiceChannel, discord.StageChannel)
# How many messages to remember, so that a link preview arriving later does not
# have the same words checked, and warned about, a second time.
LANGUAGE_MEMORY = 500
LANGUAGE_NAME_RE = re.compile(r"[^\W\d_]{2,20}(?:[ /-][^\W\d_]{2,20}){0,2}")


def words_written(message: discord.Message, forum_title: str | None = None) -> str:
    """Everything a member wrote with a message: its text, the title of a forum
    post, a poll, and the text of a forwarded message. Not the link previews,
    which are somebody else's words."""
    parts = [forum_title or "", message.content or ""]
    poll = getattr(message, "poll", None)
    if isinstance(poll, discord.Poll):
        parts.append(poll.question)
        parts.extend(answer.text for answer in poll.answers)
    forwarded = getattr(message, "message_snapshots", None)
    if isinstance(forwarded, list):
        parts.extend(snapshot.content for snapshot in forwarded)
    return "\n".join(part for part in parts if part).strip()


@dataclass(slots=True)
class ModerationJob:
    """Queued Discord event awaiting AI evaluation."""

    kind: str  # "message", "forum_thread"
    guild_id: int
    channel_id: int
    message_id: int
    author_id: int
    author_name: str
    content: str
    is_edit: bool = False
    forum_title: str | None = None
    thread_id: int | None = None
    channel_name: str = ""
    category_name: str = ""
    channel_type: str = "text"
    referenced_message: dict[str, Any] | None = None
    event_key: str = ""
    # What the member wrote, for the language check. Empty means ``content``.
    written: str = ""
    language_only: bool = False


class ChannelContextStore:
    """Per-channel rolling conversation history and lightweight summary store."""

    def __init__(self, maxlen: int = 15) -> None:
        self.maxlen = maxlen
        self._buffers: dict[int, deque[dict[str, Any]]] = defaultdict(
            lambda: deque(maxlen=self.maxlen)
        )
        self._summaries: dict[int, str] = {}
        self._seeded: set[int] = set()
        self._locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    def add_message(
        self,
        channel_id: int,
        *,
        message_id: int,
        author_id: int,
        author_name: str,
        content: str,
        reply_to_id: int | None = None,
    ) -> None:
        buf = self._buffers[channel_id]
        if len(buf) == buf.maxlen:
            dropped = buf[0]
            self._append_summary(channel_id, dropped)
        entry = {
            "id": str(message_id),
            "author_id": str(author_id),
            "author": author_name,
            "content": content[:500],
            "reply_to": str(reply_to_id) if reply_to_id else None,
        }
        # Avoid duplicating identical message ID on edits; update in place if present
        for idx, existing in enumerate(buf):
            if existing["id"] == entry["id"]:
                buf[idx] = entry
                return
        buf.append(entry)

    def _append_summary(self, channel_id: int, msg: dict[str, Any]) -> None:
        snippet = (msg.get("content") or "").replace("\n", " ").strip()[:80]
        if not snippet:
            return
        line = f"{msg.get('author', 'user')}: {snippet}"
        prev = self._summaries.get(channel_id, "")
        combined = f"{prev} | {line}".strip(" |")
        self._summaries[channel_id] = combined[-700:]

    def get_snapshot(
        self, channel_id: int, exclude_message_id: int | None = None
    ) -> tuple[list[dict[str, Any]], str]:
        buf = list(self._buffers[channel_id])
        if exclude_message_id is not None:
            excl = str(exclude_message_id)
            buf = [m for m in buf if m["id"] != excl]
        return buf, self._summaries.get(channel_id, "")

    async def ensure_seeded(
        self, channel: discord.abc.GuildChannel | discord.Thread, limit: int = 12
    ) -> int:
        """Seed channel context from accessible Discord history once per channel."""
        cid = channel.id
        if cid in self._seeded:
            return 0
        async with self._locks[cid]:
            if cid in self._seeded:
                return 0
            self._seeded.add(cid)
            if not isinstance(channel, (discord.TextChannel, discord.Thread)):
                return 0
            perms = channel.permissions_for(channel.guild.me)
            if not (perms.view_channel and perms.read_message_history):
                return 0
            fetched: list[discord.Message] = []
            try:
                async for msg in channel.history(limit=limit, oldest_first=False):
                    if not msg.author.bot and msg.content:
                        fetched.append(msg)
            except (discord.Forbidden, discord.HTTPException):
                return 0

            for msg in reversed(fetched):
                self.add_message(
                    cid,
                    message_id=msg.id,
                    author_id=msg.author.id,
                    author_name=msg.author.display_name,
                    content=msg.content or "",
                    reply_to_id=msg.reference.message_id if msg.reference else None,
                )
            return len(fetched)


class EscalationReviewButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"aimod:(?P<action>warn|delwarn|mute24|dismiss):(?P<log_id>\d+)",
):
    """Persistent human-review buttons attached to AI escalation alerts in #mod-log."""

    def __init__(
        self,
        action: str,
        log_id: int,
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
                custom_id=f"aimod:{action}:{log_id}",
                disabled=disabled,
            )
        )
        self.action = action
        self.log_id = log_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ) -> EscalationReviewButton:
        return cls(
            action=match.group("action"),
            log_id=int(match.group("log_id")),
            label=item.label,
            emoji=str(item.emoji) if item.emoji else None,
            style=item.style,
            disabled=item.disabled,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not interaction.user.guild_permissions.moderate_members:
            await interaction.response.send_message(
                "You need **Moderate Members** permission to resolve AI escalations.",
                ephemeral=True,
            )
            return

        bot: DebateBot = interaction.client  # type: ignore[assignment]
        entry = await bot.db.get_moderation_log(self.log_id)
        if not entry:
            await interaction.response.send_message(
                "Escalation log entry not found.", ephemeral=True
            )
            return
        if entry["status"] != "escalated":
            await interaction.response.send_message(
                f"This escalation has already been marked `{entry['status']}`.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        if self.action == "dismiss":
            await bot.db.update_moderation_log_status(self.log_id, "dismissed")
            await interaction.edit_original_response(
                view=build_escalation_view(self.log_id, disabled=True)
            )
            await interaction.followup.send(
                f"✅ Escalation #{self.log_id} dismissed as safe by {interaction.user.mention}.",
                ephemeral=True,
            )
            return

        target_id = entry.get("user_id")
        member = interaction.guild.get_member(target_id) if target_id else None
        if not member:
            await bot.db.update_moderation_log_status(self.log_id, "approved_user_left")
            await interaction.edit_original_response(
                view=build_escalation_view(self.log_id, disabled=True)
            )
            await interaction.followup.send(
                "Member is no longer in this server; marked reviewed.", ephemeral=True
            )
            return

        removed_desc: str | None = None
        if self.action in ("delwarn", "mute24") and entry.get("channel_id") and entry.get("message_id"):
            ch = interaction.guild.get_channel_or_thread(entry["channel_id"])
            if isinstance(ch, (discord.TextChannel, discord.Thread)):
                try:
                    msg = await ch.fetch_message(entry["message_id"])
                    await msg.delete()
                    removed_desc = f"Message `{entry['message_id']}` in <#{entry['channel_id']}>"
                except discord.HTTPException:
                    pass

        await apply_escalation_punishments(
            bot,
            interaction.guild,
            member,
            moderator_id=interaction.user.id,
            reason=entry.get("reason") or "Confirmed escalated violation",
            explanation=entry.get("reason") or "Confirmed by staff review of AI escalation.",
            category=entry.get("category") or "staff_confirmed",
            severity=entry.get("severity") or 70,
            confidence=1.0,
            channel_id=entry.get("channel_id"),
            message_id=entry.get("message_id"),
            evidence=entry.get("evidence") or "",
            event_key=f"escalation_review:{self.log_id}",
            removed_item_desc=removed_desc,
            context_summary=entry.get("context_summary") or "",
            action_label=f"staff_{self.action}",
            force_role_mute=self.action == "mute24",
        )
        await bot.db.update_moderation_log_status(self.log_id, "approved")
        await interaction.edit_original_response(
            view=build_escalation_view(self.log_id, disabled=True)
        )
        await interaction.followup.send(
            f"🛡️ Escalation #{self.log_id} enforced (`{self.action}`) against {member.mention}.",
            ephemeral=True,
        )


def build_escalation_view(log_id: int, *, disabled: bool = False) -> discord.ui.View:
    """Build persistent human-review buttons for an AI escalation log embed."""
    view = discord.ui.View(timeout=None)
    view.add_item(
        EscalationReviewButton(
            "warn", log_id, label="Warn User", emoji="⚠️", style=discord.ButtonStyle.primary, disabled=disabled
        )
    )
    view.add_item(
        EscalationReviewButton(
            "delwarn", log_id, label="Delete & Warn", emoji="🗑️", style=discord.ButtonStyle.danger, disabled=disabled
        )
    )
    view.add_item(
        EscalationReviewButton(
            "mute24", log_id, label="Apply Muted Role", emoji="🔇", style=discord.ButtonStyle.danger, disabled=disabled
        )
    )
    view.add_item(
        EscalationReviewButton(
            "dismiss", log_id, label="Dismiss", emoji="✅", style=discord.ButtonStyle.secondary, disabled=disabled
        )
    )
    return view


class AIConfigView(discord.ui.View):
    """Interactive buttons for /aimod status and /aimod config."""

    def __init__(self, cog: AIModerationCog, guild_id: int, author_id: int) -> None:
        super().__init__(timeout=180)
        self.cog = cog
        self.guild_id = guild_id
        self.author_id = author_id

    async def build_embed(self) -> discord.Embed:
        settings = await self.cog.bot.db.get_guild_settings(self.guild_id)
        groq = self.cog.groq
        enabled = bool(settings.get("ai_mod_enabled", 1)) and self.cog.bot.config.ai_moderation_enabled
        threshold = settings.get("ai_confidence_threshold") or self.cog.bot.config.moderation_confidence_threshold
        sensitivity = settings.get("ai_sensitivity", "balanced")
        mod_ch = settings.get("mod_log_channel_id") or self.cog.bot.config.moderation_log_channel_id

        return make_embed(
            title="🤖 Groq AI Moderation Control Center",
            description=(
                f"**Status:** {'🟢 Active' if (enabled and groq.is_configured) else '🔴 Disabled / Unconfigured'}\n"
                f"**Text Reasoning Model:** `{groq.active_text_model}`\n"
                f"**Safety Model:** `{groq.active_safety_model}`\n"
                f"**Sensitivity:** `{sensitivity}` • **Confidence Threshold:** `{threshold:.2f}`\n"
                f"**Intent rules:** direct-target required "
                f"`{self.cog.bot.config.conduct_requires_direct_target}` • "
                f"auto-action on direct threats only "
                f"`{self.cog.bot.config.auto_action_only_direct_threats}`\n"
                f"**Language check:** deterministic (script + word markers), "
                f"AI fallback `{self.cog.bot.config.language_detection_use_ai}`\n"
                f"**Mod Log Channel:** {f'<#{mod_ch}>' if mod_ch else '*Not set*'}\n"
                f"**Escalation Rules:** `{self.cog.bot.config.warnings_before_mute}` active warnings "
                f"(rolling `{self.cog.bot.config.warning_active_minutes}`-minute window) → 24-hour Muted role; "
                f"`{self.cog.bot.config.mute_strikes_before_ban}` active mute strikes → ban "
                "on the next automatic violation\n\n"
                f"**Queue & Cache Telemetry:**\n"
                f"Queue Size: `{self.cog.queue.qsize()}` • Text Calls: `{groq.stats['text_calls']}` • "
                f"Cache Hits: `{groq.stats['cache_hits']}` • "
                f"Retries: `{groq.stats['retries']}` • Failures: `{groq.stats['failures']}`"
            ),
            color=Colors.PRIMARY if enabled else Colors.NEUTRAL,
        )

    @discord.ui.button(label="Toggle ON/OFF", emoji="⏯️", style=discord.ButtonStyle.primary, row=0)
    async def toggle_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Only the invoking admin can change this.", ephemeral=True)
            return
        cur = await self.cog.bot.db.get_guild_settings(self.guild_id)
        new_val = 0 if cur.get("ai_mod_enabled", 1) else 1
        await self.cog.bot.db.update_guild_settings(self.guild_id, ai_mod_enabled=new_val)
        await interaction.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Sensitivity: Cycle", emoji="🎚️", style=discord.ButtonStyle.secondary, row=0)
    async def sensitivity_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Only the invoking admin can change this.", ephemeral=True)
            return
        order = ("lenient", "balanced", "strict")
        cur = await self.cog.bot.db.get_guild_settings(self.guild_id)
        current = cur.get("ai_sensitivity", "balanced")
        nxt = order[(order.index(current) + 1) % len(order)] if current in order else "balanced"
        await self.cog.bot.db.update_guild_settings(self.guild_id, ai_sensitivity=nxt)
        await interaction.response.edit_message(embed=await self.build_embed(), view=self)

    @discord.ui.button(label="Verify Groq Models", emoji="🔎", style=discord.ButtonStyle.secondary, row=0)
    async def verify_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Unauthorized.", ephemeral=True)
            return
        await interaction.response.defer()
        models = await self.cog.groq.verify_models()
        await interaction.edit_original_response(embed=await self.build_embed(), view=self)
        await interaction.followup.send(
            f"Verified **{len(models)}** live Groq model(s).", ephemeral=True
        )

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.secondary, row=0)
    async def refresh_btn(self, interaction: discord.Interaction, _: discord.ui.Button) -> None:
        await interaction.response.edit_message(embed=await self.build_embed(), view=self)


class AIModerationCog(
    commands.GroupCog,
    group_name="automod",
    description="Automated text moderation controls",
):
    """Background listeners, worker queue, and slash commands for Groq AI moderation."""

    def __init__(self, bot: DebateBot, groq: GroqModerator | None = None) -> None:
        self.bot = bot
        self.groq = groq or GroqModerator(bot.config)
        bot.groq_moderator = self.groq
        self.context_store = ChannelContextStore(
            maxlen=bot.config.ai_context_window_messages
        )
        self.queue: asyncio.Queue[ModerationJob] = asyncio.Queue(maxsize=500)
        self._workers: list[asyncio.Task[None]] = []
        self._language_checked: OrderedDict[int, str] = OrderedDict()

    async def cog_load(self) -> None:
        await self.groq.start()
        self.expire_warnings_task.start()
        for idx in range(3):
            self._workers.append(
                asyncio.create_task(self._worker_loop(), name=f"ai_mod_worker_{idx}")
            )

    async def cog_unload(self) -> None:
        self.expire_warnings_task.cancel()
        for task in self._workers:
            task.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        await self.groq.close()

    @tasks.loop(minutes=1)
    async def expire_warnings_task(self) -> None:
        try:
            await self.bot.db.expire_warnings()
        except Exception as exc:
            log.debug("Periodic warning expiry error: %s", exc)

    @expire_warnings_task.before_loop
    async def before_expire_warnings(self) -> None:
        await self.bot.wait_until_ready()

    def _is_exempt_channel(self, channel: discord.abc.GuildChannel | discord.Thread) -> bool:
        cfg = self.bot.config
        if channel.id in cfg.moderation_exempt_channel_ids:
            return True
        guild_id = getattr(getattr(channel, "guild", None), "id", None)
        # An application is a private talk with the team, like a ticket.
        if isinstance(channel, discord.Thread) and channel.parent_id is not None and (
            channel.parent_id == registered_id(self.bot, guild_id, HOST_APPLICATIONS)
        ):
            return True
        if isinstance(channel, discord.Thread) and channel.parent_id in cfg.moderation_exempt_channel_ids:
            return True
        log_ids = {
            cfg.moderation_log_channel_id,
            cfg.warning_log_channel_id,
            cfg.deletion_log_channel_id,
            cfg.mute_log_channel_id,
            cfg.ban_log_channel_id,
            cfg.language_mod_log_channel_id,
            cfg.ai_review_log_channel_id,
            cfg.promotion_log_channel_id,
            cfg.mod_actions_log_channel_id,
            cfg.bot_log_channel_id,
        }
        if channel.id in log_ids:
            return True
        name = (getattr(channel, "name", "") or "").casefold()
        if name in EXEMPT_CHANNEL_NAMES:
            return True
        cat = getattr(channel, "category", None)
        if cat is None and isinstance(channel, discord.Thread) and channel.parent:
            cat = channel.parent.category
        if cat:
            if cat.id in cfg.moderation_exempt_category_ids:
                return True
            if cat.id == registered_id(self.bot, guild_id, LOGS_CATEGORY):
                return True
            # Substring match so categories named "Staffs", "Staff Only",
            # "Moderation" etc. are all covered, not just an exact "staff".
            if any(word in cat.name.casefold() for word in ("staff", "moderation")):
                return True
        return False

    async def _is_ticket(self, channel: discord.abc.GuildChannel | discord.Thread) -> bool:
        """Whether this is a ticket. People paste there what somebody else wrote."""
        tickets = await self.bot.db.get_ticket_channel_ids(channel.guild.id)
        return channel.id in tickets or getattr(channel, "parent_id", None) in tickets

    async def is_public_chat(self, channel: discord.abc.Messageable) -> bool:
        """Whether members talk here, rather than the team, a ticket or a log."""
        return (
            isinstance(channel, CHATS)
            and not self._is_exempt_channel(channel)
            and not await self._is_ticket(channel)
        )

    def _is_language_allowed_channel(
        self, channel: discord.abc.GuildChannel | discord.Thread
    ) -> bool:
        cfg = self.bot.config
        if channel.id in cfg.allowed_language_channel_ids:
            return True
        if channel.id in cfg.additional_language_channel_ids:
            return True
        if isinstance(channel, discord.Thread):
            if channel.parent_id == cfg.additional_language_forum_id:
                return True
            if channel.parent_id in cfg.allowed_language_channel_ids:
                return True
            if channel.parent_id in cfg.additional_language_channel_ids:
                return True
        elif cfg.additional_language_forum_id and channel.id == cfg.additional_language_forum_id:
            return True
        return False

    async def _is_own_room(self, channel: discord.abc.GuildChannel | discord.Thread) -> bool:
        """Whether a member opened this voice room through Join to Create.

        It is found by its category, and by the list of rooms in case somebody
        moved it to another one.
        """
        cfg = self.bot.config
        if not isinstance(channel, discord.VoiceChannel) or channel.id == cfg.create_room_hub_channel_id:
            return False
        if cfg.create_room_category_id is not None and channel.category_id == cfg.create_room_category_id:
            return True
        rooms = await self.bot.db.list_voice_rooms(channel.guild.id)
        return any(int(room["channel_id"]) == channel.id for room in rooms)

    def _is_promotion_exempt_channel(
        self, channel: discord.abc.GuildChannel | discord.Thread
    ) -> bool:
        cfg = self.bot.config
        if channel.id in cfg.promotion_exempt_channel_ids:
            return True
        if isinstance(channel, discord.Thread) and channel.parent_id in cfg.promotion_exempt_channel_ids:
            return True
        cat = getattr(channel, "category", None)
        if cat is None and isinstance(channel, discord.Thread) and channel.parent:
            cat = channel.parent.category
        if cat and cat.id in cfg.promotion_exempt_category_ids:
            return True
        return self._is_exempt_channel(channel)

    def _is_exempt_member(self, member: discord.Member | discord.User) -> bool:
        if member.bot:
            return True
        if isinstance(member, discord.Member):
            perms = member.guild_permissions
            if perms.administrator or perms.manage_messages:
                return True
            exempt_roles = set(self.bot.config.moderation_exempt_role_ids)
            if exempt_roles and any(r.id in exempt_roles for r in member.roles):
                return True
        return False


    async def _build_referenced_payload(
        self, message: discord.Message
    ) -> dict[str, Any] | None:
        if not message.reference or not message.reference.message_id:
            return None
        ref = message.reference.resolved
        if not isinstance(ref, discord.Message):
            try:
                ref = await message.channel.fetch_message(message.reference.message_id)
            except (discord.Forbidden, discord.HTTPException):
                return None
        return {
            "id": str(ref.id),
            "author_id": str(ref.author.id),
            "author": ref.author.display_name,
            "content": (ref.content or "")[:500],
        }

    async def _enqueue_message(
        self,
        message: discord.Message,
        *,
        is_edit: bool = False,
        forum_title: str | None = None,
    ) -> None:
        if not message.guild:
            return
        if self._is_exempt_member(message.author):
            return
        if not await self.is_public_chat(message.channel):
            return
        if not self.bot.config.moderation_enabled or not self.bot.config.ai_moderation_enabled:
            return
        if isinstance(message.channel, VOICE_CHATS):
            await self._enqueue_voice_chat(message, is_edit=is_edit)
            return

        settings = await self.bot.db.get_guild_settings(message.guild.id)
        if not settings.get("ai_mod_enabled", 1):
            return
        if settings.get("mod_log_channel_id") == message.channel.id:
            return

        await self.context_store.ensure_seeded(message.channel, limit=12)

        content = re.sub(r"<a?:[a-zA-Z0-9_]{2,32}:\d{15,22}>", " ", message.content or "").strip()
        if not content and not forum_title and not words_written(message):
            return

        ref_payload = await self._build_referenced_payload(message)
        parent = message.channel.parent if isinstance(message.channel, discord.Thread) else None
        cat_name = (
            parent.category.name
            if parent and parent.category
            else (
                message.channel.category.name
                if isinstance(message.channel, discord.TextChannel) and message.channel.category
                else ""
            )
        )
        ch_type = (
            "forum"
            if isinstance(parent, discord.ForumChannel)
            else ("thread" if isinstance(message.channel, discord.Thread) else "text")
        )
        if forum_title is None and isinstance(parent, discord.ForumChannel) and message.id == message.channel.id:
            forum_title = message.channel.name

        event_stamp = int((message.edited_at or message.created_at).timestamp() * 1000)
        event_key = f"msg:{message.id}:{int(is_edit)}:{event_stamp}"

        # Include embed text for promotion scanning without breaking message content
        embed_texts = []
        for emb in message.embeds:
            for part in (emb.title, emb.description, getattr(emb.url, "strip", lambda: emb.url)()):
                if part:
                    embed_texts.append(str(part))
        if embed_texts and content:
            content_for_job = f"{content}\n" + "\n".join(embed_texts)
        elif embed_texts:
            content_for_job = "\n".join(embed_texts)
        else:
            content_for_job = content

        job = ModerationJob(
            kind="forum_thread" if forum_title else "message",
            guild_id=message.guild.id,
            channel_id=message.channel.id,
            message_id=message.id,
            author_id=message.author.id,
            author_name=message.author.display_name,
            content=content_for_job,
            is_edit=is_edit,
            forum_title=forum_title,
            thread_id=message.channel.id if isinstance(message.channel, discord.Thread) else None,
            channel_name=message.channel.name,
            category_name=cat_name,
            channel_type=ch_type,
            referenced_message=ref_payload,
            event_key=event_key,
            written=words_written(message, forum_title),
            # The word lists of the language check work without the AI.
            language_only=not self.groq.is_configured,
        )

        # Record in rolling channel context immediately
        if content or forum_title:
            self.context_store.add_message(
                message.channel.id,
                message_id=message.id,
                author_id=message.author.id,
                author_name=message.author.display_name,
                content=content or f"[Forum: {forum_title}]",
                reply_to_id=message.reference.message_id if message.reference else None,
            )
        self._put_in_queue(job)

    async def _enqueue_voice_chat(self, message: discord.Message, *, is_edit: bool) -> None:
        """Have the language of a message in a voice or stage chat checked."""
        channel = message.channel
        assert isinstance(channel, VOICE_CHATS) and message.guild is not None
        written = words_written(message)
        if not written or await self._is_own_room(channel):
            return
        settings = await self.bot.db.get_guild_settings(message.guild.id)
        if not settings.get("ai_mod_enabled", 1):
            return
        self._put_in_queue(
            ModerationJob(
                kind="message",
                guild_id=message.guild.id,
                channel_id=channel.id,
                message_id=message.id,
                author_id=message.author.id,
                author_name=message.author.display_name,
                content=message.content or "",
                is_edit=is_edit,
                channel_name=channel.name,
                category_name=channel.category.name if channel.category else "",
                channel_type="voice",
                written=written,
                language_only=True,
            )
        )

    def _put_in_queue(self, job: ModerationJob) -> None:
        try:
            self.queue.put_nowait(job)
        except asyncio.QueueFull:
            log.warning("AI moderation queue is full; dropping oldest check safely.")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild:
            return
        await self._enqueue_message(message, is_edit=False)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if after.author.bot or not after.guild:
            return
        if (
            before.content == after.content
            and len(before.embeds) == len(after.embeds)
        ):
            return
        await self._enqueue_message(after, is_edit=True)

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread) -> None:
        if not isinstance(thread.parent, discord.ForumChannel):
            return
        if self._is_exempt_channel(thread):
            return
        # Fetch starter message cleanly (may arrive shortly after thread_create)
        starter: discord.Message | None = thread.starter_message
        if starter is None:
            for _ in range(3):
                try:
                    starter = await thread.fetch_message(thread.id)
                    break
                except discord.NotFound:
                    await asyncio.sleep(0.5)
                except discord.HTTPException:
                    break
        if starter and not self._is_exempt_member(starter.author):
            await self._enqueue_message(starter, is_edit=False, forum_title=thread.name)

    @commands.Cog.listener()
    async def on_thread_update(self, before: discord.Thread, after: discord.Thread) -> None:
        if before.name == after.name or self._is_exempt_channel(after):
            return
        if isinstance(after.parent, discord.ForumChannel):
            try:
                starter = after.starter_message or await after.fetch_message(after.id)
            except discord.HTTPException:
                starter = None
            if starter and not self._is_exempt_member(starter.author):
                await self._enqueue_message(starter, is_edit=True, forum_title=after.name)
                return

        if not self._is_promotion_exempt_channel(after):
            owner = after.owner or after.guild.get_member(after.owner_id)
            await self._check_surface_promotion(
                guild=after.guild,
                member=owner if isinstance(owner, discord.Member) else None,
                text=after.name,
                source_type="thread_rename",
                object_id=str(after.id),
                event_key=f"promo:thread:{after.id}:{after.name}",
                revert_cb=lambda: after.edit(name=before.name, reason="Removed server promotion thread name"),
                channel_id=after.id,
            )

    async def _worker_loop(self) -> None:
        while True:
            job = await self.queue.get()
            try:
                await self._process_job(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Unexpected error in AI moderation worker for msg %s", job.message_id)
            finally:
                self.queue.task_done()

    async def _process_job(self, job: ModerationJob) -> None:
        guild = self.bot.get_guild(job.guild_id)
        if guild is None:
            return
        member = guild.get_member(job.author_id)
        if member is None:
            try:
                member = await guild.fetch_member(job.author_id)
            except discord.HTTPException:
                return
        if self._is_exempt_member(member):
            return

        settings = await self.bot.db.get_guild_settings(guild.id)
        if not settings.get("ai_mod_enabled", 1):
            return

        if job.language_only:
            await self._check_language(guild, member, job)
            return

        threshold = settings.get("ai_confidence_threshold") or self.bot.config.moderation_confidence_threshold
        sensitivity = settings.get("ai_sensitivity", "balanced")

        # 0. Strict Server Promotion Check (separate track, immediate delete)
        if self.bot.config.promotion_moderation_enabled:
            combined_promo_text = f"{job.forum_title or ''}\n{job.content}".strip()
            ch_obj = guild.get_channel_or_thread(job.channel_id)
            promo_exempt = ch_obj is not None and self._is_promotion_exempt_channel(ch_obj)
            if combined_promo_text and not promo_exempt:
                has_link, has_phrase, snippets = extract_promotion_candidates(
                    combined_promo_text, self.bot.config.own_server_invite_codes
                )
                if has_link or has_phrase:
                    ctx_msgs, _ = self.context_store.get_snapshot(
                        job.channel_id, exclude_message_id=job.message_id
                    )
                    promo_res = await self.groq.evaluate_promotion_intent(
                        text=combined_promo_text,
                        source_type=job.kind,
                        candidates=snippets,
                        context_messages=ctx_msgs,
                    )
                    if promo_res["verdict"] == "promote":
                        await self._enforce_promotion_message(
                            guild, member, job, promo_res["reason"], combined_promo_text
                        )
                        return
                    if promo_res["verdict"] == "unclear":
                        await self._handle_escalation_only(
                            guild,
                            member,
                            job,
                            ModerationDecision(
                                action="escalate",
                                severity=55,
                                category="unclear_server_promotion",
                                targeted_user=None,
                                reason=promo_res["reason"],
                                context_summary=f"Promotion candidate in #{job.channel_name}: {', '.join(snippets[:3])}",
                                confidence=promo_res["confidence"],
                                evidence=[str(job.message_id)],
                                source="promotion",
                            ),
                        )
                        # Already queued for human review; do not also run the
                        # generic text pass and double-notify staff.
                        return

        # English only. Decided by word lists; the model is asked about the few
        # messages that they cannot place.
        if await self._check_language(guild, member, job):
            return

        # Contextual text and forum evaluation.
        if not job.content and not job.forum_title:
            return

        context_msgs, summary_hint = self.context_store.get_snapshot(
            job.channel_id, exclude_message_id=job.message_id
        )

        # Who, if anyone, is this aimed at? Decided deterministically from the
        # mention list, the reply target and the names of people in the channel.
        participant_names = {
            str(entry.get("author") or ""): int(entry.get("author_id") or 0)
            for entry in context_msgs
            if entry.get("author") and entry.get("author_id")
        }
        ref = job.referenced_message or {}
        targeting = find_targets(
            job.content,
            reply_author_id=int(ref["author_id"]) if ref.get("author_id") else None,
            author_id=job.author_id,
            participant_names=participant_names,
        )

        # A message that addresses nobody in this server cannot be a threat
        # against anybody in it. Arguing that a profession, a government or a
        # historical regime deserves violence is debate, not misconduct -- so it
        # is allowed here without ever reaching the model.
        #
        # This applies to forum posts as well: "Should we kill all the lawyers?"
        # is a legitimate debate topic, not a threat.
        #
        # Two deterministic signals bypass the gate because they can cause real
        # harm with no addressee: real-world identifying details (doxxing) and
        # sexual language about minors. Both only route for evaluation and human
        # review; neither punishes on its own.
        scan_text = f"{job.forum_title or ''}\n{job.content}".strip()
        has_identifiers, identifier_kinds = contains_personal_identifiers(scan_text)
        minor_tripwire = child_safety_tripwire(scan_text)

        if (
            self.bot.config.conduct_requires_direct_target
            and not targeting.has_target
            and not has_identifiers
            and not minor_tripwire
        ):
            log.debug(
                "Message %s addresses no specific member (groups=%s, discussion=%s); "
                "allowed without an AI call",
                job.message_id,
                targeting.group_terms[:3],
                targeting.is_discussion_framed,
            )
            return

        targeting_payload = {
            "has_target": targeting.has_target,
            "detected_via": list(targeting.via),
            "target_names": list(targeting.target_names),
            "group_terms": list(targeting.group_terms),
            "is_discussion_framed": targeting.is_discussion_framed,
            "personal_identifiers_present": list(identifier_kinds),
            "minor_safety_review_requested": minor_tripwire,
        }
        target_payload = {
            "id": str(job.message_id),
            "author_id": str(job.author_id),
            "author": job.author_name,
            "forum_title": job.forum_title,
            "content": job.content[:1800],
        }
        decision = await self.groq.evaluate_text_context(
            channel_name=job.channel_name,
            category_name=job.category_name,
            channel_type=job.channel_type,
            context_messages=context_msgs,
            target_message=target_payload,
            referenced_message=job.referenced_message,
            forum_title=job.forum_title,
            context_summary_hint=summary_hint,
            sensitivity=sensitivity,
            confidence_threshold=threshold,
            is_edit=job.is_edit,
            targeting=targeting_payload,
            only_direct_threats=self.bot.config.auto_action_only_direct_threats,
        )

        if decision.error:
            # Fail OPEN and log to AI_REVIEW_LOG_CHANNEL_ID
            await post_mod_log_embed(
                self.bot,
                guild,
                target=member,
                action_label="ai_api_fail_open",
                category=decision.category,
                explanation=decision.reason,
                context_summary=f"Message allowed safely due to AI error: {decision.error}",
                severity=0,
                confidence=0.0,
                channel_id=job.channel_id,
                message_id=job.message_id,
                evidence=str(job.message_id),
                dm_delivered=None,
                log_type="ai_review",
            )
            return

        if decision.action == "allow":
            return
        if decision.action == "escalate":
            await self._handle_escalation_only(guild, member, job, decision)
            return

        will_delete = decision.action in ("delete_warn", "mute_recommendation")
        removed_label = (
            f"Forum post `{job.forum_title}`"
            if (job.kind == "forum_thread" and will_delete)
            else (f"Message in <#{job.channel_id}>" if will_delete else None)
        )
        await self._enforce_decision(
            guild,
            member,
            job,
            decision,
            removed_item_label=removed_label,
            log_type="warning",
            dm_kind="warning",
            # An abusive forum post is the whole thread and stays visible in the
            # channel list, so it is removed at once rather than after the
            # grace period used for ordinary chat messages.
            immediate_delete=job.kind == "forum_thread",
        )

    def _already_checked(self, message_id: int, text: str) -> bool:
        """Whether the same words of this message were checked before."""
        if self._language_checked.get(message_id) == text:
            return True
        self._language_checked[message_id] = text
        self._language_checked.move_to_end(message_id)
        while len(self._language_checked) > LANGUAGE_MEMORY:
            self._language_checked.popitem(last=False)
        return False

    def _language_places(self, guild: discord.Guild) -> str:
        """Where other languages are welcome, as links to click."""
        cfg = self.bot.config
        places = [
            channel.mention
            for channel_id in (
                *cfg.additional_language_channel_ids,
                *cfg.allowed_language_channel_ids,
                cfg.additional_language_forum_id,
            )
            if channel_id and (channel := guild.get_channel(channel_id)) is not None
        ]
        if len(places) > 1:
            return f"{', '.join(places[:-1])} and {places[-1]}"
        return places[0] if places else ""

    async def _check_language(
        self, guild: discord.Guild, member: discord.Member, job: ModerationJob
    ) -> bool:
        """Remove a message that is not in English. True when it was removed."""
        cfg = self.bot.config
        text = job.written or job.content
        if not cfg.english_only_enabled or not text:
            return False
        channel = guild.get_channel_or_thread(job.channel_id)
        if channel is not None and self._is_language_allowed_channel(channel):
            return False
        if self._already_checked(job.message_id, text):
            return False

        verdict = detect_language(text)
        language, confidence, found_by = verdict.language, verdict.confidence, "word lists"
        if verdict.needs_ai:
            if not cfg.language_detection_use_ai:
                return False
            answer = await self.groq.evaluate_language(text)
            if answer["is_english"]:
                return False
            confidence, found_by = answer["confidence"], "AI"
            # The name goes into a public notice, so it may only be a name.
            named = LANGUAGE_NAME_RE.fullmatch(answer["detected_language"])
            language = named[0] if named else "another language"
        elif verdict.is_english:
            return False
        if confidence < cfg.language_min_confidence:
            return False

        places = self._language_places(guild)
        member_text = f"This server is English only. Your message was in {language}, so it is removed."
        if places:
            member_text += f" You can use other languages in {places}"
            hub = guild.get_channel(cfg.create_room_hub_channel_id or 0)
            member_text += f", and in a room that you open with {hub.mention}." if hub is not None else "."
        words = f" Words: {', '.join(verdict.marker_hits[:6])}." if verdict.marker_hits else ""
        await self._enforce_decision(
            guild,
            member,
            job,
            ModerationDecision(
                action="delete_warn",
                severity=45,
                category=f"non_english:{language}",
                targeted_user=None,
                reason=f"This server is English only. The message was in {language}, so it was removed.",
                context_summary=(
                    f"#{job.channel_name} is English only. Recognised as {language} by {found_by}, "
                    f"{confidence:.0%} sure.{words}"
                ),
                confidence=confidence,
                evidence=[str(job.message_id)],
                source="language",
            ),
            removed_item_label=f"Non-English ({language}) message in <#{job.channel_id}>",
            log_type="language",
            dm_kind="language",
            immediate_delete=False,
            # One warning for one message, however often it is edited.
            event_key=f"language:{job.message_id}",
            member_text=member_text,
            message_content=text,
        )
        return True

    async def _handle_escalation_only(
        self,
        guild: discord.Guild,
        member: discord.Member,
        job: ModerationJob,
        decision: ModerationDecision,
    ) -> None:
        dedup_key = f"escalate:{job.event_key}:{decision.category}"
        if not await self.bot.db.claim_event_once(dedup_key):
            return

        evidence_str = ", ".join(decision.evidence) or str(job.message_id)
        log_id = await self.bot.db.log_moderation_event(
            guild_id=guild.id,
            user_id=member.id,
            username=str(member),
            action="escalate",
            category=decision.category,
            reason=decision.reason,
            context_summary=decision.context_summary,
            severity=decision.severity,
            confidence=decision.confidence,
            channel_id=job.channel_id,
            message_id=job.message_id,
            evidence=evidence_str,
            dm_delivered=None,
            log_type="ai_review",
            status="escalated",
        )
        await post_mod_log_embed(
            self.bot,
            guild,
            target=member,
            action_label="escalate",
            category=decision.category,
            explanation=decision.reason,
            context_summary=decision.context_summary,
            severity=decision.severity,
            confidence=decision.confidence,
            channel_id=job.channel_id,
            message_id=job.message_id,
            message_content=job.content,
            evidence=evidence_str,
            dm_delivered=None,
            log_id=log_id,
            log_type="ai_review",
            view=build_escalation_view(log_id),
        )

    async def _enforce_promotion_message(
        self,
        guild: discord.Guild,
        member: discord.Member,
        job: ModerationJob,
        reason: str,
        excerpt: str,
    ) -> None:
        ch = guild.get_channel_or_thread(job.channel_id)
        deleted_label = f"Message `{job.message_id}` in <#{job.channel_id}>"
        if job.kind == "forum_thread" and isinstance(ch, discord.Thread):
            try:
                await ch.delete(reason=f"Server promotion: {reason[:150]}")
                deleted_label = f"Forum post `{job.forum_title}`"
            except discord.HTTPException as exc:
                await post_bot_log(
                    self.bot,
                    guild,
                    title="⚠️ Promotion Thread Delete Failed",
                    description=f"Failed to delete forum thread `{ch.id}`: {exc}",
                )
        elif isinstance(ch, (discord.TextChannel, discord.Thread)):
            try:
                msg = await ch.fetch_message(job.message_id)
                await msg.delete()
            except discord.NotFound:
                pass
            except discord.HTTPException as exc:
                await post_bot_log(
                    self.bot,
                    guild,
                    title="⚠️ Promotion Message Delete Failed",
                    description=f"Failed to delete message `{job.message_id}`: {exc}",
                )
        bot_id = self.bot.user.id if self.bot.user else 0
        await apply_escalation_punishments(
            self.bot,
            guild,
            member,
            moderator_id=bot_id,
            reason=reason,
            explanation=reason,
            category="server_promotion",
            severity=90,
            confidence=1.0,
            channel_id=job.channel_id,
            message_id=job.message_id,
            message_content=excerpt,
            evidence=str(job.message_id),
            event_key=f"promo:msg:{job.message_id}",
            removed_item_desc=deleted_label,
            context_summary="Server promotion in a member message.",
            action_label="auto_warning",
            log_type="promotion",
        )


    async def _enforce_decision(
        self,
        guild: discord.Guild,
        member: discord.Member,
        job: ModerationJob,
        decision: ModerationDecision,
        *,
        removed_item_label: str | None = None,
        log_type: str = "warning",
        dm_kind: str = "warning",
        immediate_delete: bool = False,
        event_key: str | None = None,
        member_text: str | None = None,
        message_content: str | None = None,
    ) -> None:
        will_delete = decision.action in ("delete_warn", "mute_recommendation")
        delay_secs = 0
        actual_removed: str | None = None

        if will_delete:
            if immediate_delete or self.bot.config.text_violation_delete_delay_seconds == 0:
                deleted_ok = False
                delete_err: str | None = None
                ch = guild.get_channel_or_thread(job.channel_id)
                if job.kind == "forum_thread" and isinstance(ch, discord.Thread):
                    try:
                        await ch.delete(reason=f"AI Mod ({decision.category}): {decision.reason[:180]}")
                        deleted_ok = True
                    except discord.HTTPException as exc:
                        delete_err = str(exc)
                elif isinstance(ch, CHATS):
                    try:
                        msg = await ch.fetch_message(job.message_id)
                        await msg.delete()
                        deleted_ok = True
                    except discord.NotFound:
                        deleted_ok = True
                    except discord.HTTPException as exc:
                        delete_err = str(exc)
                actual_removed = (
                    removed_item_label
                    if deleted_ok
                    else (f"{removed_item_label} (delete failed: {delete_err})" if delete_err else None)
                )
            else:
                delay_secs = self.bot.config.text_violation_delete_delay_seconds
                actual_removed = f"{removed_item_label} (scheduled deletion in {delay_secs}s)"

        evidence_str = ", ".join(decision.evidence) or str(job.message_id)
        bot_id = self.bot.user.id if self.bot.user else 0

        await apply_escalation_punishments(
            self.bot,
            guild,
            member,
            moderator_id=bot_id,
            reason=f"[{decision.category}] {decision.reason[:220]}",
            explanation=decision.reason,
            category=decision.category,
            severity=decision.severity,
            confidence=decision.confidence,
            channel_id=job.channel_id,
            message_id=job.message_id,
            evidence=evidence_str,
            message_content=message_content,
            event_key=event_key or f"enforce:{job.event_key}",
            removed_item_desc=actual_removed,
            context_summary=decision.context_summary,
            action_label=decision.action,
            log_type=log_type,
            dm_kind=dm_kind,
            delay_delete_seconds=delay_secs,
            member_text=member_text,
        )

    # ------------------------------------------------------------------
    # Non-Message Server Promotion Listeners (Channels, Events, Nicknames)
    # ------------------------------------------------------------------

    async def _check_surface_promotion(
        self,
        *,
        guild: discord.Guild,
        member: discord.Member | None,
        text: str,
        source_type: str,
        object_id: str,
        event_key: str,
        revert_cb,
        channel_id: int | None = None,
    ) -> None:
        if not self.bot.config.promotion_moderation_enabled or not text.strip():
            return
        if member and self._is_exempt_member(member):
            return
        has_link, has_phrase, snippets = extract_promotion_candidates(
            text, self.bot.config.own_server_invite_codes
        )
        if not (has_link or has_phrase):
            return
        res = await self.groq.evaluate_promotion_intent(
            text=text, source_type=source_type, candidates=snippets
        )
        if res["verdict"] == "unclear":
            await post_mod_log_embed(
                self.bot,
                guild,
                target=member,
                action_label="escalate",
                category="unclear_server_promotion",
                explanation=res["reason"],
                context_summary=f"Surface: {source_type} (`{object_id}`)",
                severity=50,
                confidence=res["confidence"],
                channel_id=channel_id,
                message_id=None,
                evidence=text[:250],
                dm_delivered=None,
                log_type="ai_review",
            )
            return
        if res["verdict"] != "promote":
            return

        try:
            await revert_cb()
        except discord.HTTPException as exc:
            await post_bot_log(
                self.bot,
                guild,
                title="⚠️ Promotion Surface Revert Failed",
                description=f"Could not revert `{source_type}` `{object_id}`: {exc}",
            )

        if member is not None:
            bot_id = self.bot.user.id if self.bot.user else 0
            await apply_escalation_punishments(
                self.bot,
                guild,
                member,
                moderator_id=bot_id,
                reason=res["reason"],
                explanation=res["reason"],
                category="server_promotion",
                severity=90,
                confidence=res["confidence"],
                event_key=event_key,
                channel_id=channel_id,
                message_id=None,
                message_content=None,
                removed_item_desc=f"{source_type} (`{object_id}`)",
                context_summary=f"Server promotion in {source_type}.",
                action_label="auto_warning",
                log_type="promotion",
            )

    @commands.Cog.listener()
    async def on_guild_channel_update(
        self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel
    ) -> None:
        if self._is_promotion_exempt_channel(after):
            return
        changed_parts = []
        if before.name != after.name:
            changed_parts.append(after.name)
        if isinstance(after, discord.StageChannel) and getattr(before, "topic", None) != after.topic:
            if after.topic:
                changed_parts.append(after.topic)
        if not changed_parts:
            return

        async def _revert() -> None:
            kwargs: dict[str, Any] = {"reason": "Removed server promotion text"}
            if before.name != after.name:
                kwargs["name"] = before.name
            if isinstance(after, discord.StageChannel) and getattr(before, "topic", None) != after.topic:
                kwargs["topic"] = getattr(before, "topic", None)
            await after.edit(**kwargs)

        await self._check_surface_promotion(
            guild=after.guild,
            member=None,
            text="\n".join(changed_parts),
            source_type="channel_update",
            object_id=str(after.id),
            event_key=f"promo:chan:{after.id}:{hash(tuple(changed_parts))}",
            revert_cb=_revert,
            channel_id=after.id,
        )

    @commands.Cog.listener()
    async def on_scheduled_event_create(self, event: discord.ScheduledEvent) -> None:
        text = f"{event.name}\n{event.description or ''}\n{event.location or ''}"
        creator = event.creator or (event.guild.get_member(event.creator_id) if event.creator_id else None)
        await self._check_surface_promotion(
            guild=event.guild,
            member=creator if isinstance(creator, discord.Member) else None,
            text=text,
            source_type="scheduled_event",
            object_id=str(event.id),
            event_key=f"promo:event:{event.id}:create",
            revert_cb=lambda: event.delete(reason="Removed server promotion event"),
        )

    @commands.Cog.listener()
    async def on_scheduled_event_update(
        self, before: discord.ScheduledEvent, after: discord.ScheduledEvent
    ) -> None:
        text = f"{after.name}\n{after.description or ''}\n{after.location or ''}"
        creator = after.creator or (after.guild.get_member(after.creator_id) if after.creator_id else None)
        await self._check_surface_promotion(
            guild=after.guild,
            member=creator if isinstance(creator, discord.Member) else None,
            text=text,
            source_type="scheduled_event",
            object_id=str(after.id),
            event_key=f"promo:event:{after.id}:{hash(text)}",
            revert_cb=lambda: after.delete(reason="Removed server promotion event"),
        )

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if not self.bot.config.promotion_scan_nicknames:
            return
        if before.display_name == after.display_name:
            return
        await self._check_surface_promotion(
            guild=after.guild,
            member=after,
            text=after.display_name,
            source_type="member_nickname",
            object_id=str(after.id),
            event_key=f"promo:nick:{after.id}:{after.display_name}",
            revert_cb=lambda: after.edit(nick=before.nick, reason="Removed server promotion nickname"),
        )

    # ------------------------------------------------------------------
    # Slash Commands & Buttons
    # ------------------------------------------------------------------

    @app_commands.command(name="status", description="View automated text moderation status and controls")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def aimod_status(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        view = AIConfigView(self, interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(
            embed=await view.build_embed(), view=view, ephemeral=True
        )

    @app_commands.command(name="config", description="Configure text moderation settings and the log channel")
    @app_commands.describe(
        enabled="Enable or disable automated text moderation in this server",
        sensitivity="Calibration level (lenient, balanced, strict)",
        confidence_threshold="Minimum review confidence (0.50 to 0.99) before automatic action",
        mod_log_channel="Channel for moderation logs and escalation review buttons",
    )
    @app_commands.choices(
        sensitivity=[
            app_commands.Choice(name="Lenient (debate-first)", value="lenient"),
            app_commands.Choice(name="Balanced (recommended)", value="balanced"),
            app_commands.Choice(name="Strict", value="strict"),
        ]
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def aimod_config(
        self,
        interaction: discord.Interaction,
        enabled: bool | None = None,
        sensitivity: app_commands.Choice[str] | None = None,
        confidence_threshold: app_commands.Range[float, 0.5, 0.99] | None = None,
        mod_log_channel: discord.TextChannel | None = None,
    ) -> None:
        assert interaction.guild_id is not None
        updates: dict[str, Any] = {}
        if enabled is not None:
            updates["ai_mod_enabled"] = int(enabled)
        if sensitivity is not None:
            updates["ai_sensitivity"] = sensitivity.value
        if confidence_threshold is not None:
            updates["ai_confidence_threshold"] = float(confidence_threshold)
        if mod_log_channel is not None:
            updates["mod_log_channel_id"] = mod_log_channel.id

        if updates:
            await self.bot.db.update_guild_settings(interaction.guild_id, **updates)

        view = AIConfigView(self, interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(
            embed=await view.build_embed(), view=view, ephemeral=True
        )

    @app_commands.command(
        name="scan_history",
        description="Load recent channel history for contextual text moderation",
    )
    @app_commands.describe(
        channel="Channel to seed context from (defaults to current channel)",
        limit="Number of recent messages to load (5-50)",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def aimod_scan_history(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        limit: app_commands.Range[int, 5, 50] = 20,
    ) -> None:
        target = channel or interaction.channel
        if not isinstance(target, (discord.TextChannel, discord.Thread)):
            await interaction.response.send_message(
                "Please select an accessible text channel or thread.", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)
        # Clear seeded marker to allow fresh re-seed
        self.context_store._seeded.discard(target.id)
        count = await self.context_store.ensure_seeded(target, limit=limit)
        embed = make_embed(
            title="📥 Conversation Context Initialized",
            description=(
                f"Loaded **{count}** accessible historical message(s) from {target.mention} "
                "into the moderation context window."
            ),
            color=Colors.SUCCESS,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(
        name="test",
        description="Review sample text without applying a moderation action",
    )
    @app_commands.describe(
        message_text="Sample message to evaluate",
        prior_context="Optional prior conversation context line",
    )
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def aimod_test(
        self,
        interaction: discord.Interaction,
        message_text: app_commands.Range[str, 1, 1000],
        prior_context: app_commands.Range[str, 1, 500] | None = None,
    ) -> None:
        assert interaction.guild_id is not None
        await interaction.response.defer(ephemeral=True)

        settings = await self.bot.db.get_guild_settings(interaction.guild_id)
        ctx_list = (
            [{"id": "0", "author_id": "0", "author": "Member1", "content": prior_context, "reply_to": None}]
            if prior_context
            else []
        )

        # Show the deterministic layer first; it decides most real messages.
        lang = detect_language(message_text)
        targeting = find_targets(
            message_text,
            author_id=interaction.user.id,
            participant_names={"Member1": 1} if prior_context else None,
        )
        has_identifiers, identifier_kinds = contains_personal_identifiers(message_text)
        minor_tripwire = child_safety_tripwire(message_text)

        rules_lines = [
            f"**Language:** `{lang.language}` • english=`{lang.is_english}` • "
            f"confidence `{lang.confidence:.2f}` • via `{lang.method}`",
            f"**Specific person addressed:** `{targeting.has_target}`"
            + (f" (via {', '.join(targeting.via)})" if targeting.via else ""),
            f"**Group/abstract terms:** `{', '.join(targeting.group_terms[:5]) or 'none'}`",
            f"**Framed as discussion/hypothetical:** `{targeting.is_discussion_framed}`",
            f"**Personal identifiers:** `{', '.join(identifier_kinds) or 'none'}`",
            f"**Minor-safety review trip-wire:** `{minor_tripwire}`",
        ]

        gated_out = (
            self.bot.config.conduct_requires_direct_target
            and not targeting.has_target
            and not has_identifiers
            and not minor_tripwire
        )
        if gated_out:
            embed = make_embed(
                title="🧪 Moderation Dry-Run — `allow` (no AI call)",
                description=(
                    "\n".join(rules_lines)
                    + "\n\n**Outcome:** allowed by the deterministic rules. No specific person "
                    "is addressed, so this cannot be a directed attack and the model was never "
                    "consulted."
                ),
                color=Colors.SUCCESS,
                footer="Dry-run only: no warning, deletion, or log entry was applied.",
            )
            await interaction.followup.send(embed=embed, ephemeral=True)
            return

        decision = await self.groq.evaluate_text_context(
            channel_name=getattr(interaction.channel, "name", "test"),
            category_name="DRY_RUN",
            channel_type="text",
            context_messages=ctx_list,
            target_message={
                "id": "dry_run",
                "author_id": str(interaction.user.id),
                "author": interaction.user.display_name,
                "content": message_text,
            },
            sensitivity=settings.get("ai_sensitivity", "balanced"),
            confidence_threshold=settings.get("ai_confidence_threshold"),
            targeting={
                "has_target": targeting.has_target,
                "detected_via": list(targeting.via),
                "target_names": list(targeting.target_names),
                "group_terms": list(targeting.group_terms),
                "is_discussion_framed": targeting.is_discussion_framed,
                "personal_identifiers_present": list(identifier_kinds),
                "minor_safety_review_requested": minor_tripwire,
            },
            only_direct_threats=self.bot.config.auto_action_only_direct_threats,
        )
        color = (
            Colors.SUCCESS
            if decision.action == "allow"
            else (Colors.INFO if decision.action == "escalate" else Colors.DANGER)
        )
        embed = make_embed(
            title=f"🧪 Moderation Dry-Run — `{decision.action}`",
            description=(
                "\n".join(rules_lines)
                + f"\n\n**Model:** `{decision.model_used}`\n"
                f"**Category:** `{decision.category}` • **Severity:** `{decision.severity}/100` • "
                f"**Confidence:** `{decision.confidence:.2f}`\n"
                f"**Topic discussion:** `{decision.is_topic_discussion}` • "
                f"**Banter:** `{decision.is_joke_or_banter}`\n"
                f"**Targeted person:** `{decision.targeted_user or 'None'}`\n"
                f"**Reason:** {decision.reason}\n"
                f"**Context summary:** {decision.context_summary or '—'}"
            ),
            color=color,
            footer="Dry-run only: no warning, deletion, or log entry was applied.",
        )
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(AIModerationCog(bot))
