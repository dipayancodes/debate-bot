"""Shared Discord role and channel resolution helpers with emoji-prefix stripping."""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import TYPE_CHECKING

import discord

if TYPE_CHECKING:
    from config import Config

log = logging.getLogger("debate_bot.resolvers")

def strip_channel_prefix(name: str) -> str:
    """Strip leading emojis and separator glyphs like '💬┊' from a channel name."""
    cleaned = name or ""
    while cleaned and cleaned[0] != "#":
        char = cleaned[0]
        category = unicodedata.category(char)
        if char.isalnum() and not category.startswith(("P", "S", "M")) and char != "ℹ":
            break
        cleaned = cleaned[1:]
    cleaned = cleaned.strip()
    return cleaned.casefold()


def slugify_ticket_username(username: str, suffix: str) -> str:
    """Build a valid Discord ticket channel name like '<username>-report'."""
    base = re.sub(r"[^a-z0-9]+", "-", (username or "user").lower()).strip("-") or "user"
    max_base = max(1, 100 - len(suffix) - 1)
    return f"{base[:max_base]}-{suffix}"


def resolve_role(
    guild: discord.Guild,
    configured_id: int | None,
    fallback_name: str,
) -> discord.Role | None:
    """Resolve a role by configured ID first, then by exact case-insensitive name."""
    if configured_id:
        role = guild.get_role(configured_id)
        if role is not None:
            return role
    target = fallback_name.strip().casefold()
    for role in guild.roles:
        if not role.is_default() and role.name.casefold() == target:
            return role
    target = strip_channel_prefix(fallback_name)
    for role in guild.roles:
        if not role.is_default() and strip_channel_prefix(role.name) == target:
            return role
    log.warning("Could not resolve role '%s' (ID=%s) in guild %s", fallback_name, configured_id, guild.id)
    return None


def resolve_channel(
    guild: discord.Guild,
    canonical_name: str,
    config: Config,
) -> discord.abc.GuildChannel | None:
    """Resolve a guild channel by configured ID, CHANNEL_OVERRIDES, or stripped name."""
    key = canonical_name.strip().casefold()

    cid = config.channel_ids.get(key) or config.forum_ids.get(key)
    if cid:
        ch = guild.get_channel(cid)
        if ch is not None:
            return ch

    override_raw = config.channel_overrides.get(key)
    if override_raw and override_raw.isdigit():
        ch = guild.get_channel(int(override_raw))
        if ch is not None:
            return ch

    for ch in guild.channels:
        if ch.name.casefold() == key:
            return ch
        if config.channel_name_prefix_strip and strip_channel_prefix(ch.name) == key:
            return ch

    return None
