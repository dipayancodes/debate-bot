"""AI-powered contextual text, forum, and visual moderation cog using Groq."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.embeds import Colors, make_embed
from utils.groq_moderator import GroqModerator, ModerationDecision
from utils.mod_actions import apply_escalation_punishments, post_mod_log_embed

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.ai_cog")

CUSTOM_EMOJI_RE = re.compile(r"<(a?):([a-zA-Z0-9_]{2,32}):(\d{15,22})>")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".apng")
EXEMPT_CHANNEL_NAMES = frozenset({"mod-log", "bot-logs", "moderator-chat", "staff-chat"})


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
    visual_items: tuple[tuple[str, str, str], ...] = ()  # (media_kind, filename, url)
    event_key: str = ""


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
        attachment_notes: list[str] | None = None,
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
            "attachments": attachment_notes or [],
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
                    if not msg.author.bot and (msg.content or msg.attachments):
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
                    attachment_notes=[a.filename for a in msg.attachments],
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

        override_secs = 86400 if self.action == "mute24" else 0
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
            override_timeout_seconds=override_secs,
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
            "mute24", log_id, label="Mute 24h", emoji="🔇", style=discord.ButtonStyle.danger, disabled=disabled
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
                f"**Vision Model:** `{groq.active_vision_model}`\n"
                f"**Sensitivity:** `{sensitivity}` • **Confidence Threshold:** `{threshold:.2f}`\n"
                f"**Mod Log Channel:** {f'<#{mod_ch}>' if mod_ch else '*Not set*'}\n"
                f"**Escalation Rules:** `{self.cog.bot.config.warnings_before_mute}` warnings → mute "
                f"(`{self.cog.bot.config.first_mute_duration_hours}h–{self.cog.bot.config.max_mute_duration_hours}h`), "
                f"`{self.cog.bot.config.mutes_before_ban}` mutes → ban\n\n"
                f"**Queue & Cache Telemetry:**\n"
                f"Queue Size: `{self.cog.queue.qsize()}` • Text Calls: `{groq.stats['text_calls']}` • "
                f"Vision Calls: `{groq.stats['vision_calls']}` • Cache Hits: `{groq.stats['cache_hits']}` • "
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
    group_name="aimod",
    description="AI-powered contextual, forum, and visual moderation controls",
):
    """Background listeners, worker queue, and slash commands for Groq AI moderation."""

    def __init__(self, bot: DebateBot, groq: GroqModerator | None = None) -> None:
        self.bot = bot
        self.groq = groq or GroqModerator(bot.config)
        self.context_store = ChannelContextStore(
            maxlen=bot.config.ai_context_window_messages
        )
        self.queue: asyncio.Queue[ModerationJob] = asyncio.Queue(maxsize=500)
        self._workers: list[asyncio.Task[None]] = []

    async def cog_load(self) -> None:
        await self.groq.start()
        for idx in range(3):
            self._workers.append(
                asyncio.create_task(self._worker_loop(), name=f"ai_mod_worker_{idx}")
            )

    async def cog_unload(self) -> None:
        for task in self._workers:
            task.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        await self.groq.close()

    def _is_exempt_channel(self, channel: discord.abc.GuildChannel | discord.Thread) -> bool:
        name = (getattr(channel, "name", "") or "").casefold()
        if name in EXEMPT_CHANNEL_NAMES:
            return True
        cat = getattr(channel, "category", None)
        if cat is None and isinstance(channel, discord.Thread) and channel.parent:
            cat = channel.parent.category
        if cat and cat.name.casefold() == "staff":
            return True
        return False

    def _is_exempt_member(self, member: discord.Member | discord.User) -> bool:
        if member.bot:
            return True
        if isinstance(member, discord.Member):
            perms = member.guild_permissions
            return perms.administrator or perms.manage_messages
        return False

    def _collect_visual_items(self, message: discord.Message) -> tuple[tuple[str, str, str], ...]:
        items: list[tuple[str, str, str]] = []
        seen_urls: set[str] = set()

        for att in message.attachments:
            ctype = (att.content_type or "").lower()
            fname = att.filename.lower()
            if ctype.startswith("image/") or fname.endswith(IMAGE_EXTS):
                if att.url not in seen_urls:
                    seen_urls.add(att.url)
                    kind = "gif" if fname.endswith(".gif") or "gif" in ctype else "image"
                    items.append((kind, att.filename, att.url))

        for emb in message.embeds:
            for url_obj, label in ((emb.image, "embed_image"), (emb.thumbnail, "embed_thumbnail")):
                url = getattr(url_obj, "url", None)
                if url and url not in seen_urls:
                    seen_urls.add(url)
                    kind = "gif" if ".gif" in url.lower() else label
                    items.append((kind, url.rsplit("/", 1)[-1].split("?")[0] or "embed", url))

        for sticker in message.stickers:
            if sticker.format in (
                discord.StickerFormatType.png,
                discord.StickerFormatType.apng,
                discord.StickerFormatType.gif,
            ):
                if sticker.url not in seen_urls:
                    seen_urls.add(sticker.url)
                    items.append(("sticker", f"{sticker.name}.{sticker.format.name}", sticker.url))

        # Inspect custom server emojis in text (up to 3 unique per message)
        emoji_matches = CUSTOM_EMOJI_RE.findall(message.content or "")
        for anim, ename, eid in emoji_matches[:3]:
            ext = "gif" if anim else "png"
            eurl = f"https://cdn.discordapp.com/emojis/{eid}.{ext}?size=128"
            if eurl not in seen_urls:
                seen_urls.add(eurl)
                items.append(("custom_emoji", f"{ename}.{ext}", eurl))

        return tuple(items)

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
        if not isinstance(message.channel, (discord.TextChannel, discord.Thread)):
            return
        if self._is_exempt_channel(message.channel):
            return
        if not self.bot.config.moderation_enabled or not self.bot.config.ai_moderation_enabled:
            return

        settings = await self.bot.db.get_guild_settings(message.guild.id)
        if not settings.get("ai_mod_enabled", 1):
            return
        if settings.get("mod_log_channel_id") == message.channel.id:
            return

        await self.context_store.ensure_seeded(message.channel, limit=12)

        visual_items = self._collect_visual_items(message)
        content = (message.content or "").strip()
        if not content and not visual_items and not forum_title:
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

        job = ModerationJob(
            kind="forum_thread" if forum_title else "message",
            guild_id=message.guild.id,
            channel_id=message.channel.id,
            message_id=message.id,
            author_id=message.author.id,
            author_name=message.author.display_name,
            content=content,
            is_edit=is_edit,
            forum_title=forum_title,
            thread_id=message.channel.id if isinstance(message.channel, discord.Thread) else None,
            channel_name=message.channel.name,
            category_name=cat_name,
            channel_type=ch_type,
            referenced_message=ref_payload,
            visual_items=visual_items,
            event_key=event_key,
        )

        # Record in rolling channel context immediately
        self.context_store.add_message(
            message.channel.id,
            message_id=message.id,
            author_id=message.author.id,
            author_name=message.author.display_name,
            content=content or (f"[Forum: {forum_title}]" if forum_title else ""),
            reply_to_id=message.reference.message_id if message.reference else None,
            attachment_notes=[f"{k}:{fn}" for k, fn, _ in visual_items],
        )

        if not self.groq.is_configured:
            return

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
            and len(before.attachments) == len(after.attachments)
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
        if not isinstance(after.parent, discord.ForumChannel):
            return
        if before.name == after.name or self._is_exempt_channel(after):
            return
        try:
            starter = after.starter_message or await after.fetch_message(after.id)
        except discord.HTTPException:
            return
        if starter and not self._is_exempt_member(starter.author):
            await self._enqueue_message(starter, is_edit=True, forum_title=after.name)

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

        threshold = settings.get("ai_confidence_threshold") or self.bot.config.moderation_confidence_threshold
        sensitivity = settings.get("ai_sensitivity", "balanced")

        # 1. Visual Moderation first (strict on explicit/gore media)
        for media_kind, filename, url in job.visual_items:
            raw_bytes = await self.groq.download_media(url)
            if raw_bytes is None:
                # Could not download/inspect -> escalate rather than guessing
                await self._handle_escalation_only(
                    guild,
                    member,
                    job,
                    ModerationDecision(
                        action="escalate",
                        severity=40,
                        category="uninspectable_media",
                        targeted_user=None,
                        reason=f"Could not download {media_kind} ({filename}) for automated visual inspection.",
                        context_summary=f"Media posted in #{job.channel_name}.",
                        confidence=0.5,
                        evidence=[str(job.message_id)],
                        source="vision",
                    ),
                )
                continue

            v_decision = await self.groq.evaluate_visual_bytes(
                raw_bytes,
                media_kind=media_kind,
                filename=filename,
                message_id=job.message_id,
                author_name=job.author_name,
                caption_text=job.content,
                confidence_threshold=threshold,
            )
            if v_decision.action in ("delete_warn", "warn", "mute_recommendation"):
                await self._enforce_decision(
                    guild,
                    member,
                    job,
                    v_decision,
                    removed_item_label=f"{media_kind} (`{filename}`)",
                )
                return  # Message/thread removed; stop further checks on it
            if v_decision.action == "escalate":
                await self._handle_escalation_only(guild, member, job, v_decision)

        # 2. Contextual Text & Forum Evaluation
        if not job.content and not job.forum_title:
            return

        context_msgs, summary_hint = self.context_store.get_snapshot(
            job.channel_id, exclude_message_id=job.message_id
        )
        target_payload = {
            "id": str(job.message_id),
            "author_id": str(job.author_id),
            "author": job.author_name,
            "forum_title": job.forum_title,
            "content": job.content[:1800],
            "attachments": [f"{k}:{fn}" for k, fn, _ in job.visual_items],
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
        )

        if decision.action == "allow":
            return
        if decision.action == "escalate":
            await self._handle_escalation_only(guild, member, job, decision)
            return

        removed_label = (
            f"Forum post `{job.forum_title}`"
            if (job.kind == "forum_thread" and decision.action in ("delete_warn", "mute_recommendation"))
            else (
                f"Message in <#{job.channel_id}>"
                if decision.action in ("delete_warn", "mute_recommendation")
                else None
            )
        )
        await self._enforce_decision(
            guild, member, job, decision, removed_item_label=removed_label
        )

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
            evidence=evidence_str,
            dm_delivered=None,
            log_id=log_id,
            view=build_escalation_view(log_id),
        )

    async def _enforce_decision(
        self,
        guild: discord.Guild,
        member: discord.Member,
        job: ModerationJob,
        decision: ModerationDecision,
        *,
        removed_item_label: str | None = None,
    ) -> None:
        # Delete offending content if delete_warn or mute_recommendation
        deleted_ok = False
        delete_err: str | None = None
        if decision.action in ("delete_warn", "mute_recommendation"):
            ch = guild.get_channel_or_thread(job.channel_id)
            if job.kind == "forum_thread" and isinstance(ch, discord.Thread):
                try:
                    await ch.delete(reason=f"AI Mod ({decision.category}): {decision.reason[:180]}")
                    deleted_ok = True
                except discord.HTTPException as exc:
                    delete_err = str(exc)
            elif isinstance(ch, (discord.TextChannel, discord.Thread)):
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
            event_key=f"enforce:{job.event_key}",
            removed_item_desc=actual_removed,
            context_summary=decision.context_summary,
            action_label=decision.action,
            override_timeout_seconds=(
                decision.recommended_timeout
                if decision.action == "mute_recommendation"
                else 0
            ),
        )

    # ------------------------------------------------------------------
    # Slash Commands & Buttons
    # ------------------------------------------------------------------

    @app_commands.command(name="status", description="View Groq AI moderation status, models, and live controls")
    @app_commands.checks.has_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def aimod_status(self, interaction: discord.Interaction) -> None:
        assert interaction.guild_id is not None
        view = AIConfigView(self, interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(
            embed=await view.build_embed(), view=view, ephemeral=True
        )

    @app_commands.command(name="config", description="Configure AI moderation threshold, sensitivity, and log channel")
    @app_commands.describe(
        enabled="Enable or disable AI moderation in this server",
        sensitivity="Calibration level (lenient, balanced, strict)",
        confidence_threshold="Minimum AI confidence (0.50 to 0.99) before auto-punishing",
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
        description="Initialize AI conversation context from accessible channel history",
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
                "into the AI moderation context window."
            ),
            color=Colors.SUCCESS,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @app_commands.command(
        name="test",
        description="Dry-run Groq AI moderation on sample text (no punishment applied)",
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
            [{"id": "0", "author_id": "0", "author": "Member1", "content": prior_context, "reply_to": None, "attachments": []}]
            if prior_context
            else []
        )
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
                "attachments": [],
            },
            sensitivity=settings.get("ai_sensitivity", "balanced"),
            confidence_threshold=settings.get("ai_confidence_threshold"),
        )
        color = (
            Colors.SUCCESS
            if decision.action == "allow"
            else (Colors.INFO if decision.action == "escalate" else Colors.DANGER)
        )
        embed = make_embed(
            title=f"🧪 AI Moderation Dry-Run — `{decision.action}`",
            description=(
                f"**Model:** `{decision.model_used}`\n"
                f"**Category:** `{decision.category}` • **Severity:** `{decision.severity}/100` • "
                f"**Confidence:** `{decision.confidence:.2f}`\n"
                f"**Targeted User:** `{decision.targeted_user or 'None'}`\n"
                f"**Reason:** {decision.reason}\n"
                f"**Context Summary:** {decision.context_summary or '—'}"
            ),
            color=color,
            footer="Dry-run only: no warning, deletion, or log entry was applied.",
        )
        await interaction.followup.send(embed=embed, ephemeral=True)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(AIModerationCog(bot))
