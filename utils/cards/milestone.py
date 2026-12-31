"""What #member-milestones shows: a new rank, and a new achievement.

A new rank is a place further up a hill, with a shield for every rank on it and
the member standing on their own. An achievement is the badge itself, large,
the way it would be handed over.
"""

from __future__ import annotations

from utils.cards.canvas import (
    BOLD, Canvas, DISPLAY, GOLD, INK, IVORY, NAVY, QUIET, SHADOW, STEEL, TEXT, VELLUM, curve, shield_width,
)
from utils.cards.lettering import readable, wrap
from utils.cards.wording import count, date

WIDTH = 1100
RANK_HEIGHT = 580
BADGE_HEIGHT = 640


def _hill(x: float) -> float:
    """How high the hill is at this place: flat at first, steep at the end."""
    share = x / WIDTH
    return 522 - 60 * share - 190 * share ** 2.1


def render_rank_up_card(
    *,
    name: str,
    username: str = "",
    avatar: bytes | None,
    rank_name: str,
    rank_index: int,
    ranks: int,
    points: int,
    following: tuple[str, int] | None,
) -> bytes:
    """``following`` is the next rank and the points it takes, None at the top."""
    card = Canvas(WIDTH, RANK_HEIGHT, NAVY)
    ridge = [(WIDTH * step / 60, _hill(WIDTH * step / 60)) for step in range(61)]
    card.field([(0, RANK_HEIGHT), *ridge, (WIDTH, RANK_HEIGHT)], IVORY)
    card.glow(300, 120, 620, STEEL, 0.75)
    card.frame()

    # The member's own shield needs the room of several of the small ones
    tall, small = 236, 62
    wide = shield_width(tall) + 48
    step = (WIDTH - 104 - wide) / max(1, ranks - 1)
    for index in range(ranks):
        if index == rank_index:
            continue
        x = 52 + step * (index + 0.5) + (wide - step if index > rank_index else 0)
        left, top = x - shield_width(small) / 2, _hill(x) - small / 2
        if index < rank_index:
            card.polygon(card.outline(left, top, small), INK)
        else:
            card.shield_line(left, top, small, QUIET, 2.5, 0.8)

    # The member, on the shield that is now theirs
    x = 52 + step * rank_index + wide / 2
    top = min(_hill(x) - tall * 0.62, RANK_HEIGHT - 40 - tall)
    shown = readable(name, username)
    card.polygon(card.outline(x - shield_width(tall + 18) / 2, top - 9, tall + 18), NAVY)
    card.shield_avatar(x, top, tall, avatar, shown, border=(GOLD, NAVY, GOLD))

    room = max(520.0, x - shield_width(tall) / 2 - 90) if rank_index > 3 else WIDTH - 130
    card.text(62, 98, shown, 44, INK, face=DISPLAY, max_width=min(room, 700), smallest=28)
    card.text(59, 206, rank_name, 116, INK, face=DISPLAY, max_width=room, smallest=64)
    taken = card.text(62, 262, count(points), 34, INK, face=DISPLAY)
    rest = "points" if following is None else f"points. {following[0]} starts at {count(following[1])}."
    card.text(62 + taken + 10, 262, rest, 27, QUIET, max_width=room - taken - 10, smallest=20)
    return card.png()


def render_unlocked_card(
    *, name: str, username: str = "", avatar: bytes | None, title: str, how: str, emblem: str, earned_at: float,
) -> bytes:
    card = Canvas(WIDTH, BADGE_HEIGHT, NAVY)
    card.field([(0, BADGE_HEIGHT), *curve(WIDTH, 262, 330), (WIDTH, BADGE_HEIGHT)], IVORY)
    middle = WIDTH / 2
    card.glow(middle, 170, 560, STEEL, 1.0)
    card.emblem(emblem if emblem != "crest" else "globe", middle, 180, 760, SHADOW, 0.22)
    card.frame()

    tall = 316
    x, top = middle - shield_width(tall) / 2, 56
    card.polygon(card.outline(middle - shield_width(tall + 34) / 2, top - 17, tall + 34), NAVY)
    card.polygon(card.outline(middle - shield_width(tall + 20) / 2, top - 10, tall + 20), GOLD)
    if emblem == "crest":
        card.crest(x, top, tall)
    else:
        card.shield(x, top, tall, border=(NAVY, IVORY, NAVY), inside=IVORY)
        card.emblem(emblem, middle, top + tall * 0.44, shield_width(tall) * 0.62, NAVY)

    card.text(middle, 462, title, 74, INK, face=DISPLAY, align="center", max_width=WIDTH - 140, smallest=44)
    for index, line in enumerate(wrap(how, TEXT, 29, WIDTH - 260, 1)):
        card.text(middle, 508 + index * 34, line, 29, QUIET, align="center")

    # Whose it is, and since when
    shown = readable(name, username)
    card.round_avatar(98, 574, 26, avatar, shown)
    card.text(140, 584, shown, 30, INK, face=BOLD, max_width=560, smallest=22)
    card.text(WIDTH - 66, 584, date(earned_at), 27, QUIET, align="right")
    card.rect(62, 536, WIDTH - 124, 2, VELLUM)
    return card.png()
