"""Entry point for the Modern Discord Debate Bot."""

from __future__ import annotations

import asyncio
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from cogs.ai_moderation import EscalationReviewButton
from cogs.arena import ChangeMyMindButton, TimerControlButton
from cogs.channels import ChannelLockButton
from cogs.debate import DebateActionButton
from cogs.moderation import ModActionButton
from cogs.polls import PollActionButton
from cogs.roles import SelfRoleHubButton
from cogs.tickets import TicketControlButton, TicketOpenButton
from cogs.topics import DailyTopicButton, SuggestReviewButton, WeeklyTopicButton
from cogs.utility import AckButton
from config import Config, load_config
from database import Database

EXTENSIONS = (
    "cogs.debate",
    "cogs.polls",
    "cogs.roles",
    "cogs.channels",
    "cogs.moderation",
    "cogs.mute",
    "cogs.ai_moderation",
    "cogs.progression",
    "cogs.guide",
    "cogs.community",
    "cogs.personal_rooms",
    "cogs.tickets",
    "cogs.panels",
    "cogs.rankings",
    "cogs.topics",
    "cogs.arena",
    "cogs.utility",
)

log = logging.getLogger("debate_bot")


class DebateBot(commands.Bot):
    """Custom discord.py Bot with SQLite persistence and persistent DynamicItem buttons."""

    def __init__(self, config: Config, db: Database) -> None:
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        intents.voice_states = True
        super().__init__(command_prefix=commands.when_mentioned, intents=intents)
        self.config = config
        self.db = db
        self.started_at = time.time()

    async def setup_hook(self) -> None:
        await self.db.connect()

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
        )

        for ext in EXTENSIONS:
            await self.load_extension(ext)
            log.info("Loaded extension: %s", ext)

        self.tree.on_error = self.on_app_command_error

        if self.config.guild_id:
            guild = discord.Object(id=self.config.guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info(
                "Synced %d slash command(s) to guild %s",
                len(synced),
                self.config.guild_id,
            )
        else:
            synced = await self.tree.sync()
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
        await self.db.close()


async def main() -> None:
    config = load_config()
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )
    db = Database(config.db_path)
    bot = DebateBot(config=config, db=db)
    async with bot:
        await bot.start(config.token)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
