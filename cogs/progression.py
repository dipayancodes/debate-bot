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
from typing import Any, Coroutine

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils.embeds import make_embed
from utils.mod_actions import get_user_lock, post_bot_log, resolve_log_channel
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
COUNTED_MESSAGE_TYPES = (discord.MessageType.default, discord.MessageType.reply)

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

# The same thing written again within a day does not count twice.
REPEAT_WINDOW_SECONDS = 86400
REPEAT_MEMORY = 30
REPEAT_LIKENESS = 0.93

# How many messages are judged and saved together while history is read. It is
# also what Discord hands over per request.
HISTORY_PAGE = 100

# Set once a server's counts have been rebuilt from its whole history. Until
# this existed the scan asked Discord for "limit=100", which is not a page size
# but a total: it read the first hundred messages of every channel, marked the
# channel as finished, and never looked at the rest.
FULL_HISTORY_FLAG = "rank_full_history"

# What a call to Discord raises when the line drops. aiohttp reports a session
# that was closed because the bot is shutting down as a RuntimeError.
CONNECTION_LOST = (aiohttp.ClientError, OSError, RuntimeError)

# A channel Discord refuses to hand over is tried again after the others.
MAX_CHANNEL_ATTEMPTS = 3

# How often the progress readout is allowed to update. Discord rate-limits
# message edits, so the bar moves on a timer rather than on every message.
PROGRESS_EDIT_INTERVAL = 4.0
PROGRESS_LOG_INTERVAL = 15.0

# Deadlines. Every one of these exists because something that should finish
# in seconds can instead wait forever, and a scan that waits forever looks
# exactly like a scan that is working.
CHUNK_TIMEOUT = 60.0          # guild.chunk() waiting on gateway member chunks
STARTUP_PREP_TIMEOUT = 300.0  # the one-time role backup and reconcile
QUIET_WARNING_SECONDS = 45.0  # no new message read for this long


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
    """Live state of a history scan, so whoever is watching can see it move.

    The recount once sent one message and then went quiet for however long it
    took, which is indistinguishable from a bot that has hung.
    """

    phase: str = "Starting"
    channels_total: int = 0
    channels_done: int = 0
    current_channel: str = ""
    messages_seen: int = 0
    messages_counted: int = 0
    members_total: int = 0
    members_done: int = 0
    promotions: int = 0
    skipped: list[str] = field(default_factory=list)
    quiet: bool = False
    started_at: float = field(default_factory=time.monotonic)
    finished: bool = False
    failed: str = ""
    ended: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    @property
    def over(self) -> bool:
        return self.finished or bool(self.failed)

    def end(self, failed: str = "") -> None:
        self.failed, self.finished = failed, not failed
        self.ended.set()  # whoever shows this wants to show the last word at once

    def render(self) -> str:
        elapsed = _duration(time.monotonic() - self.started_at)
        lines: list[str] = []

        if self.failed:
            lines.append(f"**Recount stopped early** \u2014 {self.failed}")
        elif self.finished:
            lines.append("**Recount finished.** Every rank and leaderboard now uses the full history.")
        else:
            lines.append(f"**Recount running** \u2014 {self.phase}")

        if self.channels_total:
            fraction = self.channels_done / self.channels_total
            lines.append(
                f"`{_bar(fraction)}` {self.channels_done}/{self.channels_total} channels"
                f"  ({fraction * 100:.0f}%)"
            )
        if self.current_channel and not self.over:
            lines.append(f"Reading `#{self.current_channel}`")

        lines.append(
            f"**{self.messages_seen:,}** messages read \u2014 "
            f"**{self.messages_counted:,}** counted in total"
        )
        if self.quiet and not self.over:
            lines.append("Discord is making the bot wait. It carries on by itself.")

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
            lines.append(f"Could not be read: {shown}{extra}")

        lines.append(f"_Elapsed {elapsed}._")
        if not self.over:
            lines.append(
                "_Points stay as they are until a channel has been read again, and ranks never go "
                "down, so nobody loses anything while this runs._"
            )
        return "\n".join(lines)


def _same_text(text: str, earlier: str) -> bool:
    """Whether two messages say the same thing, give or take a character or two."""
    if text == earlier:
        return True
    # Two cheap upper bounds come first. Only a pair that could still be close
    # enough pays for the full comparison, which is slow on long messages.
    if 2 * min(len(text), len(earlier)) < REPEAT_LIKENESS * (len(text) + len(earlier)):
        return False
    matcher = difflib.SequenceMatcher(None, text, earlier)
    return matcher.quick_ratio() >= REPEAT_LIKENESS and matcher.ratio() >= REPEAT_LIKENESS


@dataclass(slots=True)
class RankJob:
    guild_id: int
    message_id: int
    user_id: int
    channel_id: int
    created_at: float
    attempts: int = 0


class ProgressionCog(commands.Cog):
    """Count what members contribute and give each of them the rank it has earned."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.queue: asyncio.Queue[RankJob] = asyncio.Queue()
        self._worker: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._readouts: set[asyncio.Task[Any]] = set()
        self._startup_ready = asyncio.Event()
        self._prepared: set[int] = set()
        self._fingerprints: dict[int, deque[tuple[float, str]]] = defaultdict(deque)
        # The newest message judged in every channel at the moment the bot
        # last lost touch with Discord. What came after it was never seen.
        self._resume_from: dict[int, int] | None = {}
        self._scan_lock = asyncio.Lock()
        self._scan: RecountProgress | None = None

    async def cog_load(self) -> None:
        # Before the bot connects, so that a message arriving in the first
        # second cannot hide everything written while the bot was off.
        self._resume_from = await self.bot.db.latest_rank_message_ids()
        self._worker = asyncio.create_task(self._worker_loop(), name="debate_rank_worker")
        self.voice_loop.start()

    async def cog_unload(self) -> None:
        self.voice_loop.cancel()
        running = [task for task in (self._worker, *self._tasks) if task is not None]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        if self._readouts:
            # A moment to say that the scan was cut short, and will carry on.
            _, late = await asyncio.wait(self._readouts, timeout=3)
            for task in late:
                task.cancel()

    @staticmethod
    def _background(
        work: Coroutine[Any, Any, Any], name: str, group: set[asyncio.Task[Any]]
    ) -> asyncio.Task[Any]:
        task = asyncio.create_task(work, name=name)
        group.add(task)
        task.add_done_callback(group.discard)
        return task

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        resume_from, self._resume_from = self._resume_from or {}, None
        for guild in self.bot.guilds:
            self._background(self._start_counting(guild, resume_from), f"rank_start_{guild.id}", self._tasks)

    @commands.Cog.listener()
    async def on_disconnect(self) -> None:
        # Only the first drop in a row counts: Discord may cut the line several
        # times before it lets the bot back in.
        if self._resume_from is None:
            self._resume_from = await self.bot.db.latest_rank_message_ids()

    @commands.Cog.listener()
    async def on_resumed(self) -> None:
        self._resume_from = None  # Discord replays what was missed by itself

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
        await self._enqueue_message(message)

    # The raw events, because the ordinary ones are only sent for messages the
    # bot still remembers. A purge of last week's spam would otherwise leave
    # every deleted message counted.
    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        await self.bot.db.record_deleted_rank_messages([payload.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        await self.bot.db.record_deleted_rank_messages(list(payload.message_ids))

    async def _start_counting(self, guild: discord.Guild, resume_from: dict[int, int]) -> None:
        if guild.id not in self._prepared:
            self._prepared.add(guild.id)
            try:
                # Bounded, because everything that grants a role waits on the
                # event set below. Preparation that overruns is logged and left
                # behind rather than allowed to hold the rest of the cog back.
                await asyncio.wait_for(self._prepare_roles(guild), timeout=STARTUP_PREP_TIMEOUT)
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

        progress = RecountProgress()
        flag = f"{FULL_HISTORY_FLAG}_{guild.id}"
        if await self.bot.db.migration_flag_exists(flag):
            # Every start: collect what was written while the bot was away.
            whole = await self.bot.db.is_rank_rebuild_unfinished(guild.id)
            scan = self._run_scan(guild, progress, resume_from=resume_from)
        else:
            whole = True
            scan = self._run_scan(guild, progress, rebuild=True)
        if whole:
            self._background(self._follow(progress, guild), f"rank_readout_{guild.id}", self._readouts)
        await scan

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
        self, guild: discord.Guild, progress: RecountProgress | None = None
    ) -> None:
        await self._chunk_guild(guild)
        members = [member for member in guild.members if not member.bot]
        if progress is not None:
            progress.phase = "Applying ranks"
            progress.members_total, progress.members_done = len(members), 0
        for member in members:
            before = self._rank_index_of(member)
            await self._reconcile_member(member, announce=False)
            if progress is not None:
                progress.members_done += 1
                if self._rank_index_of(member) > before:
                    progress.promotions += 1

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

    @staticmethod
    def _repeats(recent: deque[tuple[float, str]], text: str, created_at: float) -> bool:
        """Whether a member already wrote this, or nearly this, within a day."""
        while recent and abs(created_at - recent[0][0]) > REPEAT_WINDOW_SECONDS:
            recent.popleft()
        repeated = any(_same_text(text, earlier) for _, earlier in recent)
        recent.append((created_at, text))
        while len(recent) > REPEAT_MEMORY:
            recent.popleft()
        return repeated

    def _readable(self, message: discord.Message) -> str | None:
        """The text that is judged, or None when the message cannot count."""
        if message.type not in COUNTED_MESSAGE_TYPES:
            return None  # "Asha pinned a message": Discord wrote that, not Asha
        return self._prefilter(message.content or "")

    async def _enqueue_message(self, message: discord.Message) -> None:
        created_at = message.created_at.timestamp()
        text = self._readable(message)
        if text is None or self._repeats(self._fingerprints[message.author.id], text, created_at):
            await self.bot.db.save_rank_message(
                message_id=message.id, user_id=message.author.id, channel_id=message.channel.id,
                created_at=created_at, counted=False,
            )
            return
        await self.queue.put(RankJob(
            guild_id=message.guild.id, message_id=message.id, user_id=message.author.id,
            channel_id=message.channel.id, created_at=created_at,
        ))

    async def _worker_loop(self) -> None:
        # Never waits for startup preparation. It once did, and one hung step
        # there then stopped all counting for as long as the bot ran. Writing
        # a counted message down is always safe; only granting a role has to
        # wait, and that is decided where the role is granted.
        while True:
            job = await self.queue.get()
            try:
                await self._count_message(job)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Could not count message %s", job.message_id)
                self._retry_job(job)
            finally:
                self.queue.task_done()

    async def _count_message(self, job: RankJob) -> None:
        """Write one message down. It has already passed every test of its text."""
        db = self.bot.db
        async with get_user_lock(job.guild_id, job.user_id):
            if await db.has_rank_message(job.message_id) or await db.is_rank_message_deleted(job.message_id):
                return
            counted = not await db.is_message_moderated(job.message_id)
            if counted:
                per_minute = await db.count_rank_messages_in_window(
                    job.user_id, job.created_at - 60, job.created_at + 1
                )
                counted = per_minute < MAX_COUNTED_PER_MINUTE
            inserted = await db.save_rank_message(
                message_id=job.message_id, user_id=job.user_id, channel_id=job.channel_id,
                created_at=job.created_at, counted=counted,
            )
        if not (inserted and counted):
            return
        guild = self.bot.get_guild(job.guild_id)
        member = guild.get_member(job.user_id) if guild else None
        # Skipped rather than awaited while startup preparation is running:
        # every member is checked at the end of it anyway.
        if member and self._startup_ready.is_set():
            await self._reconcile_member(member, announce=True)

    def _retry_job(self, job: RankJob) -> None:
        """Try a job again later, but not forever.

        An endless retry loop is indistinguishable from a stalled bot, so past
        MAX_JOB_ATTEMPTS the message is left out and the log says so.
        """
        job.attempts += 1
        if job.attempts > MAX_JOB_ATTEMPTS:
            log.warning("Giving up on message %s after %d attempts", job.message_id, job.attempts - 1)
            return
        self._background(self._requeue_later(job), f"rank_retry_{job.message_id}", self._tasks)

    async def _requeue_later(self, job: RankJob) -> None:
        await asyncio.sleep(min(300, 2 ** min(job.attempts, 8)))
        await self.queue.put(job)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    @app_commands.command(
        name="rankrecount",
        description="Rebuild every rank count from message history (admin).",
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def rank_recount(self, interaction: discord.Interaction) -> None:
        """Read all history again so that every count follows the current rules.

        Voice credit is left alone: the seconds are stored as they are and
        turned into points on every read, so there is nothing to rebuild.
        """
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("This only works inside a server.", ephemeral=True)
            return
        progress = self._scan
        if progress is None or progress.over:
            # Noted at once: a second use of the command a moment later has to
            # find this scan and not start another one behind it.
            progress = self._scan = RecountProgress()
            self._background(self._run_scan(guild, progress, rebuild=True), "rank_recount", self._tasks)
        await interaction.response.send_message(progress.render(), ephemeral=True)
        await self._background(self._follow(progress, guild, interaction), "rank_readout", self._readouts)

    # ------------------------------------------------------------------
    # Reading history
    # ------------------------------------------------------------------

    async def _run_scan(
        self,
        guild: discord.Guild,
        progress: RecountProgress,
        *,
        rebuild: bool = False,
        resume_from: dict[int, int] | None = None,
    ) -> None:
        """Count everything that is not counted yet, then hand out the ranks."""
        async with self._scan_lock:
            if rebuild:
                self._scan = progress
                await self.bot.db.begin_rank_rebuild(guild.id)
                # Noted now and not at the end: after a restart the scan has to
                # carry on from its bookmarks instead of starting over.
                await self.bot.db.set_migration_flag(f"{FULL_HISTORY_FLAG}_{guild.id}")
            elif await self.bot.db.is_rank_rebuild_unfinished(guild.id):
                self._scan = progress
            counter = asyncio.create_task(self._keep_count(progress), name="rank_scan_counter")
            try:
                await self._read_history(guild, progress, resume_from or {}, whole=self._scan is progress)
                if progress.messages_seen:
                    await self._reconcile_all_members(guild, progress)
                _, progress.messages_counted = await self.bot.db.count_all_rank_messages()
                progress.end()
                log.info(
                    "Message history for guild %s: %d channels, %d messages read, %d counted in total",
                    guild.id, progress.channels_total, progress.messages_seen, progress.messages_counted,
                )
            except asyncio.CancelledError:
                progress.end("the bot was switched off. It carries on from here at the next start.")
                raise
            except Exception as exc:
                log.exception("Reading the message history of guild %s failed", guild.id)
                progress.end(f"{type(exc).__name__}: {exc}"[:300])
            finally:
                counter.cancel()
                if self._scan is progress:
                    self._scan = None

    async def _keep_count(self, progress: RecountProgress) -> None:
        """Refresh the parts of the readout that the scan itself does not set."""
        seen, since = -1, time.monotonic()
        while True:
            _, progress.messages_counted = await self.bot.db.count_all_rank_messages()
            now = time.monotonic()
            if progress.messages_seen != seen:
                seen, since = progress.messages_seen, now
            progress.quiet = bool(progress.current_channel) and now - since > QUIET_WARNING_SECONDS
            await asyncio.sleep(PROGRESS_EDIT_INTERVAL)

    async def _follow(
        self,
        progress: RecountProgress,
        guild: discord.Guild,
        interaction: discord.Interaction | None = None,
    ) -> None:
        """Keep one message up to date until the scan is over.

        Discord lets a reply to a command be edited for fifteen minutes. After
        that, and for a scan that nobody asked for, the readout moves to the
        bot log -- as a single message that is edited, not a new one each time.
        """
        in_log: discord.Message | None = None
        while True:
            over, text = progress.over, progress.render()
            if interaction is not None:
                try:
                    await interaction.edit_original_response(content=text)
                except (discord.HTTPException, *CONNECTION_LOST):
                    interaction = None
            if interaction is None:
                in_log = await self._show_in_log(guild, in_log, progress, text)
            if over:
                return
            pause = PROGRESS_EDIT_INTERVAL if interaction is not None else PROGRESS_LOG_INTERVAL
            try:
                await asyncio.wait_for(progress.ended.wait(), timeout=pause)
            except asyncio.TimeoutError:
                pass

    async def _show_in_log(
        self, guild: discord.Guild, message: discord.Message | None, progress: RecountProgress, text: str
    ) -> discord.Message | None:
        color = discord.Color.red() if progress.failed else (
            discord.Color.green() if progress.finished else discord.Color.blue()
        )
        embed = make_embed(title="Counting the message history", description=text, color=color)
        try:
            if message is not None:
                return await message.edit(embed=embed)
            channel = await resolve_log_channel(self.bot, guild, "bot_log")
            return await channel.send(embed=embed) if channel is not None else None
        except (discord.HTTPException, *CONNECTION_LOST):
            log.debug("Could not show the scan progress in the bot log", exc_info=True)
            return message

    async def _read_history(
        self, guild: discord.Guild, progress: RecountProgress, resume_from: dict[int, int], *, whole: bool
    ) -> None:
        progress.phase = "Looking for channels and threads"
        channels = await self._backfill_channels(guild)
        progress.phase = "Reading channel history"
        progress.channels_total = len(channels)
        waiting = deque((channel, 1) for channel in channels)
        while waiting:
            channel, attempt = waiting.popleft()
            name = getattr(channel, "name", str(channel.id))
            progress.current_channel = name
            try:
                await self._read_channel(guild, channel, resume_from.get(channel.id, 0), progress)
            except discord.NotFound:
                log.info("Channel %s was deleted before its history could be read", channel.id)
            except discord.Forbidden:
                log.warning("The bot may not read the history of #%s (%s)", name, channel.id)
                progress.skipped.append(name)
            except (discord.HTTPException, asyncio.TimeoutError, *CONNECTION_LOST) as exc:
                # One channel in trouble must not cost the others their turn.
                # Its bookmark stands, so a later try carries on from there.
                log.warning("Reading #%s stopped (try %d): %s", name, attempt, exc)
                if attempt < MAX_CHANNEL_ATTEMPTS:
                    waiting.append((channel, attempt + 1))
                    await asyncio.sleep(attempt * 2)
                    continue
                progress.skipped.append(name)
            progress.channels_done += 1
        progress.current_channel = ""
        if whole:
            read = {channel.id for channel in channels}
            await self.bot.db.drop_rank_channels([
                channel.id for channel in (*guild.text_channels, *guild.threads) if channel.id not in read
            ])

    async def _read_channel(
        self, guild: discord.Guild, channel: Any, newest_known: int, progress: RecountProgress
    ) -> None:
        """Read one channel from its bookmark to its newest message."""
        db = self.bot.db
        bookmark = await db.get_rank_cursor(guild.id, channel.id)
        if bookmark is None:
            after, started_at = 0, time.time()
        elif bookmark["complete"]:
            # Counted up to here already. What can be missing is only what was
            # written after the last message the bot saw before it went away.
            after, started_at = max(int(bookmark["after_message_id"]), newest_known), 0.0
            last = getattr(channel, "last_message_id", None)
            if last is not None and last <= after:
                return
        else:
            after, started_at = int(bookmark["after_message_id"]), float(bookmark["started_at"])
        await db.open_rank_channel(guild.id, channel.id, after_message_id=after, started_at=started_at)

        recent: dict[int, deque[tuple[float, str]]] = defaultdict(deque)
        page: list[discord.Message] = []
        # limit is a total, not a page size: None is what reads everything.
        async for message in channel.history(
            limit=None, after=discord.Object(id=after) if after else None, oldest_first=True
        ):
            page.append(message)
            after = message.id
            if len(page) >= HISTORY_PAGE:
                await self._save_page(guild, channel, page, recent, started_at)
                progress.messages_seen += len(page)
                page = []
        if page:
            await self._save_page(guild, channel, page, recent, started_at)
            progress.messages_seen += len(page)
        await db.finish_rank_channel(guild.id, channel.id, read_up_to=after, started_at=started_at)

    async def _save_page(
        self,
        guild: discord.Guild,
        channel: Any,
        page: list[discord.Message],
        recent: dict[int, deque[tuple[float, str]]],
        started_at: float,
    ) -> None:
        """Judge a page of history by the same rules as a new message, and save it."""
        written = [m for m in page if not m.author.bot and m.webhook_id is None]
        acted_on = await self.bot.db.moderated_message_ids([m.id for m in written])
        rows: list[tuple[int, int, float, bool]] = []
        for message in written:
            created_at = message.created_at.timestamp()
            text = self._readable(message)
            counts = (
                text is not None
                and not self._repeats(recent[message.author.id], text, created_at)
                and message.id not in acted_on
            )
            rows.append((message.id, message.author.id, created_at, counts))
        await self.bot.db.save_rank_page(
            guild.id, channel.id, rows, read_up_to=page[-1].id,
            started_at=started_at, per_minute=MAX_COUNTED_PER_MINUTE,
        )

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
