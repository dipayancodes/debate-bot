"""/achievements: every badge there is, with the ones a member has earned filled in."""

from __future__ import annotations

from dataclasses import dataclass

from utils.cards.canvas import (
    BOLD, Canvas, DISPLAY, GOLD, INK, IVORY, MIST, NAVY, QUIET, SHADOW, STEEL, TEXT, shield_width,
)
from utils.cards.lettering import readable, wrap
from utils.cards.wording import date

WIDTH = 1100
PER_ROW = 5


@dataclass(frozen=True, slots=True)
class Badge:
    title: str
    how: str                       # what it takes, or took
    emblem: str = "scales"         # one of the four emblems, or "crest"
    earned_at: float | None = None


def render_achievements_card(*, name: str, username: str = "", avatar: bytes | None, badges: list[Badge]) -> bytes:
    rows = max(1, -(-len(badges) // PER_ROW))
    height = 190 + rows * 372
    card = Canvas(WIDTH, height, NAVY)
    card.glow(WIDTH / 2, 260, 640, STEEL, 0.75)
    card.emblem("scales", WIDTH / 2, height * 0.56, 900, SHADOW, 0.2)
    card.frame()

    shown = readable(name, username)
    card.round_avatar(106, 100, 42, avatar, shown)
    card.text(168, 98, shown, 48, INK, face=DISPLAY, max_width=820, smallest=32)
    earned = sum(badge.earned_at is not None for badge in badges)
    card.text(170, 136, f"{earned} of {len(badges)} achievements", 28, QUIET)

    slot = (WIDTH - 96) / PER_ROW
    for index, badge in enumerate(badges):
        row, column = divmod(index, PER_ROW)
        in_row = min(PER_ROW, len(badges) - row * PER_ROW)
        cx = WIDTH / 2 + (column - (in_row - 1) / 2) * slot
        _badge(card, badge, cx, 184 + row * 372, slot - 18)
    return card.png()


def _badge(card: Canvas, badge: Badge, cx: float, top: float, room: float) -> None:
    tall = 178
    wide = shield_width(tall)
    x = cx - wide / 2
    held = badge.earned_at is not None
    if badge.emblem == "crest" and held:
        card.polygon(card.outline(x - 5, top - 5.6, tall + 11), GOLD)
        card.crest(x, top, tall)
    elif held:
        card.shield(x, top, tall, border=(IVORY, NAVY, IVORY), inside=IVORY)
        card.emblem(badge.emblem, cx, top + tall * 0.45, wide * 0.6, NAVY)
    else:
        card.shield_line(x, top, tall, MIST, 2.5, 0.6)
        if badge.emblem == "crest":
            for (dx, dy), emblem in zip(((-1, -1), (1, -1), (-1, 1), (1, 1)), ("book", "scales", "globe", "gavels")):
                card.emblem(emblem, cx + dx * wide * 0.19, top + tall * (0.33 if dy < 0 else 0.6), wide * 0.26, MIST, 0.5)
        else:
            card.emblem(badge.emblem, cx, top + tall * 0.45, wide * 0.56, MIST, 0.5)
    card.text(cx, top + tall + 40, badge.title, 25, INK, face=BOLD, align="center", max_width=room, smallest=20,
              opacity=1.0 if held else 0.85)
    for index, line in enumerate(wrap(badge.how, TEXT, 23, room, 2)):
        card.text(cx, top + tall + 74 + index * 29, line, 23, QUIET, align="center")
    if held:
        card.text(cx, top + tall + 140, date(badge.earned_at), 23, INK, face=BOLD, align="center")
