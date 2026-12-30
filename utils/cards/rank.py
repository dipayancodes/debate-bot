"""/rank: how far a member has climbed, and what the next rank takes.

A shield fills up on the way to the next rank. Below it is the whole ladder.
"""

from __future__ import annotations

from utils.cards.canvas import (
    BOLD, Canvas, DISPLAY, INK, IVORY, NAVY, QUIET, SHADOW, SLATE, STEEL, TEXT, VELLUM, curve,
    shield_width,
)
from utils.cards.lettering import readable
from utils.cards.wording import count, ordinal

WIDTH, HEIGHT = 1100, 620


def render_rank_card(
    *,
    name: str,
    username: str = "",
    avatar: bytes | None,
    points: int,
    place: int | None,
    members: int,
    rank_index: int,
    ladder: list[tuple[str, int]],
) -> bytes:
    card = Canvas(WIDTH, HEIGHT, NAVY)
    line = curve(WIDTH, 404, 446)
    card.field([(0, HEIGHT), *line, (WIDTH, HEIGHT)], IVORY)
    card.glow(230, 150, 520, STEEL, 0.6)
    card.emblem("globe", 1010, 150, 520, SHADOW, 0.32)
    card.frame()

    rank_name, floor = ladder[rank_index]
    following = ladder[rank_index + 1] if rank_index + 1 < len(ladder) else None
    share = 1.0 if following is None else max(0.0, min(1.0, (points - floor) / max(1, following[1] - floor)))

    # The shield that fills up
    x, y, height = 62, 52, 340
    width = shield_width(height)
    if following is None:
        card.crest(x, y, height)
    else:
        card.shield(x, y, height, border=(IVORY, NAVY, IVORY), inside=NAVY)
        surface = card.shield_level(x, y, height, share)
        # Clear of the surface, so that the figure is never cut in half by it
        baseline = y + height * 0.56
        if surface - 14 < baseline < surface + 90:
            baseline = surface - 26 if share < 0.6 else surface + 96
        card.text(x + width / 2, baseline, f"{int(share * 100)}%", 88, INK, face=DISPLAY, align="center")

    # Who, and what they hold
    left = x + width + 54
    shown = readable(name, username)
    card.round_avatar(left + 33, 92, 33, avatar, shown)
    standing = f"{ordinal(place)} of {members:,}" if place else ""
    taken = card.text(WIDTH - 60, 104, standing, 32, INK, face=BOLD, align="right")
    card.text(left + 84, 106, shown, 42, INK, face=DISPLAY, max_width=WIDTH - 60 - taken - 30 - left - 84, smallest=28)
    card.text(left - 3, 230, rank_name, 112, INK, face=DISPLAY, max_width=WIDTH - 60 - left, smallest=70)
    wide = card.text(left, 300, count(points), 48, INK, face=DISPLAY)
    card.text(left + wide + 12, 300, "point" if points == 1 else "points", 30, QUIET)
    if following is None:
        card.text(left, 350, "The highest rank there is.", 30, QUIET)
    else:
        card.text(left, 350, f"{count(max(0, following[1] - points))} more for {following[0]}", 30, QUIET)

    # The ladder
    step = (WIDTH - 124) / len(ladder)
    base, small = 478, 50
    first, last = 62 + step / 2, WIDTH - 62 - step / 2
    card.rect(first, base + 21, last - first, 4, VELLUM)
    card.rect(first, base + 21, step * rank_index, 4, NAVY)
    for index, (title, _) in enumerate(ladder):
        middle = 62 + step * (index + 0.5)
        held = index <= rank_index
        tall = small + 20 if index == rank_index else small
        sx, sy = middle - shield_width(tall) / 2, base + 23 - tall / 2
        card.polygon(card.outline(sx, sy, tall), NAVY if held else IVORY)
        if index == rank_index:
            inner = tall * 0.7
            card.shield_line(middle - shield_width(inner) / 2, base + 23 - inner / 2 - 1, inner, IVORY, 3)
        elif not held:
            card.shield_line(sx, sy, tall, NAVY, 2.5, 0.55)
        card.text(middle, base + 86, title, 23, NAVY if held else SLATE, face=BOLD if held else TEXT, align="center",
                  max_width=step + 22, smallest=18)
    return card.png()
