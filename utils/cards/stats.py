"""/stats overview: a member's record in debates, and how active each day was."""

from __future__ import annotations

from datetime import date as Day

from utils.cards.canvas import BOLD, Canvas, DISPLAY, INK, IVORY, NAVY, QUIET, STEEL, WATERMARK, curve
from utils.cards.lettering import readable, width_of
from utils.cards.wording import count

WIDTH, HEIGHT = 1100, 700


def render_stats_card(
    *,
    name: str,
    username: str = "",
    avatar: bytes | None,
    wins: int,
    losses: int,
    draws: int,
    streak: int,
    best_streak: int,
    argued_for: int,
    argued_against: int,
    days: list[tuple[Day, int]],
) -> bytes:
    """``days`` holds the points of each day, oldest first and with no day left out."""
    card = Canvas(WIDTH, HEIGHT, IVORY)
    card.field([(0, HEIGHT), *curve(WIDTH, 366, 398), (WIDTH, HEIGHT)], NAVY)
    card.glow(WIDTH / 2, HEIGHT, 620, STEEL, 0.6)
    card.emblem("scales", 930, 120, 400, WATERMARK, 0.42)
    card.frame()

    shown = readable(name, username)
    card.round_avatar(102, 104, 44, avatar, shown)
    card.text(166, 102, shown, 52, INK, face=DISPLAY, max_width=860, smallest=34)
    finished = wins + losses + draws
    card.text(168, 140, f"{count(finished)} finished debate{'' if finished == 1 else 's'}", 28, QUIET)

    if finished:
        _figures(card, wins, losses, draws, streak, best_streak, argued_for, argued_against)
    else:
        card.text(62, 248, "Nothing to compare yet.", 44, INK, face=DISPLAY)
        card.text(64, 296, "The first finished debate fills this in.", 28, QUIET)

    _activity(card, days)
    return card.png()


def _figures(card: Canvas, wins: int, losses: int, draws: int, streak: int, best_streak: int,
             argued_for: int, argued_against: int) -> None:
    """Three figures, each above a bar that shows what it is made of."""
    rate = round(100 * wins / (wins + losses + draws))
    written = [text for amount, text in ((wins, f"{wins} won"), (draws, f"{draws} drawn"), (losses, f"{losses} lost")) if amount]
    blocks = (
        (62, f"{rate}%", "won", [wins, draws, losses], ", ".join(written)),
        (420, str(streak), "win in a row" if streak == 1 else "wins in a row", [streak, max(0, best_streak - streak)], f"best {best_streak}"),
        (778, str(argued_for), "argued for", [argued_for, argued_against], f"{argued_against} argued against"),
    )
    for x, figure, label, parts, note in blocks:
        taken = card.text(x, 246, figure, 76, INK, face=DISPLAY)
        card.text(x + taken + 12, 246, label, 28, INK, face=BOLD, max_width=292 - taken)
        _split_bar(card, x + 2, 268, 262, parts)
        card.text(x + 2, 318, note, 26, QUIET, max_width=300)


def _split_bar(card: Canvas, x: float, y: float, width: float, parts: list[int]) -> None:
    """One bar divided in proportion: solid, half strength, faint."""
    total = sum(parts)
    if not total:
        card.rect(x, y, width, 14, QUIET, opacity=0.2)
        return
    strengths = (1.0, 0.5, 0.24) if len(parts) == 3 else (1.0, 0.24)
    shown = [(amount, strength) for amount, strength in zip(parts, strengths) if amount]
    room = width - 4 * (len(shown) - 1)
    for amount, strength in shown:
        length = max(4.0, room * amount / total)
        card.rect(x, y, length, 14, INK, opacity=strength)
        x += length + 4


def _activity(card: Canvas, days: list[tuple[Day, int]]) -> None:
    left, right, base, tallest = 62, WIDTH - 62, 634, 116
    total, most = sum(points for _, points in days), max((points for _, points in days), default=0)
    card.text(left, 448, f"{count(total)} point{'' if total == 1 else 's'}", 40, INK, face=DISPLAY)
    taken = width_of(f"{count(total)} point{'' if total == 1 else 's'}", DISPLAY, 40)
    card.text(left + taken + 14, 448, f"in the last {len(days)} days", 28, QUIET)
    card.rect(left, base, right - left, 2, STEEL)
    if not days:
        return
    slot = (right - left) / len(days)
    wide = min(24.0, slot - 6)
    peak = next((i for i, (_, points) in enumerate(days) if points == most and most), None)
    for index, (_, points) in enumerate(days):
        height = tallest * points / most if most else 0
        if points:
            x, height = left + slot * index + (slot - wide) / 2, max(5.0, height)
            card.rect(x, base - height, wide, height, INK, radius=4)
            card.rect(x, base - min(6, height), wide, min(6, height), INK)
    if peak is not None:
        middle = left + slot * (peak + 0.5)
        label = f"{count(most)} on {days[peak][0].day} {days[peak][0]:%b}"
        half = width_of(label, BOLD, 24) / 2
        card.text(min(max(middle, left + half), right - half), base - tallest - 14, label, 24, INK, face=BOLD, align="center")
    first, last = days[0][0], days[-1][0]
    card.text(left, base + 32, f"{first.day} {first:%b}", 24, QUIET)
    card.text(right, base + 32, f"{last.day} {last:%b}", 24, QUIET, align="right")
