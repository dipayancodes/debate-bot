"""Delivers entries to the log channels.

Everything that writes to a log goes through one hub, which exists for three
reasons:

* **Nothing is posted until the log channels exist.** A channel is found by its
  key in the registry, so before /automate has run every call here does
  nothing at all.
* **Busy moments stay cheap.** Entries wait a moment and are sent together.
  Fifty people leaving a voice channel is a few messages, not fifty.
* **Logging can never break the thing being logged.** Failures are swallowed
  here and written to the console.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import traceback
from collections import Counter, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterator

import discord

from config import is_secret_setting
from utils.embeds import Colors
from utils.registry import LOGS_CATEGORY, ObjectRegistry

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.log_hub")

BATCH_SECONDS = 1.5
MAX_WAITING = 400
EMBEDS_PER_MESSAGE = 10
CHARACTERS_PER_MESSAGE = 5800  # Discord allows 6000 across all embeds
LINES_PER_EMBED = 3800


@dataclass(slots=True)
class _Entry:
    embed: discord.Embed | None = None
    line: str | None = None
    # Anything below makes the entry travel in a message of its own.
    content: str | None = None
    files: list[discord.File] = field(default_factory=list)
    view: discord.ui.View | None = None
    mentions: discord.AllowedMentions | None = None

    @property
    def alone(self) -> bool:
        return bool(self.content or self.files or self.view)


class LogHub:
    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self._waiting: dict[tuple[int, int], deque[_Entry]] = {}
        self._skipped: Counter[tuple[int, int]] = Counter()
        self._senders: dict[tuple[int, int], asyncio.Task[None]] = {}
        self._quiet: Counter[int] = Counter()

    # -- where things go ---------------------------------------------------

    def is_active(self, guild: discord.Guild) -> bool:
        """Whether the owner has set the logs up on this server."""
        registry = getattr(self.bot, "registry", None)
        return isinstance(registry, ObjectRegistry) and registry.id(guild.id, LOGS_CATEGORY) is not None

    def channel_id(self, guild: discord.Guild, destination: str | int | None) -> int | None:
        """``destination`` is a log's key, or the ID of one that already existed."""
        if destination is None or not self.is_active(guild):
            return None
        if isinstance(destination, int):
            return destination
        return self.bot.registry.id(guild.id, destination)

    # -- the bot's own bulk changes ------------------------------------------

    @contextmanager
    def quiet(self, guild_id: int) -> Iterator[None]:
        """Do not log the bot's own changes while /automate is running.

        The run writes one complete report instead. Without this, creating the
        log channels would fill them with entries about their own creation.
        """
        self._quiet[guild_id] += 1
        try:
            yield
        finally:
            self._quiet[guild_id] -= 1

    def is_quiet(self, guild_id: int) -> bool:
        return self._quiet[guild_id] > 0

    # -- adding entries ------------------------------------------------------

    def push(
        self,
        guild: discord.Guild,
        destination: str | int | None,
        embed: discord.Embed,
        *,
        content: str | None = None,
        files: list[discord.File] | None = None,
        view: discord.ui.View | None = None,
        mentions: discord.AllowedMentions | None = None,
    ) -> bool:
        """Queue an entry. False when that log does not exist yet."""
        return self._add(guild, destination, _Entry(
            embed=embed, content=content, files=files or [], view=view, mentions=mentions
        ))

    def line(self, guild: discord.Guild, destination: str | int | None, text: str) -> bool:
        """Queue a one-line entry. Lines that arrive together share one box."""
        return self._add(guild, destination, _Entry(line=f"<t:{int(time.time())}:T> {text}"[:1000]))

    def _add(self, guild: discord.Guild, destination: str | int | None, entry: _Entry) -> bool:
        channel_id = self.channel_id(guild, destination)
        if channel_id is None:
            return False
        key = (guild.id, channel_id)
        queue = self._waiting.setdefault(key, deque())
        if len(queue) >= MAX_WAITING:
            queue.popleft()
            self._skipped[key] += 1
        queue.append(entry)
        sender = self._senders.get(key)
        if sender is None or sender.done():
            self._senders[key] = asyncio.create_task(self._send_all(key), name=f"log-{channel_id}")
        return True

    # -- sending ---------------------------------------------------------------

    async def _send_all(self, key: tuple[int, int]) -> None:
        queue = self._waiting[key]
        target = self.bot.get_partial_messageable(key[1], guild_id=key[0])
        while queue:
            await asyncio.sleep(BATCH_SECONDS)
            while queue:
                kwargs = self._next_message(key, queue)
                try:
                    await target.send(**kwargs)
                except discord.NotFound:
                    log.warning("Log channel %s no longer exists; its entries are dropped", key[1])
                    queue.clear()
                except discord.HTTPException as exc:
                    log.warning("Could not write to log channel %s: %s", key[1], exc)
                except Exception:
                    # Below ERROR on purpose: this must not feed bot-errors,
                    # which is itself delivered from here.
                    log.warning("Unexpected problem writing to log channel %s", key[1], exc_info=True)

    def _next_message(self, key: tuple[int, int], queue: deque[_Entry]) -> dict[str, Any]:
        """Take as many waiting entries as fit in one message."""
        first = queue[0]
        if first.alone:
            queue.popleft()
            kwargs: dict[str, Any] = {
                "content": first.content, "embed": first.embed,
                "allowed_mentions": first.mentions or discord.AllowedMentions.none(),
            }
            if first.files:
                kwargs["files"] = first.files
            if first.view is not None:
                kwargs["view"] = first.view
            return kwargs

        embeds: list[discord.Embed] = []
        used = 0
        while queue and not queue[0].alone and len(embeds) < EMBEDS_PER_MESSAGE:
            room = CHARACTERS_PER_MESSAGE - used
            if queue[0].line is not None:
                if embeds and len(queue[0].line) > room:
                    break
                embed = self._join_lines(queue, min(room, LINES_PER_EMBED))
            else:
                embed = queue[0].embed
                assert embed is not None
                if embeds and len(embed) > room:
                    break
                queue.popleft()
            embeds.append(embed)
            used += len(embed)
        skipped = self._skipped.pop(key, 0)
        if skipped:
            embeds[-1].set_footer(text=f"{skipped} older entries were skipped: too much happened at once")
        return {"embeds": embeds, "allowed_mentions": discord.AllowedMentions.none()}

    @staticmethod
    def _join_lines(queue: deque[_Entry], limit: int) -> discord.Embed:
        lines: list[str] = []
        length = 0
        while queue and queue[0].line is not None:
            line = queue[0].line
            if lines and length + len(line) + 1 > limit:
                break
            lines.append(line)
            length += len(line) + 1
            queue.popleft()
        return discord.Embed(description="\n".join(lines), color=Colors.NEUTRAL)

    async def flush(self, timeout: float = 5.0) -> None:
        """Give waiting entries a moment to go out, for a clean shutdown."""
        senders = [task for task in self._senders.values() if not task.done()]
        if senders:
            _done, pending = await asyncio.wait(senders, timeout=timeout)
            for task in pending:
                task.cancel()


# ---------------------------------------------------------------------------
# The bot's own errors
# ---------------------------------------------------------------------------

_WEBHOOK_RE = re.compile(r"https://(?:[\w-]+\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\S+", re.I)
_TOKEN_RE = re.compile(r"\b[\w-]{23,30}\.[\w-]{6,8}\.[\w-]{25,}\b")
_KEY_RE = re.compile(r"\b(?:gsk_|sk-|xai-|ghp_|gho_|github_pat_)[-_A-Za-z0-9]{16,}")


def hide_secrets(text: str) -> str:
    """Remove credentials from text that is about to be posted.

    An error message can quote the request that failed, including its key. The
    log channel is private, but people take screenshots of errors.
    """
    for name, value in os.environ.items():
        if len(value) >= 8 and is_secret_setting(name):
            text = text.replace(value, "[hidden]")
    for pattern in (_WEBHOOK_RE, _TOKEN_RE, _KEY_RE):
        text = pattern.sub("[hidden]", text)
    return text


class ErrorReporter(logging.Handler):
    """Copies the bot's errors from the console into the bot-errors channel.

    The same error repeating is posted once every ten minutes with a count,
    because a broken loop would otherwise post the same thing for ever.
    """

    REPEAT_SECONDS = 600
    MAX_EARLY = 20

    def __init__(self, hub: LogHub) -> None:
        super().__init__(level=logging.ERROR)
        self._hub = hub
        self._loop = asyncio.get_running_loop()
        self._last_sent: dict[str, float] = {}
        self._repeats: Counter[str] = Counter()
        # Errors from before the bot is connected wait here.
        self._early: deque[tuple[str, str, str]] = deque(maxlen=self.MAX_EARLY)

    def emit(self, record: logging.LogRecord) -> None:
        # The hub's own problems must never come back to the hub. And Discord
        # drops every bot's connection now and then; the library reports that
        # as an error although it reconnects by itself a second later.
        if record.name == log.name or str(record.msg).startswith("Attempting a reconnect"):
            return
        try:
            message = record.getMessage()
            trace = ""
            where = f"{record.name}:{record.lineno}"
            if record.exc_info and record.exc_info[1] is not None:
                exc = record.exc_info[1]
                frames = traceback.extract_tb(exc.__traceback__)
                if frames:
                    where = f"{type(exc).__name__} at {os.path.basename(frames[-1].filename)}:{frames[-1].lineno}"
                trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            self._loop.call_soon_threadsafe(self._report, where, message, trace)
        except RuntimeError:
            pass  # the loop has closed; the console still has the record
        except Exception:
            self.handleError(record)

    def _report(self, where: str, message: str, trace: str) -> None:
        now = time.monotonic()
        if now - self._last_sent.get(where, -self.REPEAT_SECONDS) < self.REPEAT_SECONDS:
            self._repeats[where] += 1
            return
        guild = self._home_guild()
        if guild is None:
            self._early.append((where, message, trace))
            return
        if self._hub.push(guild, "bot-errors", self._embed(where, message, trace)):
            self._last_sent[where] = now

    def report_early(self) -> None:
        """Post what went wrong before the bot was connected."""
        waiting, self._early = list(self._early), deque(maxlen=self.MAX_EARLY)
        for item in waiting:
            self._report(*item)

    def _home_guild(self) -> discord.Guild | None:
        bot = self._hub.bot
        return bot.get_guild(bot.config.guild_id) if bot.config.guild_id else None

    def _embed(self, where: str, message: str, trace: str) -> discord.Embed:
        embed = discord.Embed(
            title="🐞 Something went wrong in the bot",
            description=hide_secrets(message)[:1500],
            color=Colors.DANGER,
            timestamp=discord.utils.utcnow(),
        )
        if trace:
            # The end of a trace names the actual problem.
            tail = hide_secrets(trace).replace("```", "'''")[-1800:]
            embed.description = f"{embed.description}\n```py\n{tail}\n```"
        repeats = self._repeats.pop(where, 0)
        extra = f" · happened {repeats} more time(s) since the last report" if repeats else ""
        embed.set_footer(text=f"{where}{extra}"[:2048])
        return embed
