"""/profile: who a member is as a debater.

The card is the crest itself. Its four quarters hold the member's four
figures, each under the emblem that stands for it, and the member's picture
takes the place in the middle.
"""

from __future__ import annotations

from utils.cards.canvas import BOLD, Canvas, DISPLAY, INK, IVORY, NAVY, QUIET, SHADOW, STEEL, WATERMARK, curve
from utils.cards.lettering import readable
from utils.cards.wording import count, hours, ordinal

WIDTH, HEIGHT = 1100, 700
MIDDLE = WIDTH / 2


def render_profile_card(
    *,
    name: str,
    username: str = "",
    avatar: bytes | None,
    rank_name: str,
    place: int | None,
    members: int,
    messages: int,
    voice_seconds: int,
    wins: int,
    losses: int,
    draws: int,
    debates: int,
) -> bytes:
    card = Canvas(WIDTH, HEIGHT, NAVY)
    top, dip = 300.0, 372.0
    line = curve(WIDTH, top, dip)
    right_half = [p for p in line if p[0] >= MIDDLE]
    left_half = [p for p in line if p[0] <= MIDDLE]
    card.field([(MIDDLE, 0), (WIDTH, 0), *reversed(right_half)], IVORY)
    card.field([(0, HEIGHT), *left_half, (MIDDLE, HEIGHT)], IVORY)
    card.glow(170, 40, 460, STEEL, 0.55)
    card.glow(930, 560, 460, STEEL, 0.55)
    # The lower emblems once more, large and faint, to fill their quarters
    card.emblem("globe", 150, 640, 400, WATERMARK, 0.4)
    card.emblem("gavels", 985, 640, 430, SHADOW, 0.3)
    card.frame()

    edge = 62
    # Upper quarters
    card.emblem("book", edge + 74, 98, 148)
    card.text(edge, 218, count(messages), 78, face=DISPLAY, max_width=300, smallest=40)
    card.text(edge + 2, 258, "counted message" if messages == 1 else "counted messages", 27, QUIET)
    card.emblem("scales", WIDTH - edge - 62, 98, 124)
    card.text(WIDTH - edge, 218, f"{wins}–{losses}–{draws}", 78, face=DISPLAY, align="right", max_width=282, smallest=40)
    card.text(WIDTH - edge - 2, 258, "won, lost, drawn", 27, QUIET, align="right")
    # Lower quarters
    card.emblem("globe", edge + 44, 408, 88)
    card.text(edge + 108, 412, hours(voice_seconds), 56, face=DISPLAY, max_width=190, smallest=36)
    card.text(edge + 109, 446, "counted in voice", 27, QUIET)
    card.emblem("gavels", WIDTH - edge - 50, 408, 100)
    card.text(WIDTH - edge - 122, 412, count(debates), 56, face=DISPLAY, align="right", max_width=190, smallest=36)
    card.text(WIDTH - edge - 123, 446, "debate" if debates == 1 else "debates", 27, QUIET, align="right")

    shown = readable(name, username)
    card.shield_avatar(MIDDLE, 52, 398, avatar, shown)

    card.text(MIDDLE, 558, shown, 96, INK, face=DISPLAY, align="center", max_width=WIDTH - 130, smallest=52)
    standing = f"{rank_name}, {ordinal(place)} of {members:,}" if place else rank_name
    card.text(MIDDLE, 622, standing, 38, INK, face=BOLD, align="center", max_width=WIDTH - 160)
    return card.png()
