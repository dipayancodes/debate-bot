"""Startup-managed plain-text server guide."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import discord
from discord import app_commands
from discord.ext import commands

from utils.automation import Blocked, Context, Plan, Step, undoes
from utils.registry import registered_id
from utils.resolvers import resolve_channel, resolve_role, strip_channel_prefix

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.guide")
_TOKEN_RE = re.compile(r"\{(channel|role):([^{}]+)\}", re.IGNORECASE)

# The guide republishes itself whenever the bot starts. The current text
# describes channels that /automate creates, so on the home server it waits
# until that job has run instead of announcing channels nobody can find.
GUIDE_RELEASED = "guide_released:2026-12-logs-and-home-turf"
_CHANNEL_ALIASES = {
    "general": ("general", "community", "text"),
    "general-2": ("general2", "community", "text"),
    "general-voice": ("general", "voice-channels", "voice"),
    "general-2-voice": ("general2", "voice-channels", "voice"),
    "book-reading-voice": ("bookreading", "englishlearning", "voice"),
    "book-reading-text": ("bookreading", "offtopics", "text"),
    "debate-formats-news": ("debateformats", "structureddebates", "news"),
    "debate-formats-text": ("debateformats", "structureddebates", "text"),
    "lounge-2": ("lounge2", "voice-channels", "voice"),
    "open-mic-and-q-and-a": ("openmicandqa", "stage-channels", "stage_voice"),
    "create-your-own-room": ("jointocreate", "createyourownroom", "voice"),
}
_CHANNEL_CONFIG_FIELDS = {
    "server-guide": "server_guide_channel_id",
    "welcome": "welcome_channel_id",
    "member-milestones": "member_milestones_channel_id",
    "create-your-own-room": "create_room_hub_channel_id",
}
_ROLE_CONFIG_FIELDS = {
    "newcomer": "newcomer_role_id",
    "debater": "debater_role_id",
    "advocate": "advocate_role_id",
    "orator": "orator_role_id",
    "rhetorician": "rhetorician_role_id",
    "strategist": "strategist_role_id",
    "veteran": "veteran_role_id",
    "grandmaster": "grandmaster_role_id",
    "judge": "judge_role_id",
    "head judge": "head_judge_role_id",
    "chief adjudicator": "chief_adjudicator_role_id",
    "coach": "coach_role_id",
    "mentor": "mentor_role_id",
}


def _name_key(value: str) -> str:
    return "".join(ch.casefold() for ch in value if ch.isalnum())


def _chunks(text: str, limit: int = 1950) -> list[str]:
    sections = [part.strip() for part in re.split(r"(?=^##? )", text, flags=re.MULTILINE) if part.strip()]
    output: list[str] = []
    current = ""
    for section in sections:
        if len(section) <= limit:
            if current and len(current) + len(section) + 2 > limit:
                output.append(current)
                current = section
            else:
                current = f"{current}\n\n{section}".strip()
            continue
        if current:
            output.append(current)
            current = ""
        for paragraph in section.split("\n\n"):
            if len(paragraph) <= limit:
                if current and len(current) + len(paragraph) + 2 > limit:
                    output.append(current)
                    current = paragraph
                else:
                    current = f"{current}\n\n{paragraph}".strip()
                continue
            for line in paragraph.splitlines():
                if len(line) > limit:
                    if current:
                        output.append(current)
                        current = ""
                    for start in range(0, len(line), limit):
                        output.append(line[start : start + limit])
                    continue
                if current and len(current) + len(line) + 1 > limit:
                    output.append(current)
                    current = line
                else:
                    current = f"{current}\n{line}".strip()
    if current:
        output.append(current)
    return output


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class GuideCog(commands.Cog):
    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self._synced_guilds: set[int] = set()

    @app_commands.command(
        name="guidepanel",
        description="Publish or refresh the plain-text server guide",
    )
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.guild_only()
    async def guidepanel_cmd(self, interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        channel = await self._guide_channel(interaction.guild)
        if channel is None:
            await interaction.response.send_message(
                "The configured server-guide channel is unavailable.", ephemeral=True
            )
            return

        if await self.is_held(interaction.guild):
            await interaction.response.send_message(
                "The new guide describes channels that `/automate` has not made yet. "
                "Run `/automate` first; it publishes the guide too.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            synced = await self.sync_guide(interaction.guild)
        except Exception:
            log.exception("Could not publish the server guide in guild %s", interaction.guild.id)
            await interaction.followup.send(
                "I couldn't publish the server guide. Check my channel permissions and try again.",
                ephemeral=True,
            )
            return
        if not synced:
            await interaction.followup.send(
                "I couldn't find the configured server-guide channel.", ephemeral=True
            )
            return
        await interaction.followup.send(
            f"Published the plain-text server guide in {channel.mention}.", ephemeral=True
        )

    def _release_flag(self, guild: discord.Guild) -> str:
        return f"{GUIDE_RELEASED}:{guild.id}"

    async def is_held(self, guild: discord.Guild) -> bool:
        """Whether the new guide is still waiting for /automate."""
        if guild.id != self.bot.config.guild_id:
            return False
        return not await self.bot.db.migration_flag_exists(self._release_flag(guild))

    async def release(self, guild: discord.Guild) -> None:
        await self.bot.db.set_migration_flag(self._release_flag(guild))

    async def hold(self, guild: discord.Guild) -> None:
        await self.bot.db.clear_migration_flag(self._release_flag(guild))

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        for guild in self.bot.guilds:
            if guild.id in self._synced_guilds:
                continue
            if await self.is_held(guild):
                log.info("The new server guide will be published when /automate has run")
                continue
            try:
                if await self.sync_guide(guild):
                    self._synced_guilds.add(guild.id)
            except Exception:
                # A missing file, channel, or permission issue must not stop startup.
                log.exception("Could not synchronize the server guide in guild %s", guild.id)

    async def _guide_channel(
        self, guild: discord.Guild
    ) -> discord.TextChannel | discord.Thread | None:
        channel_id = self.bot.config.server_guide_channel_id
        channel = guild.get_channel(channel_id) if channel_id else None
        if isinstance(channel, (discord.TextChannel, discord.Thread)):
            return channel

        if channel_id:
            try:
                fetched = await self.bot.fetch_channel(channel_id)
            except discord.HTTPException as exc:
                log.warning(
                    "Could not fetch configured server-guide channel ID %s in guild %s (%s)",
                    channel_id,
                    guild.id,
                    type(exc).__name__,
                )
            else:
                fetched_guild = getattr(fetched, "guild", None)
                if (
                    isinstance(fetched, (discord.TextChannel, discord.Thread))
                    and fetched_guild is not None
                    and fetched_guild.id == guild.id
                ):
                    return fetched

        resolved = self._channel(guild, "server-guide")
        if isinstance(resolved, (discord.TextChannel, discord.Thread)):
            log.info(
                "Resolved server-guide channel by name in guild %s (configured ID: %s, resolved ID: %s)",
                guild.id,
                channel_id,
                resolved.id,
            )
            return resolved

        log.warning(
            "Server guide channel is unavailable in guild %s (configured ID: %s)",
            guild.id,
            channel_id,
        )
        return None

    def _channel(self, guild: discord.Guild, token: str) -> discord.abc.GuildChannel | None:
        key = token.strip().casefold()
        config_field = _CHANNEL_CONFIG_FIELDS.get(key)
        configured_id = getattr(self.bot.config, config_field, None) if config_field else None
        configured_channel = guild.get_channel(configured_id) if configured_id else None
        if configured_channel is not None:
            return configured_channel
        alias = _CHANNEL_ALIASES.get(key)
        if alias is not None:
            target_name, target_category, target_type = alias
            for candidate in guild.channels:
                category = candidate.category
                if (
                    _name_key(strip_channel_prefix(candidate.name)) == target_name
                    and category is not None
                    and _name_key(category.name) == target_category
                    and candidate.type.name == target_type
                ):
                    return candidate
            log.warning("Server guide channel alias could not be resolved: %s in guild %s", token, guild.id)
            return None
        channel = resolve_channel(guild, key, self.bot.config)
        if channel is not None:
            return channel
        target = _name_key(key)
        for candidate in guild.channels:
            if _name_key(strip_channel_prefix(candidate.name)) == target:
                return candidate
        return None

    def _resolve(self, guild: discord.Guild, source: str) -> str:
        def replace(match: re.Match[str]) -> str:
            kind, name = match.group(1).casefold(), match.group(2).strip()
            if kind == "channel":
                # A channel /automate just made is known by its key at once,
                # while the library only hears about it a moment later.
                own = registered_id(self.bot, guild.id, name.casefold())
                if own is not None:
                    return f"<#{own}>"
                channel = self._channel(guild, name)
                if channel is not None:
                    return f"<#{channel.id}>"
            else:
                config_field = _ROLE_CONFIG_FIELDS.get(name.casefold())
                configured_id = getattr(self.bot.config, config_field, None) if config_field else None
                role = resolve_role(guild, configured_id, name)
                if role is not None:
                    return role.mention
            log.warning("Server guide token could not be resolved: {%s:%s} in guild %s", kind, name, guild.id)
            return f"**{name}**"

        return _TOKEN_RE.sub(replace, source)

    def render(self, guild: discord.Guild) -> list[str]:
        """The guide as the list of messages it is posted as."""
        path = Path(__file__).resolve().parent.parent / "content" / "server_guide.md"
        return _chunks(self._resolve(guild, path.read_text(encoding="utf-8")))

    async def is_current(self, guild: discord.Guild) -> bool:
        """Whether what is posted is exactly what would be posted now."""
        rows = await self.bot.db.get_guide_messages(guild.id)
        return [row["content_hash"] for row in rows] == [_digest(text) for text in self.render(guild)]

    async def posted_texts(self, guild: discord.Guild) -> list[str]:
        """The guide as members see it now, so that it can be put back."""
        channel = await self._guide_channel(guild)
        if channel is None:
            return []
        texts: list[str] = []
        for row in await self.bot.db.get_guide_messages(guild.id):
            try:
                texts.append((await channel.fetch_message(row["message_id"])).content)
            except discord.NotFound:
                continue
        return texts

    async def sync_guide(self, guild: discord.Guild) -> bool:
        return await self.publish(guild, self.render(guild))

    async def publish(self, guild: discord.Guild, chunks: list[str]) -> bool:
        """Make the posted guide match these messages, editing in place."""
        channel = await self._guide_channel(guild)
        if channel is None:
            return False
        hashes = [_digest(chunk) for chunk in chunks]
        rows = await self.bot.db.get_guide_messages(guild.id)

        existing: list[discord.Message] = []
        missing = False
        for row in rows:
            try:
                existing.append(await channel.fetch_message(row["message_id"]))
            except discord.NotFound:
                missing = True
            except discord.HTTPException:
                log.exception("Could not fetch guide message %s", row["message_id"])
                missing = True

        ordered = all(
            left.created_at <= right.created_at for left, right in zip(existing, existing[1:])
        )
        if missing or not ordered:
            await self._remove_guide_messages(channel, rows, existing)
            rows, existing = [], []
        elif not rows:
            existing = await self._find_legacy_guide_messages(channel)
            if existing and not all(
                left.created_at <= right.created_at for left, right in zip(existing, existing[1:])
            ):
                await self._remove_guide_messages(channel, [], existing)
                existing = []

        persisted: list[dict[str, object]] = []
        for index, content in enumerate(chunks):
            if index < len(existing):
                message = existing[index]
                old_hash = rows[index]["content_hash"] if index < len(rows) else None
                if old_hash != hashes[index] or message.content != content or message.embeds:
                    await message.edit(
                        content=content,
                        embeds=[],
                        suppress=True,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
            else:
                message = await channel.send(
                    content=content,
                    allowed_mentions=discord.AllowedMentions.none(),
                    suppress_embeds=True,
                )
            persisted.append({"message_id": message.id, "content_hash": hashes[index]})

        for extra in existing[len(chunks):]:
            try:
                await extra.delete()
            except discord.HTTPException:
                log.warning("Could not remove extra guide message %s", extra.id)
        await self.bot.db.save_guide_messages(guild.id, channel.id, persisted)
        return True

    async def _find_legacy_guide_messages(
        self, channel: discord.TextChannel | discord.Thread
    ) -> list[discord.Message]:
        found: list[discord.Message] = []
        me = self.bot.user
        if me is None:
            return found
        async for message in channel.history(limit=3000, oldest_first=True):
            if message.author.id == me.id and (
                message.content.startswith("# Debate Server Guide")
                or any("Server Guide" in (embed.title or "") for embed in message.embeds)
            ):
                found.append(message)
        return found

    async def _remove_guide_messages(
        self,
        channel: discord.TextChannel | discord.Thread,
        rows: list[dict[str, object]],
        fetched: list[discord.Message],
    ) -> None:
        ids = {int(row["message_id"]) for row in rows}
        ids.update(message.id for message in fetched)
        candidates = {message.id: message for message in fetched}
        for message in await self._find_legacy_guide_messages(channel):
            candidates[message.id] = message
            ids.add(message.id)
        for message_id in ids:
            message = candidates.get(message_id)
            if message is None:
                try:
                    message = await channel.fetch_message(message_id)
                except discord.HTTPException:
                    continue
            try:
                await message.delete()
            except discord.HTTPException:
                log.warning("Could not delete out-of-order guide message %s", message.id)


def _running(ctx: Context) -> GuideCog | None:
    """The loaded guide cog.

    Found by name and never with isinstance: the library loads each cog file
    as a fresh copy, so the running cog's class is not this module's class.
    """
    return ctx.bot.get_cog("GuideCog")  # type: ignore[return-value]


@dataclass(slots=True)
class PublishGuide(Step):
    """Publish the new guide, keeping the old one for Undo."""

    section: str
    about: str = "adds the new channels, Home Turf and how to become a Room Host"
    details: tuple[str, ...] = (
        "also corrects what counts toward ranks and how languages are checked, which no "
        "longer matched the bot",
        "also removes a link to a channel members cannot open",
    )
    # Around thirty messages, edited at the pace Discord allows.
    timeout = 300.0

    async def plan(self, ctx: Context) -> Plan:
        line = f"Server guide: {self.about}"
        cog = _running(ctx)
        if cog is None:
            return Plan("blocked", line, ("the guide part of the bot is not running",))
        if not await cog.is_held(ctx.guild) and await cog.is_current(ctx.guild):
            return Plan("done", line)
        return Plan("todo", line, self.details)

    async def apply(self, ctx: Context) -> None:
        cog = _running(ctx)
        if cog is None:
            raise Blocked("the guide part of the bot is not running")
        await ctx.record(
            "Update the server guide",
            {"op": "restore_guide", "texts": await cog.posted_texts(ctx.guild)},
        )
        if not await cog.publish(ctx.guild, cog.render(ctx.guild)):
            raise Blocked("the server guide channel is unavailable")
        await cog.release(ctx.guild)


@undoes("restore_guide")
async def _undo_guide(ctx: Context, undo: dict[str, Any]) -> str | None:
    cog = _running(ctx)
    if cog is None:
        return "The server guide was left as it is, because that part of the bot is not running."
    await cog.publish(ctx.guild, list(undo["texts"]))
    await cog.hold(ctx.guild)
    return None


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(GuideCog(bot))
