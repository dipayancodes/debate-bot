"""Entry point for the Modern Discord Debate Bot."""

from __future__ import annotations

import asyncio
import logging
import logging.handlers
import signal
import time
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from cogs.ai_moderation import EscalationReviewButton
from cogs.arena import ChangeMyMindButton, TimerControlButton
from cogs.automate import AutomateUndoButton
from cogs.channels import ChannelLockButton
from cogs.debate import DebateActionButton
from cogs.home_turf import HostApplyButton, HostReviewButton
from cogs.moderation import ModActionButton
from cogs.polls import PollActionButton
from cogs.roles import SelfRoleHubButton
from cogs.tickets import TicketControlButton, TicketOpenButton
from cogs.topics import DailyTopicButton, SuggestReviewButton, WeeklyTopicButton
from cogs.utility import AckButton
from config import Config, load_config
from database import Database
from utils.command_replies import MemberCommandTree
from utils.log_hub import LogHub
from utils.progression import apply_threshold_overrides
from utils.registry import ObjectRegistry
from utils.search_and_ai import close_ai_clients

EXTENSIONS = (
    # First, so that problems while loading the rest reach bot-errors.
    "cogs.server_logs",
    "cogs.debate",
    "cogs.polls",
    "cogs.roles",
    "cogs.channels",
    "cogs.moderation",
    "cogs.mute",
    "cogs.muted_rooms",
    "cogs.ai_moderation",
    "cogs.signposts",
    "cogs.progression",
    "cogs.milestones",
    "cogs.guide",
    "cogs.community",
    "cogs.personal_rooms",
    "cogs.voice_activities",
    "cogs.tickets",
    "cogs.panels",
    "cogs.rankings",
    "cogs.topics",
    "cogs.news",
    "cogs.arena",
    "cogs.utility",
    "cogs.invites",
    "cogs.home_turf",
    "cogs.automate",
)

log = logging.getLogger("debate_bot")

# A deleted or edited message can only be logged with its text while the bot
# still remembers it. The library keeps 1,000 by default, about an hour of a
# busy evening.
REMEMBERED_MESSAGES = 5000


class DebateBot(commands.Bot):
    """Custom discord.py Bot with SQLite persistence and persistent DynamicItem buttons."""

    def __init__(self, config: Config, db: Database) -> None:
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        intents.voice_states = True
        super().__init__(
            command_prefix=commands.when_mentioned, intents=intents, max_messages=REMEMBERED_MESSAGES,
            tree_cls=MemberCommandTree,
        )
        self.config = config
        self.db = db
        self.registry = ObjectRegistry(db)
        self.log_hub = LogHub(self)
        self.started_at = time.time()
        self.synced_command_count = 0

    async def setup_hook(self) -> None:
        # Apply the configured progression ladder before any cog reads it.
        apply_threshold_overrides(self.config.progression_thresholds)

        await self.db.connect()
        await self.registry.load()
        # A debate that starts or ends becomes an event any cog can listen to.
        self.db.on_event = self.dispatch

        # Register all persistent DynamicItem buttons so they keep working across restarts.
        self.add_dynamic_items(
            DebateActionButton,
            PollActionButton,
            ModActionButton,
            EscalationReviewButton,
            SelfRoleHubButton,
            ChannelLockButton,
            TicketOpenButton,
            TicketControlButton,
            DailyTopicButton,
            WeeklyTopicButton,
            SuggestReviewButton,
            TimerControlButton,
            ChangeMyMindButton,
            AckButton,
            AutomateUndoButton,
            HostApplyButton,
            HostReviewButton,
        )

        for ext in EXTENSIONS:
            await self.load_extension(ext)
            log.info("Loaded extension: %s", ext)

        self.tree.on_error = self.on_app_command_error

        if self.config.guild_id:
            guild = discord.Object(id=self.config.guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            self.synced_command_count = len(synced)
            log.info(
                "Synced %d slash command(s) to guild %s",
                len(synced),
                self.config.guild_id,
            )
        else:
            synced = await self.tree.sync()
            self.synced_command_count = len(synced)
            log.info("Synced %d global slash command(s)", len(synced))

    async def on_ready(self) -> None:
        assert self.user is not None
        log.info("Logged in as %s (ID: %s)", self.user, self.user.id)
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="debates • /help",
            )
        )

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        if isinstance(error, app_commands.MissingPermissions):
            missing = ", ".join(p.replace("_", " ").title() for p in error.missing_permissions)
            msg = f"You need the following permission(s): **{missing}**."
        elif isinstance(error, app_commands.BotMissingPermissions):
            missing = ", ".join(p.replace("_", " ").title() for p in error.missing_permissions)
            msg = f"I am missing the following permission(s): **{missing}**."
        elif isinstance(error, app_commands.CommandOnCooldown):
            msg = f"Slow down! Try again in `{error.retry_after:.1f}s`."
        elif isinstance(error, app_commands.NoPrivateMessage):
            msg = "This command can only be used inside a server."
        else:
            log.exception("Unhandled slash command error", exc_info=error)
            msg = "Something went wrong while running that command."
        self.dispatch("app_command_failed", interaction, error)

        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except discord.HTTPException:
            # Interaction may have expired (10062) or message already removed (10008).
            pass

    async def close(self) -> None:
        await super().close()
        try:
            await close_ai_clients()
        except Exception:
            log.debug("Closing shared AI clients failed", exc_info=True)
        await self.db.close()


def _configure_logging(config: Config) -> None:
    """Console logging plus an optional rotating file, with noisy libraries tamed."""
    level = getattr(logging, config.log_level, logging.INFO)
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)-28s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root.addHandler(console)

    if config.log_file:
        try:
            path = Path(config.log_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            rotating = logging.handlers.RotatingFileHandler(
                path, maxBytes=5_000_000, backupCount=5, encoding="utf-8"
            )
            rotating.setFormatter(fmt)
            root.addHandler(rotating)
        except OSError:
            log.warning("Could not open LOG_FILE %r; logging to console only", config.log_file)

    # These are chatty at INFO and drown out the bot's own records.
    logging.getLogger("discord.gateway").setLevel(logging.WARNING)
    logging.getLogger("discord.client").setLevel(logging.WARNING)
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("groq").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("trafilatura").setLevel(logging.ERROR)


async def main() -> None:
    config = load_config()
    _configure_logging(config)

    db = Database(config.db_path)
    bot = DebateBot(config=config, db=db)

    # SIGTERM arrives from Docker/systemd; without this the bot is killed before
    # cogs unload, leaving timers mid-flight and the WAL unchecked.
    loop = asyncio.get_running_loop()
    stopping = asyncio.Event()

    def _request_stop() -> None:
        if not stopping.is_set():
            stopping.set()
            log.info("Shutdown signal received; closing cleanly...")
            loop.create_task(bot.close())

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is None:
            continue
        try:
            loop.add_signal_handler(sig, _request_stop)
        except NotImplementedError:
            # Windows does not support add_signal_handler; KeyboardInterrupt covers it.
            pass

    async with bot:
        await bot.start(config.token)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    except RuntimeError as exc:
        logging.getLogger("debate_bot").critical("Fatal startup error: %s", exc)
        raise SystemExit(1) from exc
