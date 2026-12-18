"""Shared Discord embed builders and formatting helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable

import discord


class Colors:
    """Consistent modern color palette for embeds."""

    PRIMARY = discord.Color.from_rgb(88, 101, 242)   # Blurple
    SUCCESS = discord.Color.from_rgb(46, 204, 113)   # Emerald
    DANGER = discord.Color.from_rgb(231, 76, 60)     # Crimson
    WARNING = discord.Color.from_rgb(241, 196, 15)   # Gold
    INFO = discord.Color.from_rgb(52, 152, 219)      # Sky
    NEUTRAL = discord.Color.from_rgb(149, 165, 166)  # Slate

    # Alias kept so `Colors.ERROR` resolves; several call sites use this name.
    ERROR = DANGER


def progress_bar(count: int, total: int, width: int = 12) -> str:
    """Render a compact Unicode progress bar for polls and vote tallies."""
    if total <= 0:
        return "░" * width
    filled = round((count / total) * width)
    filled = max(0, min(width, filled))
    return ("█" * filled) + ("░" * (width - filled))


def pct(count: int, total: int) -> int:
    """Return integer percentage rounded cleanly."""
    if total <= 0:
        return 0
    return round((count / total) * 100)


def discord_ts(epoch_seconds: float | None, style: str = "R") -> str:
    """Format a Unix timestamp as a native Discord timestamp tag."""
    if not epoch_seconds:
        return "—"
    return f"<t:{int(epoch_seconds)}:{style}>"


def make_embed(
    title: str,
    description: str | None = None,
    color: discord.Color | None = None,
    footer: str | None = None,
) -> discord.Embed:
    """Create a styled embed with a UTC timestamp."""
    embed = discord.Embed(
        title=title,
        description=description or "",
        color=color or Colors.PRIMARY,
        timestamp=datetime.now(timezone.utc),
    )
    if footer:
        embed.set_footer(text=footer)
    return embed


def format_mentions(user_ids: Iterable[int], empty_text: str = "*Open slot*") -> str:
    """Format user IDs as newline-separated mentions."""
    mentions = [f"<@{uid}>" for uid in user_ids]
    return "\n".join(mentions) if mentions else empty_text
