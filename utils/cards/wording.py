"""How numbers, times and places are written on the cards."""

from __future__ import annotations

from datetime import datetime, timezone


def count(number: int) -> str:
    """1,204 in full; past a million it is shortened so that it still fits."""
    if abs(number) >= 1_000_000:
        return f"{number / 1_000_000:.1f}".removesuffix(".0") + "M"
    return f"{number:,}"


def ordinal(number: int) -> str:
    """1st, 2nd, 3rd, 4th, 11th, 112th."""
    if 10 <= number % 100 <= 20:
        return f"{number:,}th"
    return f"{number:,}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(number % 10, 'th') }"


def hours(seconds: int) -> str:
    """Time in voice: minutes at first, then hours."""
    if seconds < 3600:
        return f"{seconds // 60} min"
    if seconds < 10 * 3600:
        return f"{seconds / 3600:.1f}".removesuffix(".0") + " h"
    return f"{seconds // 3600:,} h"


def date(moment: datetime | float) -> str:
    """7 Dec 2026, in UTC."""
    if not isinstance(moment, datetime):
        moment = datetime.fromtimestamp(moment, timezone.utc)
    return f"{moment.day} {moment:%b %Y}"


def ago(moment: datetime, now: datetime | None = None) -> str:
    """today, yesterday, 23 days ago, 5 months ago, 3 years ago."""
    days = ((now or datetime.now(timezone.utc)) - moment).days
    if days < 1:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 60:
        return f"{days} days ago"
    if days < 730:
        return f"{int(days / 30.44)} months ago"
    return f"{int(days / 365.25)} years ago"
