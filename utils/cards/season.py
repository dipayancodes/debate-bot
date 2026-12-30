"""/season info: how much of the season is left, and who is ahead in it."""

from __future__ import annotations

import math
from datetime import datetime, timezone

from utils.cards.canvas import (
    BOLD, BRONZE, Canvas, DISPLAY, GOLD, INK, IVORY, NAVY, QUIET, SILVER, STEEL, VELLUM, WATERMARK,
)
from utils.cards.leaderboard import Entry
from utils.cards.lettering import readable
from utils.cards.wording import date

WIDTH, HEIGHT = 1100, 660
COLUMN = 452


def render_season_card(
    *, name: str, started_at: float, ends_at: float, leaders: list[Entry], now: float | None = None
) -> bytes:
    card = Canvas(WIDTH, HEIGHT, IVORY)
    card.field([(0, 0), (COLUMN, 0), (COLUMN, HEIGHT), (0, HEIGHT)], NAVY)
    card.glow(COLUMN / 2, 330, 420, STEEL, 0.85)
    card.emblem("scales", 800, 400, 520, WATERMARK, 0.4)
    card.frame()

    now = datetime.now(timezone.utc).timestamp() if now is None else now
    length = max(1, round((ends_at - started_at) / 86400))
    left = max(0, math.ceil((ends_at - now) / 86400))
    passed = min(length, max(0, length - left))

    # One mark for every day, like the rim of the globe on the crest
    cx, cy, outer = COLUMN / 2 + 6, 358, 172
    for day in range(length):
        angle = 2 * math.pi * day / length - math.pi / 2
        done = day < passed
        inner = outer - (30 if done else 20)
        near, far = ((cx + r * math.cos(angle), cy + r * math.sin(angle)) for r in (inner, outer))
        card.line([near, far], IVORY if done else STEEL, 4.5)
    card.text(cx, 112, name, 60, INK, face=DISPLAY, align="center", max_width=COLUMN - 90, smallest=36)
    card.text(cx, cy + 22, str(left), 108, INK, face=DISPLAY, align="center")
    card.text(cx, cy + 64, "day left" if left == 1 else "days left", 29, QUIET, align="center")
    card.text(cx, 596, f"{date(started_at)} to {date(ends_at)}", 27, QUIET, align="center")

    x, right = COLUMN + 58, WIDTH - 60
    card.text(x, 112, "Leading this season", 46, INK, face=DISPLAY, max_width=right - x)
    card.text(x + 2, 150, "Points earned since it began", 27, QUIET)
    if not leaders:
        card.text(x, 330, "Nobody has a point yet.", 38, INK, face=DISPLAY)
        card.text(x + 1, 374, "The first message takes the lead.", 27, QUIET, max_width=right - x)
        return card.png()
    top, step = 182, 90
    for index, entry in enumerate(leaders[:5]):
        middle = top + step * index + step / 2
        if index:
            card.rect(x, middle - step / 2, right - x, 2, VELLUM)
        medal = {1: GOLD, 2: SILVER, 3: BRONZE}.get(entry.place)
        if medal:
            card.polygon(card.outline(x, middle - 27, 54), medal)
            card.shield_line(x, middle - 27, 54, NAVY, 3)
        card.text(x + 24, middle + 10, str(entry.place), 29, INK, face=DISPLAY, align="center")
        shown = readable(entry.name, entry.username)
        card.round_avatar(x + 92, middle, 30, entry.avatar, shown, line=2.5)
        taken = card.text(right, middle + 12, entry.value, 36, INK, face=DISPLAY, align="right")
        card.text(x + 140, middle + 11, shown, 31, INK, face=BOLD,
                  max_width=right - taken - 20 - x - 140, smallest=24)
    return card.png()
