"""Welcome notes, nickname cleanup, and moderation events from Discord."""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import discord
from discord.ext import commands

from utils.embeds import Colors, make_embed
from utils.mod_actions import get_user_lock, post_bot_log, resolve_log_channel
from utils.resolvers import resolve_channel, strip_channel_prefix

if TYPE_CHECKING:
    from bot import DebateBot

log = logging.getLogger("debate_bot.community")
_WELCOME_MESSAGES = (
    "Welcome {member} to Debate! We’re glad you’re here. Start with {rules}, complete {verification}, choose roles in {roles}, and introduce yourself in {introductions}. The full guide is in {guide}. Have a great time here! 👋",
    "A warm welcome to {member}! Please read {rules}, finish {verification}, and pick your interests in {roles}. We’d love to meet you in {introductions}; you can find your way around in {guide}.",
    "Welcome aboard, {member}! Begin with {rules} and {verification}, then choose roles in {roles} and say hello in {introductions}. The server guide is waiting in {guide}. We hope you enjoy being part of the community. ✨",
)
_BAD_NAME = "Change Your Name (Debate Mods)"
_SUSPICIOUS_NAME = re.compile(r"(?:discord\.gg|discord(?:app)?\.com/invite|https?://|@everyone|@here)", re.IGNORECASE)
_LOOKALIKE_MAP = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i",
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M",
    "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X",
    "α": "a", "β": "b", "ε": "e", "ι": "i", "κ": "k", "ο": "o", "ρ": "p", "τ": "t", "υ": "y", "χ": "x",
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O", "Р": "P", "С": "C",
    "Т": "T", "У": "Y", "Х": "X", "І": "I", "а": "a", "е": "e", "о": "o", "р": "p", "с": "c",
    "т": "t", "х": "x", "і": "i",
})


def _key(value: str) -> str:
    return "".join(char.casefold() for char in value if char.isalnum())


def readable_name(value: str) -> str:
    """Normalize stylized alphabets and excessive combining marks while retaining ordinary scripts."""
    value = value.strip()
    names = [unicodedata.name(char, "") for char in value]
    stylized = any(
        any(marker in name for marker in ("MATHEMATICAL", "FULLWIDTH", "ENCLOSED ALPHANUMERIC", "SQUARED LATIN"))
        for name in names
    )
    marks = sum(unicodedata.category(char).startswith("M") for char in value)
    if not stylized and marks <= max(2, len(value) // 5):
        latin_letters = sum("a" <= char.casefold() <= "z" for char in value)
        lookalikes = sum(char in "аеорсхуіΑΒΕΖΗΙΚΜΝΟΡΤΥΧαβεικορτυхАВЕКМНОРСТУХІ" for char in value)
        if latin_letters and lookalikes and lookalikes <= latin_letters:
            value = value.translate(_LOOKALIKE_MAP)
        else:
            return value
    normalized = unicodedata.normalize("NFKC", value)
    normalized = "".join(
        char for char in normalized
        if not unicodedata.category(char).startswith("M")
        and unicodedata.category(char) not in {"Cf", "Cc"}
    )
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized[:32] or value[:32]


def _is_moderator(member: discord.Member, bot: DebateBot) -> bool:
    if member.guild_permissions.administrator or member.guild_permissions.moderate_members:
        return True
    cfg = bot.config
    role_ids = {
        getattr(cfg, name, None)
        for name in ("moderator_role_id", "head_moderator_role_id", "administrator_role_id")
    }
    return any(role.id in role_ids for role in member.roles)


class NicknameAllowButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"nickname-allow:(?P<guild_id>\d+):(?P<user_id>\d+)",
):
    def __init__(self, guild_id: int, user_id: int, *, disabled: bool = False) -> None:
        super().__init__(discord.ui.Button(
            label="Allow", style=discord.ButtonStyle.success,
            custom_id=f"nickname-allow:{guild_id}:{user_id}", disabled=disabled,
        ))
        self.guild_id = guild_id
        self.user_id = user_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(int(match.group("guild_id")), int(match.group("user_id")), disabled=item.disabled)

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("This action is only available in the server.", ephemeral=True)
            return
        if interaction.guild.id != self.guild_id:
            await interaction.response.send_message("This action is not available in this server.", ephemeral=True)
            return
        bot: DebateBot = interaction.client  # type: ignore[assignment]
        if not _is_moderator(interaction.user, bot):
            await interaction.response.send_message("You need moderator permissions to allow this name.", ephemeral=True)
            return
        record = await bot.db.get_nickname_record(self.guild_id, self.user_id)
        if not record:
            await interaction.response.send_message("The saved name is no longer available.", ephemeral=True)
            return
        guild = interaction.guild
        member = guild.get_member(self.user_id)
        if member is None:
            try:
                member = await guild.fetch_member(self.user_id)
            except discord.HTTPException:
                await interaction.response.send_message("That member is no longer in the server.", ephemeral=True)
                return
        original = record.get("original_nickname")
        allowed_name = original if original is not None else member.name
        await bot.db.save_nickname_record(
            self.guild_id, self.user_id,
            original_nickname=original,
            allowed_name=allowed_name,
            last_changed_name=record.get("last_changed_name"),
        )
        try:
            await member.edit(nick=original, reason=f"Name allowed by {interaction.user}")
        except discord.HTTPException as exc:
            await bot.db.save_nickname_record(
                self.guild_id, self.user_id,
                original_nickname=original,
                allowed_name=None,
                last_changed_name=record.get("last_changed_name"),
            )
            await interaction.response.send_message(f"Could not restore that name: {exc}", ephemeral=True)
            return
        view = discord.ui.View.from_message(interaction.message) if interaction.message else discord.ui.View(timeout=None)
        for child in view.children:
            if getattr(child, "custom_id", None) == self.item.custom_id:
                child.disabled = True
        await interaction.response.edit_message(view=view)
        await interaction.followup.send("The member’s saved name has been allowed and restored.", ephemeral=True)


class CommunityCog(commands.Cog):
    def __init__(self, bot: DebateBot) -> None:
        self.bot = bot
        self._dynamic_registered = False

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # Dynamic buttons survive restarts without maintaining in-memory member state.
        if not self._dynamic_registered:
            self.bot.add_dynamic_items(NicknameAllowButton)
            self._dynamic_registered = True

    def _channel(self, guild: discord.Guild, name: str) -> discord.abc.GuildChannel | None:
        channel = resolve_channel(guild, name, self.bot.config)
        if channel:
            return channel
        target = _key(name)
        return next((ch for ch in guild.channels if _key(strip_channel_prefix(ch.name)) == target), None)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        await self._welcome(member)
        await self._review_nickname(member)

    async def _welcome(self, member: discord.Member) -> None:
        channel_id = self.bot.config.welcome_channel_id
        channel = member.guild.get_channel(channel_id) if channel_id else self._channel(member.guild, "welcome")
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            log.warning("Welcome channel unavailable in guild %s", member.guild.id)
            return
        names = {
            "rules": self._channel(member.guild, "rules"),
            "verification": self._channel(member.guild, "verification"),
            "roles": self._channel(member.guild, "roles"),
            "introductions": self._channel(member.guild, "introductions"),
            "guide": member.guild.get_channel(self.bot.config.server_guide_channel_id)
            if self.bot.config.server_guide_channel_id else self._channel(member.guild, "server-guide"),
        }
        if any(ch is None for ch in names.values()):
            log.warning("Welcome links could not all be resolved in guild %s", member.guild.id)
        links = {key: channel.mention if channel is not None else f"#{key}" for key, channel in names.items()}
        index = sum(ord(char) for char in str(member.id)) % len(_WELCOME_MESSAGES)
        content = _WELCOME_MESSAGES[index].format(member=member.mention, **links)
        try:
            await channel.send(
                content,
                allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
            )
        except discord.HTTPException:
            log.exception("Could not send welcome for member %s", member.id)

    async def _review_nickname(self, member: discord.Member) -> None:
        if member.bot:
            return
        record = await self.bot.db.get_nickname_record(member.guild.id, member.id)
        current = member.display_name
        if record and record.get("allowed_name") == current:
            return
        readable = readable_name(current)
        moderator = getattr(self.bot, "groq_moderator", None)
        offensive = bool(_SUSPICIOUS_NAME.search(current))
        reason = "Server advertising or an invite link in the name."
        if moderator is not None:
            try:
                approved, review_reason = await moderator.review_nickname(current)
                offensive = offensive or not approved
                if not approved:
                    reason = review_reason
            except Exception:
                log.exception("Could not review nickname for member %s", member.id)
                return
        if not offensive and readable == current:
            return
        guild = member.guild
        if guild.me is None or member.top_role >= guild.me.top_role or member.id == guild.owner_id:
            await post_bot_log(
                self.bot, guild, title="Nickname Could Not Be Updated",
                description=f"Could not review or clean {member.mention} (`{member.id}`) because of role hierarchy.",
            )
            return
        prior_nick = (
            record.get("original_nickname")
            if record and (record.get("last_changed_name") == current or record.get("last_changed_name") == _BAD_NAME)
            else member.nick
        )
        new_name = _BAD_NAME if offensive else readable[:32]
        await self.bot.db.save_nickname_record(
            guild.id, member.id,
            original_nickname=prior_nick,
            allowed_name=record.get("allowed_name") if record else None,
            last_changed_name=new_name,
        )
        try:
            await member.edit(nick=new_name, reason="Nickname must be readable and follow server rules")
        except discord.HTTPException as exc:
            await post_bot_log(
                self.bot, guild, title="Nickname Could Not Be Updated",
                description=f"Could not update {member.mention} (`{member.id}`): {exc}",
            )
            return
        if offensive:
            channel = await resolve_log_channel(self.bot, guild, "general")
            if channel:
                embed = make_embed(
                    title="Nickname Changed",
                    description=(
                        f"**Member:** {member.mention} (`{member.id}`)\n"
                        f"**Original name:** `{current[:200]}`\n"
                        f"**New nickname:** `{new_name}`\n**Reason:** {reason}"
                    ),
                    color=Colors.WARNING,
                )
                view = discord.ui.View(timeout=None)
                view.add_item(NicknameAllowButton(guild.id, member.id))
                try:
                    await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
                except discord.HTTPException:
                    log.exception("Could not post nickname moderation record for %s", member.id)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member) -> None:
        if before.display_name != after.display_name:
            await self._review_nickname(after)

    async def _audit_actor(
        self, guild: discord.Guild, target_id: int, action: discord.AuditLogAction
    ) -> tuple[discord.User | None, str]:
        try:
            async for entry in guild.audit_logs(limit=8, action=action):
                user = getattr(entry.target, "id", None)
                if user == target_id and (datetime.now(timezone.utc) - entry.created_at).total_seconds() < 45:
                    return entry.user, entry.reason or ""
        except discord.HTTPException:
            log.exception("Could not read audit log for %s", guild.id)
        return None, ""

    async def _recent_action_exists(self, guild_id: int, user_id: int, action: str) -> bool:
        for row in await self.bot.db.get_moderation_actions(guild_id, user_id, 5):
            if row["action"] == action and (datetime.now(timezone.utc).timestamp() - row["created_at"]) < 30:
                return True
        return False

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.User | discord.Object) -> None:
        user_id = user.id
        await asyncio.sleep(0.5)
        async with get_user_lock(guild.id, user_id):
            if await self._recent_action_exists(guild.id, user_id, "ban"):
                return
            actor, reason = await self._audit_actor(guild, user_id, discord.AuditLogAction.ban)
            try:
                subject = user if isinstance(user, discord.User) else await self.bot.fetch_user(user_id)
            except discord.HTTPException:
                log.exception("Could not fetch banned user %s for moderation history", user_id)
                subject = user
            await self.bot.db.record_ban(
                guild_id=guild.id, user_id=user_id, username=str(subject),
                moderator_id=actor.id if actor else (self.bot.user.id if self.bot.user else 0),
                reason=reason or "Ban issued through the Discord interface",
                source="discord_interface",
            )
        channel = await resolve_log_channel(self.bot, guild, "ban")
        if channel:
            embed = make_embed(
                title="Member Banned",
                description=f"**User:** {subject} (`{user_id}`)\n**Moderator:** {actor or 'Unknown'}\n**Reason:** {reason or 'No reason supplied'}",
                color=Colors.DANGER,
            )
            try:
                await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.exception("Could not post external ban log for user %s", user_id)

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User | discord.Object) -> None:
        user_id = user.id
        await asyncio.sleep(0.5)
        async with get_user_lock(guild.id, user_id):
            if await self._recent_action_exists(guild.id, user_id, "unban"):
                return
            actor, reason = await self._audit_actor(guild, user_id, discord.AuditLogAction.unban)
            await self.bot.db.record_unban(
                guild_id=guild.id, user_id=user_id, moderator_id=actor.id if actor else None,
                reason=reason or "Unbanned through the Discord interface", source="discord_interface",
            )
        channel = await resolve_log_channel(self.bot, guild, "ban")
        if channel:
            embed = make_embed(
                title="Member Unbanned",
                description=f"**User:** {user} (`{user_id}`)\n**Moderator:** {actor or 'Unknown'}\n**Reason:** {reason or 'No reason supplied'}",
                color=Colors.SUCCESS,
            )
            try:
                await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                log.exception("Could not post external unban log for user %s", user_id)


async def setup(bot: DebateBot) -> None:
    await bot.add_cog(CommunityCog(bot))
