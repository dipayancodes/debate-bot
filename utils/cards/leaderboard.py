"""/leaderboard: the first three on their shields, everyone else in line behind them."""

from __future__ import annotations

from dataclasses import dataclass

from utils.cards.canvas import (
    BOLD, BRONZE, Canvas, Color, DISPLAY, GOLD, INK, IVORY, NAVY, QUIET, SHADOW, SILVER, STEEL, VELLUM,
    WATERMARK, curve, shield_width,
)
from utils.cards.lettering import readable
from utils.cards.wording import ordinal

WIDTH, HEIGHT = 1100, 700
FIRST_PAGE = 10        # three shields and seven lines
HEADING = "Leaderboard"
MEDALS: dict[int, Color] = {1: GOLD, 2: SILVER, 3: BRONZE}


@dataclass(frozen=True, slots=True)
class Entry:
    """One member on a leaderboard. ``value`` is what the board is sorted by, ready to print."""

    place: int
    name: str
    username: str
    avatar: bytes | None
    value: str
    unit: str = ""
    you: bool = False


def render_leaderboard_card(
    *,
    title: str,
    entries: list[Entry],
    you: Entry | None,
    page: int,
    pages: int,
    total: int,
    empty: str,
    heading: str = HEADING,
) -> bytes:
    """``you`` is the member who asked, when they are not among the entries of this page."""
    if not entries:
        return _empty(title, empty)
    if page == 0:
        return _first_page(title, entries, you, pages, total, heading)
    return _later_page(title, entries, you, page, pages, total)


def _heading(
    card: Canvas, title: str, page: int, pages: int, total: int, heading: str = HEADING
) -> None:
    # As wide as the shield in the middle leaves room for
    card.text(58, 98, heading, 46, INK, face=DISPLAY, max_width=364, smallest=34)
    card.text(60, 134, title, 27, QUIET, max_width=364, smallest=20)
    if total:
        card.text(WIDTH - 60, 92, f"{total:,} member" + ("" if total == 1 else "s"), 27, INK, face=BOLD, align="right")
    if pages > 1:
        card.text(WIDTH - 60, 128, f"page {page + 1} of {pages}", 25, QUIET, align="right")


def _medal(card: Canvas, cx: float, cy: float, height: float, place: int) -> None:
    """A small shield with the place on it, in gold, silver or bronze."""
    color = MEDALS.get(place, IVORY)
    x, y = cx - shield_width(height) / 2, cy - height / 2
    card.polygon(card.outline(x - 5, y - 5.6, height + 11), NAVY)
    card.polygon(card.outline(x, y, height), color)
    card.text(cx, cy + height * 0.18, str(place), height * 0.6, NAVY, face=DISPLAY, align="center")


def _on_shield(card: Canvas, entry: Entry, cx: float, top: float, height: float, size: float, room: float) -> None:
    color = MEDALS.get(entry.place, IVORY)
    shown = readable(entry.name, entry.username)
    card.shield_avatar(cx, top, height, entry.avatar, shown, border=(color, NAVY, color))
    _medal(card, cx, top + height - 6, 62 if entry.place == 1 else 54, entry.place)
    base = top + height + (68 if entry.place == 1 else 62)
    card.text(cx, base, shown, size, INK, face=DISPLAY, align="center", max_width=room, smallest=24)
    card.text(cx, base + 35, f"{entry.value} {entry.unit}".strip(), 27, QUIET, face=BOLD, align="center", max_width=room)


def _line(card: Canvas, entry: Entry, x: float, y: float, width: float, height: float, *, rule: bool) -> None:
    if entry.you:
        card.field([(x - 14, y + 3), (x + width + 14, y + 3), (x + width + 14, y + height - 3), (x - 14, y + height - 3)], NAVY)
    elif rule:
        card.rect(x, y + height - 1, width, 2, VELLUM)
    middle = y + height / 2
    radius = min(24, height * 0.36)
    place = f"{entry.place:,}"
    card.text(x + 56, middle + 12, place, 34 if len(place) < 4 else 25, INK, face=DISPLAY, align="right")
    shown = readable(entry.name, entry.username)
    card.round_avatar(x + 92, middle, radius, entry.avatar, shown, ring=INK, line=2)
    value = card.text(x + width, middle + 11, entry.value, 31, INK, face=DISPLAY, align="right")
    left = x + 92 + radius + 16
    card.text(left, middle + 10, shown, 28, INK, face=BOLD,
              max_width=x + width - value - 18 - left, smallest=22)


def _first_page(
    title: str, entries: list[Entry], you: Entry | None, pages: int, total: int, heading: str
) -> bytes:
    card = Canvas(WIDTH, HEIGHT, NAVY)
    card.field([(0, HEIGHT), *curve(WIDTH, 414, 448), (WIDTH, HEIGHT)], IVORY)
    card.glow(WIDTH / 2, 120, 520, STEEL, 0.85)
    card.emblem("globe", WIDTH / 2, 170, 620, SHADOW, 0.28)
    card.frame()
    _heading(card, title, 0, pages, total, heading)

    podium = entries[:3]
    seats = [(WIDTH / 2, 44, 250, 42, 340), (252, 164, 150, 32, 290), (WIDTH - 252, 164, 150, 32, 290)]
    for entry, (cx, top, height, size, room) in zip(podium, seats):
        _on_shield(card, entry, cx, top, height, size, room)

    lines = [*entries[3:]]
    if you is not None:
        lines.append(you)
    if not lines:
        rest = "The next places are still free." if heading == HEADING else "Nobody else earned a point."
        card.text(WIDTH / 2, 552, rest, 32, QUIET, align="center")
        return card.png()
    top, height, column = 454, 54, 462
    for index, entry in enumerate(lines[:8]):
        side, row = divmod(index, 4)
        _line(card, entry, 62 + side * (column + 52), top + row * height, column, height, rule=row < 3)
    return card.png()


def _later_page(title: str, entries: list[Entry], you: Entry | None, page: int, pages: int, total: int) -> bytes:
    card = Canvas(WIDTH, HEIGHT, IVORY)
    line = curve(WIDTH, 156, 188)
    card.field([(0, 0), *line, (WIDTH, 0)], NAVY)
    card.glow(WIDTH / 2, 0, 420, STEEL, 0.8)
    card.emblem("scales", WIDTH / 2, 470, 560, WATERMARK, 0.4)
    card.frame()
    _heading(card, title, page, pages, total)
    if you is not None:
        who = f"{readable(you.name, you.username)} is {ordinal(you.place)}"
        card.text(WIDTH / 2, 112, who, 34, INK, face=DISPLAY, align="center", max_width=420, smallest=24)
        card.text(WIDTH / 2, 148, f"{you.value} {you.unit}".strip(), 26, QUIET, align="center")
    top, height, column = 222, 84, 462
    for index, entry in enumerate(entries[:10]):
        side, row = divmod(index, 5)
        _line(card, entry, 62 + side * (column + 52), top + row * height, column, height, rule=row < 4)
    return card.png()


def _empty(title: str, message: str) -> bytes:
    card = Canvas(WIDTH, 520, NAVY)
    card.glow(WIDTH / 2, 160, 480, STEEL, 0.85)
    card.emblem("globe", WIDTH / 2, 240, 640, SHADOW, 0.25)
    card.frame()
    _heading(card, title, 0, 1, 0)
    height = 220
    card.crest(WIDTH / 2 - shield_width(height) / 2, 120, height)
    card.text(WIDTH / 2, 420, message, 32, INK, align="center", max_width=WIDTH - 140)
    return card.png()
