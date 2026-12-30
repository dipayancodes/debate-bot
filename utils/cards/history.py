"""/history: a member's debates, newest first, on one line through time."""

from __future__ import annotations

from dataclasses import dataclass

from utils.cards.canvas import (
    BOLD, Canvas, DISPLAY, INK, IVORY, NAVY, QUIET, SLATE, STEEL, TEXT, VELLUM, WATERMARK, curve,
    shield_width,
)
from utils.cards.lettering import fit, readable
from utils.cards.wording import count, date

WIDTH = 1100
PER_PAGE = 5


@dataclass(frozen=True, slots=True)
class PastDebate:
    topic: str
    result: str          # "win", "loss" or "draw"
    side: str            # "for" or "against"
    opponents: list[str]
    started_at: float


def render_history_card(
    *,
    name: str,
    username: str = "",
    avatar: bytes | None,
    wins: int,
    losses: int,
    draws: int,
    debates: list[PastDebate],
    page: int = 0,
    pages: int = 1,
) -> bytes:
    step, first = 96, 246
    height = max(520, first + step * max(3, len(debates)) + 6)
    card = Canvas(WIDTH, height, IVORY)
    card.field([(0, 0), *curve(WIDTH, 158, 190), (WIDTH, 0)], NAVY)
    card.glow(200, 0, 460, STEEL, 0.8)
    card.emblem("book", 850, height - 170, 520, WATERMARK, 0.4)
    card.frame()

    shown = readable(name, username)
    card.round_avatar(106, 98, 42, avatar, shown)
    card.text(168, 96, shown, 48, INK, face=DISPLAY, max_width=560, smallest=32)
    card.text(170, 134, f"{count(wins)} won, {count(losses)} lost, {count(draws)} drawn", 28, QUIET)
    if pages > 1:
        card.text(WIDTH - 60, 96, f"page {page + 1} of {pages}", 26, QUIET, align="right")

    if not debates:
        card.text(WIDTH / 2, 330, "No finished debates yet.", 44, NAVY, face=DISPLAY, align="center")
        card.text(WIDTH / 2, 380, "Win, lose or draw, the first one starts this list.", 28, SLATE, align="center")
        return card.png()

    spine, tall = 106, 58
    if len(debates) > 1:
        card.rect(spine - 2, first + 4, 4, step * (len(debates) - 1), VELLUM)
    for index, debate in enumerate(debates):
        middle = first + 4 + index * step
        _outcome(card, spine, middle, tall, debate.result)
        written = date(debate.started_at)
        taken = card.text(WIDTH - 60, middle - 5, written, 26, SLATE, align="right")
        topic, size = fit(readable(debate.topic, debate.topic), BOLD, 31, WIDTH - 60 - taken - 24 - 168, smallest=27)
        card.text(168, middle - 4, topic, size, NAVY, face=BOLD)
        word = {"win": "Won", "loss": "Lost", "draw": "Drawn"}[debate.result]
        others = [readable(other, "someone") for other in debate.opponents]
        against = "" if not others else " against " + (
            others[0] if len(others) == 1 else f"{others[0]} and {others[1]}" if len(others) == 2
            else f"{others[0]} and {len(others) - 1} others"
        )
        card.text(168, middle + 31, f"{word}{against}, arguing {debate.side}", 26, SLATE, face=TEXT, max_width=WIDTH - 60 - 168)
    return card.png()


def _outcome(card: Canvas, cx: float, cy: float, height: float, result: str) -> None:
    """Won: a full shield. Lost: an empty one. Drawn: half and half, like the crest."""
    x, y = cx - shield_width(height) / 2, cy - height / 2
    card.polygon(card.outline(x - 4, y - 4.5, height + 9), IVORY)
    card.polygon(card.outline(x, y, height), NAVY if result == "win" else IVORY)
    if result == "draw":
        card.polygon([p for p in card.outline(x, y, height) if p[0] <= cx + 0.01], NAVY)
    if result != "win":
        card.shield_line(x, y, height, NAVY, 3)
