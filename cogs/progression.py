"""Debate-message progression, durable history backfill, and rank-role updates."""

from __future__ import annotations

import asyncio
import difflib
import json
import logging
import re
import time
import unicodedata
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.mod_actions import get_user_lock, post_bot_log
from utils.progression import (
    PROGRESSION_RANKS,
    VOICE_SECONDS_PER_POINT,
    progression_role,
    progression_roles,
    rank_index_for_count,
)
from utils.registry import HOST_APPLICATIONS, registered_id

log = logging.getLogger("debate_bot.progression")

# Whole URLs, not just their prefixes. This previously matched only the
# "https://" and left the rest of the address behind as letters, so a bare
# link cleared the substance floor. It never showed while a classifier sat on
# top rejecting link-only messages; with that gone, it would have counted.
_URL_RE = re.compile(
    r"(?:https?://\S+|www\.\S+|discord\.gg/\S+|discord\.com/invite/\S+|<a?:\w+:\d+>)",
    re.I,
)
_COMMAND_RE = re.compile(r"^(?:/|!|\.|\?)")
_CUSTOM_EMOJI_RE = re.compile(r"<a?:[a-zA-Z0-9_]{2,32}:\d{15,22}>")
_SPACE_RE = re.compile(r"\s+")
MAX_COUNTED_PER_MINUTE = 12
BATCH_SIZE = 5

# A message must have this much to it to count. Low on purpose: the point is
# to drop "lol" and emoji-only, not to judge how good the message was.
MIN_MESSAGE_CHARS = 8
MIN_MESSAGE_LETTERS = 6

# Voice participation. Credited by polling rather than by timing joins and
# leaves, so a restart costs at most one tick instead of a whole session.
#
# Voice is a bonus, not a path to a rank. A bot cannot hear who is actually
# speaking without joining that exact channel, and it gets one voice
# connection per server, so presence is all we can measure and presence is
# easy to fake by sitting still. The daily cap, not the rate, is what makes
# idling pointless: past two credited hours a day the clock stops, so a
# member asleep in a channel for ten hours earns exactly what a member who
# turned up and argued for two hours earns, and nothing for the other eight.
# A full year of voice and not one message tops out around 18,000 points --
# just past the first rank.
#
# VOICE_SECONDS_PER_POINT lives in utils.progression, so that anything which
# displays a score converts voice exactly as this cog does.
VOICE_TICK_SECONDS = 60
VOICE_DAILY_CAP_SECONDS = 2 * 3600     # two hours a day, so idling past that
                                       # earns nothing at all

# A job that keeps failing is dropped rather than re-queued forever: an
# endless retry loop looks exactly like a stalled bot from the outside.
MAX_JOB_ATTEMPTS = 5

# How often the recount readout is allowed to update. Discord rate-limits
# message edits, so the bar moves on a timer rather than on every message.
RECOUNT_EDIT_INTERVAL = 4.0
RECOUNT_LOG_INTERVAL = 60.0

# Deadlines. Every one of these exists because something that should finish
# in seconds can instead wait forever, and a scan that waits forever looks
# exactly like a scan that is working.
CHUNK_TIMEOUT = 60.0          # guild.chunk() waiting on gateway member chunks
STARTUP_PREP_TIMEOUT = 300.0  # the one-time role backup and reconcile
BATCH_WAIT_TIMEOUT = 180.0    # a backfill batch waiting on the worker
STALL_WARNING_SECONDS = 45.0  # counted total frozen while jobs queue up


BAR_WIDTH = 18


def _bar(fraction: float, width: int = BAR_WIDTH) -> str:
    fraction = max(0.0, min(1.0, fraction))
    filled = int(round(fraction * width))
    return "\u2588" * filled + "\u2591" * (width - filled)


def _duration(seconds: float) -> str:
    seconds = int(max(0.0, seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


@dataclass
class RecountProgress:
    """Live state of a recount, so the admin can see it is moving.

    The command used to send one message and then go quiet for however long
    the scan took, which is indistinguishable from a bot that has hung --
    and when it genuinely did hang, nobody could tell.
    """

    phase: str = "Starting"
    channels_total: int = 0
    channels_done: int = 0
    current_channel: str = ""
    messages_seen: int = 0
    messages_stored: int = 0
    messages_counted: int = 0
    members_total: int = 0
    members_done: int = 0
    promotions: int = 0
    skipped: list[str] = field(default_factory=list)
    queue_depth: int = 0
    stalled: bool = False
    started_at: float = field(default_factory=time.monotonic)
    finished: bool = False
    failed: str = ""

    def render(self) -> str:
        elapsed = _duration(time.monotonic() - self.started_at)
        lines: list[str] = []

        if self.failed:
            lines.append(f"**Recount stopped early** \u2014 {self.failed}")
        elif self.finished:
            lines.append("**Recount finished.**")
        else:
            lines.append(f"**Recount running** \u2014 {self.phase}")

        if self.channels_total:
            fraction = self.channels_done / self.channels_total
            lines.append(
                f"`{_bar(fraction)}` {self.channels_done}/{self.channels_total} channels"
                f"  ({fraction * 100:.0f}%)"
            )
        if self.current_channel and not self.finished and not self.failed:
            lines.append(f"Reading `#{self.current_channel}`")

        lines.append(
            f"**{self.messages_seen:,}** messages read \u2014 "
            f"**{self.messages_counted:,}** counted"
        )
        if self.queue_depth and not self.finished and not self.failed:
            lines.append(f"{self.queue_depth} queued for counting")
        if self.stalled:
            lines.append(
                "\u26a0\ufe0f **Nothing has been counted for a while.** The worker "
                "may have stopped; this will time out rather than hang."
            )

        if self.members_total:
            fraction = self.members_done / self.members_total
            lines.append(
                f"`{_bar(fraction)}` {self.members_done}/{self.members_total} members checked"
            )
        if self.promotions:
            lines.append(f"**{self.promotions}** rank{'' if self.promotions == 1 else 's'} granted")
        if self.skipped:
            shown = ", ".join(f"#{name}" for name in self.skipped[:5])
            extra = f" and {len(self.skipped) - 5} more" if len(self.skipped) > 5 else ""
            lines.append(f"Skipped (no history permission): {shown}{extra}")

        lines.append(f"_Elapsed {elapsed}._")
        if not self.finished and not self.failed:
            lines.append("_Ranks never go down, so nobody loses a role while this runs._")
        return "\n".join(lines)


@dataclass(slots=True)
class RankJob:
    guild_id: int
    message_id: int
    user_id: int
    channel_id: int
    created_at: float
    author_name: str
    content: str
    previous_messages: list[dict[str, str]]
    channel_name: str
    category_name: str
    channel_type: str
    reply: dict[str, str] | None = None
    priority: int = 0
    backfill: bool = False
    attempts: int = 0
    future: asyncio.Future[None] | None = field(default=None, repr=False)


class ProgressionCog(commands.Cog):
    """Count only genuine debate contributions and assign one configured rank role."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.queue: asyncio.PriorityQueue[tuple[int, int, RankJob]] = asyncio.PriorityQueue()
        self._sequence = 0
        self._worker: asyncio.Task[None] | None = None
        self._startup_task: asyncio.Task[None] | None = None
        self._startup_ready = asyncio.Event()
        self._backfill_started: set[int] = set()
        self._fingerprints: dict[int, deque[tuple[float, str]]] = defaultdict(deque)
        self._member_caps: dict[tuple[int, int], int] = {}
        self._recount_running = False

    async def cog_load(self) -> None:
        self._worker = asyncio.create_task(self._worker_loop(), name="debate_rank_worker")
        self.voice_loop.start()


    async def cog_unload(self) -> None:
        for task in (self._worker, self._startup_task):
            if task:
                task.cancel()
        await asyncio.gather(
            *(task for task in (self._worker, self._startup_task) if task),
            return_exceptions=True,
        )
        self.voice_loop.cancel()


    @commands.Cog.listener()
    async def on_ready(self) -> None:
        for guild in self.bot.guilds:
            if guild.id not in self._backfill_started:
                self._backfill_started.add(guild.id)
                self._startup_task = asyncio.create_task(
                    self._prepare_and_backfill(guild), name=f"rank_backfill_{guild.id}"
                )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        await self._startup_ready.wait()
        await self._reconcile_member(member, announce=False)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or not isinstance(message.author, discord.Member):
            return
        if not await self._is_rankable_channel(message.channel):
            return
        if await self.bot.db.has_rank_message(message.id):
            return
        # No surrounding context is fetched any more: it existed only to feed
        # the classifier, and cost a channel history call on every message.
        await self._enqueue_message(message, [], priority=0, backfill=False)

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message) -> None:
        if await self.bot.db.record_deleted_rank_message(message.id):
            log.info("Removed deleted debate message %s from progression counts", message.id)

    async def _prepare_and_backfill(self, guild: discord.Guild) -> None:
        try:
            # Bounded, because everything that grants a role waits on the
            # event set below. Preparation that overruns is logged and left
            # behind rather than allowed to hold the rest of the cog back.
            await asyncio.wait_for(
                self._prepare_roles(guild), timeout=STARTUP_PREP_TIMEOUT
            )
        except asyncio.TimeoutError:
            log.error(
                "Rank role preparation for guild %s did not finish within %.0fs; "
                "continuing without it. Counting is unaffected.",
                guild.id, STARTUP_PREP_TIMEOUT,
            )
        except Exception:
            log.exception("Could not prepare rank roles in guild %s", guild.id)
        finally:
            self._startup_ready.set()
        await self._backfill_guild(guild)

    async def _prepare_roles(self, guild: discord.Guild) -> None:
        await self._backup_and_reset_progression_roles(guild)
        await self._reconcile_all_members(guild)

    async def _backup_and_reset_progression_roles(self, guild: discord.Guild) -> None:
        flag = f"progression_roles_reset_{guild.id}"
        if await self.bot.db.migration_flag_exists(flag):
            return
        if not await self._chunk_guild(guild):
            log.warning(
                "Skipping the one-time progression role backup: the member "
                "list could not be loaded. It will be retried on next start."
            )
            return
        roles = progression_roles(guild, self.bot.config)
        role_ids = {role.id for role in roles}
        members = [member for member in guild.members if not member.bot]
        backup_flag = f"progression_roles_backup_{guild.id}"
        if not await self.bot.db.migration_flag_exists(backup_flag):
            backup_rows: list[dict[str, Any]] = []
            for member in members:
                snapshot = await self.bot.db.get_muted_member_roles(guild.id, member.id)
                basis = snapshot if snapshot is not None else [role.id for role in member.roles]
                assigned = [role_id for role_id in basis if role_id in role_ids]
                if assigned:
                    backup_rows.append(
                        {"user_id": member.id, "role_ids": assigned, "display_name": member.display_name}
                    )
                    await self.bot.db.add_rank_role_backup(guild.id, member.id, assigned)
            try:
                backup_dir = Path.cwd() / "backups"
                backup_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                path = backup_dir / f"rank_roles_{guild.id}_{stamp}.json"
                path.write_text(
                    json.dumps(
                        {"guild_id": guild.id, "created_at": datetime.now(timezone.utc).isoformat(), "members": backup_rows},
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            except OSError:
                log.exception("Could not back up progression role assignments; leaving roles untouched")
                return
            await self.bot.db.set_migration_flag(backup_flag)

        if not roles:
            log.warning("No configured progression roles were found in guild %s", guild.id)
            return
        newcomer = progression_role(guild, self.bot.config, 0)
        if newcomer is None:
            log.warning("Newcomer role is missing in guild %s; no rank role assignments were changed", guild.id)
            return
        failures = 0
        for member in members:
            snapshot = await self.bot.db.get_muted_member_roles(guild.id, member.id)
            basis = snapshot if snapshot is not None else [role.id for role in member.roles]
            assigned = [role_id for role_id in basis if role_id in role_ids]
            if snapshot is not None:
                saved_roles = [role_id for role_id in snapshot if role_id not in role_ids]
                saved_roles.append(newcomer.id)
                await self.bot.db.replace_muted_member_roles(guild.id, member.id, saved_roles)
                continue
            if member.top_role >= guild.me.top_role:
                failures += 1
                await post_bot_log(
                    self.bot, guild, title="⚠️ Progression Role Hierarchy",
                    description=f"Could not reset progression roles for {member.mention} (`{member.id}`): their top role is at or above the bot.",
                )
                continue
            current = [role for role in member.roles if role.id not in role_ids]
            if newcomer not in current:
                current.append(newcomer)
            try:
                await member.edit(roles=current, reason="One-time migration to debate-message progression ranks")
            except discord.HTTPException as exc:
                failures += 1
                log.warning("Could not reset progression roles for %s: %s", member.id, exc)
        if failures:
            await post_bot_log(
                self.bot,
                guild,
                title="⚠️ Progression Role Migration Incomplete",
                description=f"The role backup was saved, but {failures} member role update(s) failed. The migration will retry next start.",
            )
            return
        await self.bot.db.set_migration_flag(flag)
        log.info("Backed up and reset progression roles for %d members in guild %s", len(members), guild.id)

    async def _chunk_guild(self, guild: discord.Guild) -> bool:
        """Load the member list, giving up rather than waiting forever.

        guild.chunk() waits on member chunks arriving over the gateway. If
        the Server Members intent is not enabled, or chunking simply stalls,
        it never returns and never raises -- which previously froze startup
        preparation, and with it everything waiting on _startup_ready.
        """
        if guild.chunked:
            return True
        try:
            await asyncio.wait_for(guild.chunk(cache=True), timeout=CHUNK_TIMEOUT)
            return True
        except asyncio.TimeoutError:
            log.warning(
                "Timed out loading the member list for guild %s after %.0fs. "
                "Check that the Server Members intent is enabled in the "
                "Discord developer portal; ranks will use cached members only.",
                guild.id, CHUNK_TIMEOUT,
            )
        except discord.HTTPException as exc:
            log.warning("Could not load the member list for guild %s: %s", guild.id, exc)
        return False

    async def _reconcile_all_members(
        self,
        guild: discord.Guild,
        progress: RecountProgress | None = None,
        notify: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        await self._chunk_guild(guild)
        members = [member for member in guild.members if not member.bot]
        if progress is not None:
            progress.phase = "Applying ranks"
            progress.current_channel = ""
            progress.members_total = len(members)
            progress.members_done = 0
            if notify:
                await notify()
        for member in members:
            before = self._rank_index_of(member)
            await self._reconcile_member(member, announce=False)
            if progress is not None:
                progress.members_done += 1
                if self._rank_index_of(member) > before:
                    progress.promotions += 1
                if notify:
                    await notify()

    def _rank_index_of(self, member: discord.Member) -> int:
        """Highest progression rank the member currently holds, by index."""
        held = {role.id for role in member.roles}
        highest = -1
        for index in range(len(PROGRESSION_RANKS)):
            role = progression_role(member.guild, self.bot.config, index)
            if role is not None and role.id in held:
                highest = index
        return highest

    # ------------------------------------------------------------------
    # Voice participation
    # ------------------------------------------------------------------

    @staticmethod
    def is_actively_in_voice(member: discord.Member) -> bool:
        """Whether a member is genuinely taking part in a voice channel.

        Three conditions, each closing an obvious way to earn credit for
        nothing: they must be in a voice channel that is not the AFK channel,
        they must be able to speak and hear (muted or deafened means they are
        not participating, whoever muted them), and somebody else must be
        there -- sitting alone in a channel is not participation.
        """
        state = member.voice
        if state is None or state.channel is None:
            return False
        channel = state.channel
        guild = member.guild
        if guild.afk_channel is not None and channel.id == guild.afk_channel.id:
            return False
        if state.self_mute or state.self_deaf or state.mute or state.deaf:
            return False
        others = [
            other for other in channel.members
            if not other.bot and other.id != member.id
            and other.voice is not None
            and not (other.voice.self_deaf or other.voice.deaf)
        ]
        return bool(others)

    @staticmethod
    def is_credited_voice_channel(
        channel: discord.abc.GuildChannel,
        *,
        create_room_category_id: int | None = None,
        hub_channel_id: int | None = None,
        custom_room_ids: frozenset[int] = frozenset(),
    ) -> bool:
        """Whether time in this voice channel earns rank credit.

        Every voice channel counts except the member-made custom rooms. A
        custom room is private space somebody opened for themselves and
        their friends, so time spent in one is not participation in the
        community, and crediting it would make the quietest corner of the
        server the easiest place to farm a rank.

        A room is recognised two ways, because either alone can be wrong: by
        sitting in the join-to-create category, which catches every room the
        hub makes, and by being tracked in personal_voice_rooms, which still
        catches a room that was moved out of that category. The hub channel
        itself is excluded too -- nobody stays in it, but it costs nothing to
        be certain.

        The AFK channel is handled by is_actively_in_voice, not here.
        """
        if hub_channel_id is not None and channel.id == hub_channel_id:
            return False
        if channel.id in custom_room_ids:
            return False
        category_id = getattr(channel, "category_id", None)
        if create_room_category_id is not None and category_id == create_room_category_id:
            return False
        return True

    async def _custom_room_ids(self, guild_id: int) -> frozenset[int]:
        """Channel ids of the member-made rooms this guild currently tracks."""
        try:
            rows = await self.bot.db.list_voice_rooms(guild_id)
        except Exception as exc:
            # A failed lookup must not silently start crediting custom rooms,
            # but the category check below still covers every room the hub
            # made, so a tick is credited on that basis alone.
            log.warning("Could not list custom voice rooms for guild %s: %s", guild_id, exc)
            return frozenset()
        ids: set[int] = set()
        for row in rows:
            channel_id = row.get("channel_id") if isinstance(row, dict) else None
            if channel_id:
                ids.add(int(channel_id))
        return frozenset(ids)

    @tasks.loop(seconds=VOICE_TICK_SECONDS)
    async def voice_loop(self) -> None:
        """Credit a tick of voice time to everyone currently participating.

        Polling rather than timing joins against leaves: a restart then costs
        one tick instead of silently discarding however long someone had been
        talking, and there is no bookkeeping to go stale.
        """
        if VOICE_SECONDS_PER_POINT <= 0:
            return
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        config = self.bot.config
        for guild in self.bot.guilds:
            promoted: list[discord.Member] = []
            custom_room_ids = await self._custom_room_ids(guild.id)
            for channel in guild.voice_channels:
                if not self.is_credited_voice_channel(
                    channel,
                    create_room_category_id=getattr(config, "create_room_category_id", None),
                    hub_channel_id=getattr(config, "create_room_hub_channel_id", None),
                    custom_room_ids=custom_room_ids,
                ):
                    continue
                for member in channel.members:
                    if member.bot or not self.is_actively_in_voice(member):
                        continue
                    try:
                        added = await self.bot.db.add_voice_seconds(
                            guild.id, member.id, VOICE_TICK_SECONDS, day=day,
                            daily_cap_seconds=VOICE_DAILY_CAP_SECONDS,
                        )
                    except Exception as exc:
                        log.warning("Could not credit voice time to %s: %s", member.id, exc)
                        continue
                    if added:
                        promoted.append(member)
            # Reconcile once per tick per member, not per second of credit.
            for member in promoted:
                try:
                    await self._reconcile_member(member, announce=True)
                except Exception:
                    log.exception("Rank reconcile after voice credit failed for %s", member.id)

    @voice_loop.before_loop
    async def _before_voice_loop(self) -> None:
        await self.bot.wait_until_ready()

    async def _reconcile_member(self, member: discord.Member, *, announce: bool) -> None:
        if member.bot or member.guild.me is None:
            return
        async with get_user_lock(member.guild.id, member.id):
            count = await self.bot.db.get_rank_score(
                member.id, seconds_per_point=VOICE_SECONDS_PER_POINT
            )
            roles = progression_roles(member.guild, self.bot.config)
            if not roles:
                return
            rank_ids = {role.id for role in roles}
            snapshot = await self.bot.db.get_muted_member_roles(member.guild.id, member.id)
            current_ids = set(snapshot or []) if snapshot is not None else {role.id for role in member.roles}
            existing_indexes = [
                index for index, _ in enumerate(PROGRESSION_RANKS)
                if (role := progression_role(member.guild, self.bot.config, index)) is not None
                and role.id in current_ids
            ]
            old_index = max(existing_indexes, default=0)
            desired_index = max(old_index, rank_index_for_count(count))
            desired = progression_role(member.guild, self.bot.config, desired_index)
            if desired is None:
                log.warning("Configured rank role %s is missing in guild %s", PROGRESSION_RANKS[desired_index][0], member.guild.id)
                return
            if desired >= member.guild.me.top_role:
                log.warning("Bot cannot assign progression role %s in guild %s", desired.name, member.guild.id)
                await post_bot_log(
                    self.bot, member.guild, title="⚠️ Progression Role Hierarchy",
                    description=f"Could not assign {desired.name} to {member.mention} (`{member.id}`): the rank role is at or above the bot.",
                )
                return

            if snapshot is not None:
                updated = [role_id for role_id in snapshot if role_id not in rank_ids]
                updated.append(desired.id)
                if updated != snapshot:
                    await self.bot.db.replace_muted_member_roles(member.guild.id, member.id, updated)
            else:
                kept = [role for role in member.roles if role.id not in rank_ids]
                target_roles = list({role.id: role for role in (*kept, desired)}.values())
                if {r.id for r in member.roles} != {r.id for r in target_roles}:
                    try:
                        await member.edit(roles=target_roles, reason=f"Progression rank: {PROGRESSION_RANKS[desired_index][0]}")
                    except discord.HTTPException as exc:
                        log.warning("Could not apply progression role to %s: %s", member.id, exc)
                        await post_bot_log(
                            self.bot, member.guild, title="⚠️ Progression Role Update Failed",
                            description=f"Could not assign {PROGRESSION_RANKS[desired_index][0]} to {member.mention}: {exc}",
                        )
                        return
            if announce and desired_index > old_index:
                await self._announce_rank_up(member, PROGRESSION_RANKS[desired_index][0])

    async def _announce_rank_up(self, member: discord.Member, rank_name: str) -> None:
        channel_id = self.bot.config.member_milestones_channel_id
        channel = member.guild.get_channel(channel_id) if channel_id else None
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            return
        try:
            await channel.send(
                f"Congratulations {member.mention}! Your debate contributions have earned you the **{rank_name}** rank.",
                allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
            )
        except discord.HTTPException:
            log.warning("Could not post the rank-up notice for %s", member.id)

    async def _is_rankable_channel(self, channel: Any) -> bool:
        if not isinstance(channel, (discord.TextChannel, discord.Thread, discord.ForumChannel)):
            return False
        cfg = self.bot.config
        parent = channel.parent if isinstance(channel, discord.Thread) else channel
        if channel.id in cfg.rank_excluded_channel_ids or parent.id in cfg.rank_excluded_channel_ids:
            return False
        if parent.id in cfg.moderation_exempt_channel_ids:
            return False
        guild_id = getattr(getattr(channel, "guild", None), "id", None)
        if parent.id == registered_id(self.bot, guild_id, HOST_APPLICATIONS):
            return False  # talking to the team about an application, not taking part
        if getattr(parent, "category_id", None) in cfg.moderation_exempt_category_ids:
            return False
        if parent.id in cfg.allowed_language_channel_ids or parent.id in cfg.additional_language_channel_ids:
            return False
        if cfg.additional_language_forum_id and parent.id == cfg.additional_language_forum_id:
            return False
        if cfg.report_category_id and getattr(parent, "category_id", None) == cfg.report_category_id:
            return False
        if isinstance(channel, discord.Thread) and channel.parent_id in cfg.rank_excluded_channel_ids:
            return False
        name = parent.name.casefold()
        category = getattr(parent, "category", None)
        category_name = category.name.casefold() if category else ""
        if any(word in name for word in ("ticket", "staff", "mod-log", "bot-log", "moderator-chat", "staff-chat", "language")):
            return False
        if any(word in category_name for word in ("staff", "moderation", "ticket", "language")):
            return False
        if channel.guild:
            ticket_ids = await self.bot.db.get_ticket_channel_ids(channel.guild.id)
            if channel.id in ticket_ids or parent.id in ticket_ids:
                return False
        return True

    @staticmethod
    def _prefilter(content: str) -> str | None:
        """Decide whether a message counts. This is now the whole decision.

        A model used to sit on top of this and judge whether each message was
        "genuine debate participation", rejecting greetings, casual chat and
        anything it was unsure about. That made ordinary conversation worth
        nothing and the outcome impossible to predict. Participation is now
        measured by participation: anything a person actually wrote counts,
        and only the things that are plainly not conversation are dropped --
        commands, bare links, emoji on their own, and one-word replies.

        The floors are deliberately low. "that's true" counts; "lol" does not.
        """
        text = content.strip()
        if len(text) < MIN_MESSAGE_CHARS or _COMMAND_RE.match(text):
            return None
        without_links = _URL_RE.sub(" ", text)
        without_emoji = _CUSTOM_EMOJI_RE.sub(" ", without_links)
        letters = sum(ch.isalnum() for ch in without_emoji)
        if letters < MIN_MESSAGE_LETTERS:
            return None
        normalized = unicodedata.normalize("NFKC", without_emoji).casefold()
        normalized = _SPACE_RE.sub(" ", normalized).strip()
        return normalized or None

    def _is_duplicate_or_near_duplicate(self, user_id: int, normalized: str, created_at: float) -> bool:
        recent = self._fingerprints[user_id]
        while recent and created_at - recent[0][0] > 86400:
            recent.popleft()
        duplicate = any(
            normalized == existing or difflib.SequenceMatcher(None, normalized, existing).ratio() >= 0.93
            for _, existing in recent
        )
        recent.append((created_at, normalized))
        while len(recent) > 30:
            recent.popleft()
        return duplicate

    async def _enqueue_message(
        self,
        message: discord.Message,
        previous: list[dict[str, str]],
        *,
        priority: int,
        backfill: bool,
        future: asyncio.Future[None] | None = None,
    ) -> None:
        text = (message.content or "").strip()
        normalized = self._prefilter(text)
        created_at = message.created_at.timestamp()
        if normalized is None or self._is_duplicate_or_near_duplicate(message.author.id, normalized, created_at):
            await self.bot.db.save_rank_message(
                message_id=message.id, user_id=message.author.id, channel_id=message.channel.id,
                created_at=created_at, counted=False,
            )
            if backfill:
                await self.bot.db.set_rank_cursor(message.guild.id, message.channel.id, message.id)
            if future and not future.done():
                future.set_result(None)
            return
        if await self.bot.db.has_rank_message(message.id):
            if future and not future.done():
                future.set_result(None)
            return

        category = getattr(getattr(message.channel, "category", None), "name", "")
        channel_type = "thread" if isinstance(message.channel, discord.Thread) else (
            "forum" if isinstance(message.channel, discord.ForumChannel) else "text"
        )
        reply: dict[str, str] | None = None
        if message.reference and message.reference.message_id:
            referenced = message.reference.resolved
            if not isinstance(referenced, discord.Message):
                try:
                    referenced = await message.channel.fetch_message(message.reference.message_id)
                except discord.HTTPException:
                    referenced = None
            if isinstance(referenced, discord.Message):
                reply = {
                    "id": str(referenced.id),
                    "author": referenced.author.display_name,
                    "content": (referenced.content or "")[:700],
                }
        job = RankJob(
            guild_id=message.guild.id,
            message_id=message.id,
            user_id=message.author.id,
            channel_id=message.channel.id,
            created_at=created_at,
            author_name=message.author.display_name,
            content=text[:1800],
            previous_messages=previous[-8:],
            channel_name=message.channel.name,
            category_name=category,
            channel_type=channel_type,
            reply=reply,
            priority=priority,
            backfill=backfill,
            future=future,
        )
        self._sequence += 1
        await self.queue.put((priority, self._sequence, job))

    async def _worker_loop(self) -> None:
        # This used to wait on _startup_ready before touching the queue. That
        # made one hung step in startup preparation -- guild.chunk() waiting
        # on member chunks that never arrive, say -- disable counting for the
        # entire run of the bot: the worker never drained a single job, so
        # every future a backfill waited on was stranded, and a recount sat at
        # "0 counted" indefinitely with nothing logged.
        #
        # Writing a counted message to the database is safe before the
        # one-time role backup finishes. Only granting roles has to wait, and
        # that is gated at the point of use further down.
        while True:
            _priority, _sequence, first = await self.queue.get()
            jobs = [first]
            while len(jobs) < BATCH_SIZE:
                try:
                    jobs.append(self.queue.get_nowait()[2])
                except asyncio.QueueEmpty:
                    break
            try:
                await self._process_batch(jobs)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Unexpected debate message classification error")
                self._retry_jobs(jobs)
            finally:
                for _ in jobs:
                    self.queue.task_done()

    async def _process_batch(self, jobs: list[RankJob]) -> None:
        pending: list[RankJob] = []
        for job in jobs:
            async with get_user_lock(job.guild_id, job.user_id):
                if await self.bot.db.has_rank_message(job.message_id):
                    self._finish_job(job)
                    continue
                if await self.bot.db.is_rank_message_deleted(job.message_id):
                    self._finish_job(job)
                    continue
                if await self.bot.db.is_message_moderated(job.message_id):
                    await self.bot.db.save_rank_message(
                        message_id=job.message_id, user_id=job.user_id, channel_id=job.channel_id,
                        created_at=job.created_at, counted=False,
                    )
                    self._finish_job(job)
                    continue
            pending.append(job)
        if not pending:
            return
        # Everything that reaches here already passed _prefilter and the
        # duplicate check, which is the whole test now. No model is consulted:
        # the old classifier rejected ordinary conversation by design, cost a
        # call per batch, and could not be predicted by a member trying to
        # rank up.
        #
        # There used to be a guard here that bailed out and re-queued the whole
        # batch when the moderation model was unconfigured. It outlived the
        # classifier it was written for, and because a re-queued job never
        # resolves its future, a recount waiting on those futures hung forever
        # on its first batch: no counts, no error, no completion message. The
        # decision needs no model, so there is nothing to guard.
        now = time.time()
        for job in pending:
            inserted = False
            counted = False
            async with get_user_lock(job.guild_id, job.user_id):
                if await self.bot.db.is_rank_message_deleted(job.message_id):
                    counted = False
                    await self.bot.db.remove_rank_message(job.message_id)
                elif await self.bot.db.is_message_moderated(job.message_id):
                    counted = False
                else:
                    counted = True
                if counted:
                    per_minute = await self.bot.db.count_rank_messages_in_window(
                        job.user_id, job.created_at - 60, job.created_at + 1
                    )
                    if per_minute >= MAX_COUNTED_PER_MINUTE:
                        counted = False
                inserted = await self.bot.db.save_rank_message(
                    message_id=job.message_id,
                    user_id=job.user_id,
                    channel_id=job.channel_id,
                    created_at=job.created_at,
                    counted=counted,
                    classified_at=now,
                )
                if job.backfill:
                    await self.bot.db.set_rank_cursor(job.guild_id, job.channel_id, job.message_id)
                self._finish_job(job)
            if inserted and counted:
                guild = self.bot.get_guild(job.guild_id)
                member = guild.get_member(job.user_id) if guild else None
                # Skipped rather than awaited while startup preparation is
                # still running: a backfill reconciles every member at the
                # end regardless, so nothing is lost, and the worker keeps
                # draining instead of blocking behind the role backup.
                if member and self._startup_ready.is_set():
                    await self._reconcile_member(member, announce=not job.backfill)
        await asyncio.sleep(0.35)

    def _finish_job(self, job: RankJob) -> None:
        if job.future and not job.future.done():
            job.future.set_result(None)

    def _retry_jobs(self, jobs: list[RankJob]) -> None:
        """Re-queue jobs after a genuine failure, giving up eventually.

        Two things matter here. A job is never retried forever: past
        MAX_JOB_ATTEMPTS it is dropped, because an endlessly re-queued job
        is indistinguishable from a stalled bot. And a retry always releases
        whatever is waiting on the job, since a backfill gathers these
        futures and would otherwise wait on a result that only arrives on
        some later pass -- or never.
        """
        for job in jobs:
            job.attempts += 1
            if job.attempts > MAX_JOB_ATTEMPTS:
                log.warning(
                    "Giving up on rank message %s after %d attempts",
                    job.message_id, job.attempts - 1,
                )
                self._finish_job(job)
                continue
            self._finish_job(job)
            asyncio.create_task(self._retry_one(job), name=f"rank_retry_{job.message_id}")

    async def _retry_one(self, job: RankJob) -> None:
        delay = min(300, 2 ** min(job.attempts, 8))
        await asyncio.sleep(delay)
        self._sequence += 1
        await self.queue.put((job.priority, self._sequence, job))

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    @app_commands.command(
        name="rankrecount",
        description="Rebuild every rank count from message history (admin).",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def rank_recount(self, interaction: discord.Interaction) -> None:
        """Re-scan history so counts reflect the current rules.

        Counts built under the old classifier are not comparable with the ones
        the new rules produce: the model rejected ordinary conversation, so
        almost everything a member wrote scored nothing. Rebuilding from the
        same history under the same rules is the only way everyone is judged
        alike.

        Voice credit is left untouched: the seconds are already stored, and
        get_rank_score converts them at the current rate on every read, so a
        recount has nothing to rebuild there.

        Progress is reported live. This command used to send one message and
        then go silent for the whole scan, which looks exactly like a hung
        bot -- and when it really did hang, nothing said so.
        """
        if interaction.guild is None:
            await interaction.response.send_message(
                "This only works inside a server.", ephemeral=True
            )
            return
        if self._recount_running:
            await interaction.response.send_message(
                "A recount is already running. Let it finish first.", ephemeral=True
            )
            return

        progress = RecountProgress(phase="Clearing old counts")
        await interaction.response.send_message(progress.render(), ephemeral=True)

        # The interaction token expires after fifteen minutes, so once editing
        # the ephemeral reply starts failing the updates move to the bot log
        # channel rather than disappearing.
        state = {"last_edit": 0.0, "last_text": "", "expired": False, "logged_at": 0.0}

        async def notify(force: bool = False) -> None:
            now = time.monotonic()
            text = progress.render()
            if not force and now - state["last_edit"] < RECOUNT_EDIT_INTERVAL:
                return
            if text == state["last_text"] and not force:
                return
            state["last_edit"] = now
            state["last_text"] = text
            if not state["expired"]:
                try:
                    await interaction.edit_original_response(content=text)
                    return
                except discord.HTTPException:
                    state["expired"] = True
            if interaction.guild is None:
                return
            if force or now - state["logged_at"] >= RECOUNT_LOG_INTERVAL:
                state["logged_at"] = now
                try:
                    await post_bot_log(
                        self.bot, interaction.guild,
                        title="Rank Recount Progress", description=text,
                        color=discord.Color.blue(),
                    )
                except Exception:
                    log.debug("Could not post recount progress to the bot log", exc_info=True)

        stall = {"last_counted": -1, "since": time.monotonic()}

        async def refresh_counts() -> None:
            try:
                stored, counted = await self.bot.db.count_all_rank_messages()
            except Exception:
                return
            progress.messages_stored = stored
            progress.messages_counted = counted
            progress.queue_depth = self.queue.qsize()
            now = time.monotonic()
            if counted != stall["last_counted"]:
                stall["last_counted"] = counted
                stall["since"] = now
            # Only a stall: a scan with nothing waiting to be counted is
            # simply between channels, which is not the same thing.
            progress.stalled = (
                progress.queue_depth > 0 and now - stall["since"] > STALL_WARNING_SECONDS
            )

        async def ticker() -> None:
            """Keep the readout moving even inside one very long channel."""
            while True:
                await asyncio.sleep(RECOUNT_EDIT_INTERVAL)
                await refresh_counts()
                await notify()

        self._recount_running = True
        heartbeat = asyncio.create_task(ticker(), name="rank_recount_ticker")
        try:
            removed = await self.bot.db.reset_rank_messages(interaction.guild.id)
            log.info("Rank recount: cleared %d stored message rows", removed)
            self._fingerprints.clear()
            await notify(force=True)
            await self._backfill_guild(interaction.guild, progress=progress, notify=notify)
            await refresh_counts()
        except Exception as exc:
            log.exception("Rank recount failed")
            progress.failed = f"{type(exc).__name__}: {exc}"[:300]
            await refresh_counts()
            try:
                await notify(force=True)
            except Exception:
                pass
            return
        finally:
            heartbeat.cancel()
            self._recount_running = False

        progress.finished = True
        progress.phase = "Done"
        progress.current_channel = ""
        await notify(force=True)

    async def _backfill_guild(
        self,
        guild: discord.Guild,
        progress: RecountProgress | None = None,
        notify: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        channels = await self._backfill_channels(guild)
        if progress is not None:
            progress.phase = "Reading channel history"
            progress.channels_total = len(channels)
            progress.channels_done = 0
            if notify:
                await notify()
        total = 0
        for channel in channels:
            if progress is not None:
                progress.current_channel = getattr(channel, "name", str(channel.id))
                if notify:
                    await notify()
            cursor = await self.bot.db.get_rank_cursor(guild.id, channel.id)
            if cursor and cursor.get("complete"):
                continue
            after_id = int(cursor.get("after_message_id", 0)) if cursor else 0
            previous: deque[dict[str, str]] = deque(maxlen=8)
            pending: list[asyncio.Future[None]] = []
            last_seen = after_id
            try:
                kwargs: dict[str, Any] = {"limit": 100, "oldest_first": True}
                if after_id:
                    kwargs["after"] = discord.Object(id=after_id)
                async for message in channel.history(**kwargs):
                    if message.id <= after_id:
                        continue
                    if not message.author.bot:
                        done = asyncio.get_running_loop().create_future()
                        await self._enqueue_message(
                            message,
                            list(previous),
                            priority=1,
                            backfill=True,
                            future=done,
                        )
                        pending.append(done)
                        if len(pending) >= BATCH_SIZE:
                            await self._await_batch(pending, channel)
                            pending.clear()
                    last_seen = message.id
                    if progress is not None:
                        progress.messages_seen += 1
                        if progress.messages_seen % 50 == 0 and notify:
                            await notify()
                    previous.append(
                        {"id": str(message.id), "author": message.author.display_name, "content": (message.content or "")[:700]}
                    )
                if pending:
                    await self._await_batch(pending, channel)
                await self.bot.db.set_rank_cursor(guild.id, channel.id, last_seen, complete=True)
                total += 1
                if progress is not None:
                    progress.channels_done += 1
                    if notify:
                        await notify()
            except asyncio.CancelledError:
                raise
            except discord.Forbidden:
                log.warning("Cannot backfill channel %s: history permission is missing", channel.id)
                await post_bot_log(
                    self.bot, guild, title="⚠️ Debate History Backfill Skipped",
                    description=f"Could not read history in {channel.mention}; grant View Channel and Read Message History to include it.",
                )
                await self.bot.db.set_rank_cursor(guild.id, channel.id, last_seen, complete=True)
                if progress is not None:
                    progress.channels_done += 1
                    progress.skipped.append(getattr(channel, "name", str(channel.id)))
                    if notify:
                        await notify()
            except discord.HTTPException as exc:
                log.warning("Backfill stopped in channel %s and will resume next start: %s", channel.id, exc)
                break
            if total and total % 10 == 0:
                await post_bot_log(
                    self.bot, guild, title="Debate Message Backfill Progress",
                    description=f"Finished {total} channels. Continuing through member-visible text, forum, and thread history.",
                    color=discord.Color.blue(),
                )
        await self._reconcile_all_members(guild, progress=progress, notify=notify)
        await post_bot_log(
            self.bot, guild, title="Debate Message Backfill Finished",
            description=f"Completed history scan for {total} channels that were available to the bot.",
            color=discord.Color.green(),
        )

    async def _await_batch(
        self,
        pending: list[asyncio.Future[None]],
        channel: Any,
        timeout: float | None = None,
    ) -> None:
        """Wait for a batch of queued messages to be processed, with a limit.

        A backfill hands jobs to the worker and waits on their futures. If
        the worker is not draining the queue, an unbounded wait here means
        the scan stops dead with no error and no end -- the exact failure
        this is here to prevent. A worker that has not touched the queue in
        three minutes is not slow, it is broken, and saying so is worth more
        than waiting politely forever.
        """
        limit = BATCH_WAIT_TIMEOUT if timeout is None else timeout
        try:
            await asyncio.wait_for(asyncio.gather(*pending), timeout=limit)
        except asyncio.TimeoutError:
            name = getattr(channel, "name", getattr(channel, "id", "?"))
            alive = self._worker is not None and not self._worker.done()
            raise RuntimeError(
                f"The message worker stopped responding while reading #{name}. "
                f"Worker alive: {alive}. Queue depth: {self.queue.qsize()}. "
                f"Nothing was lost -- run /rankrecount again after a restart."
            ) from None

    async def _backfill_channels(self, guild: discord.Guild) -> list[Any]:
        result: dict[int, Any] = {}
        for channel in guild.text_channels:
            if await self._is_rankable_channel(channel):
                result[channel.id] = channel
        threads: dict[int, discord.Thread] = {
            thread.id: thread for thread in guild.threads if await self._is_rankable_channel(thread)
        }
        for parent in (*guild.text_channels, *guild.forums):
            if not await self._is_rankable_channel(parent):
                continue
            if isinstance(parent, discord.ForumChannel):
                try:
                    async for thread in parent.archived_threads(limit=None):
                        if await self._is_rankable_channel(thread):
                            threads[thread.id] = thread
                except (discord.Forbidden, discord.HTTPException, AttributeError, TypeError) as exc:
                    log.info("Archived forum history unavailable for %s: %s", parent.id, exc)
            else:
                for private in (False, True):
                    try:
                        iterator = parent.archived_threads(limit=None, private=private)
                        async for thread in iterator:
                            if await self._is_rankable_channel(thread):
                                threads[thread.id] = thread
                    except (discord.Forbidden, discord.HTTPException, AttributeError, TypeError) as exc:
                        log.info("Archived thread history (%s) unavailable for %s: %s", private, parent.id, exc)
        result.update(threads)
        return sorted(result.values(), key=lambda channel: channel.id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ProgressionCog(bot))
