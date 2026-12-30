"""/stats head-to-head: two members across the line that divides the crest."""

from __future__ import annotations

from dataclasses import dataclass

from utils.cards.canvas import BOLD, Canvas, DISPLAY, INK, IVORY, NAVY, QUIET, SHADOW, STEEL, WATERMARK
from utils.cards.lettering import readable
from utils.cards.wording import count, hours

WIDTH, HEIGHT = 1100, 700
MIDDLE = WIDTH / 2


@dataclass(frozen=True, slots=True)
class Side:
    name: str
    username: str
    avatar: bytes | None
    rank_name: str
    points: int
    messages: int
    voice_seconds: int
    wins: int
    losses: int
    draws: int

    @property
    def win_rate(self) -> int:
        finished = self.wins + self.losses + self.draws
        return round(100 * self.wins / finished) if finished else 0


def render_head_to_head_card(*, left: Side, right: Side, left_wins: int, right_wins: int, drawn: int) -> bytes:
    card = Canvas(WIDTH, HEIGHT, NAVY)
    card.field([(MIDDLE, 0), (WIDTH, 0), (WIDTH, HEIGHT), (MIDDLE, HEIGHT)], IVORY)
    card.glow(200, 120, 480, STEEL, 0.75)
    card.emblem("gavels", 215, 560, 420, SHADOW, 0.3)
    card.emblem("gavels", WIDTH - 215, 560, 420, WATERMARK, 0.42)
    card.frame()

    for side, cx in ((left, 214), (right, WIDTH - 214)):
        shown = readable(side.name, side.username)
        card.shield_avatar(cx, 50, 236, side.avatar, shown)
        card.text(cx, 336, shown, 40, INK, face=DISPLAY, align="center", max_width=320, smallest=26)
        card.text(cx, 372, side.rank_name, 27, QUIET, align="center")

    # What happened when they met
    met = left_wins + right_wins + drawn
    card.text(MIDDLE - 34, 224, str(left_wins), 168, INK, face=DISPLAY, align="right", max_width=170)
    card.text(MIDDLE + 34, 224, str(right_wins), 168, INK, face=DISPLAY, max_width=170)
    if met:
        summary = f"{met} debate{'' if met == 1 else 's'}" + (f", {drawn} drawn" if drawn else "")
    else:
        summary = "Never debated yet"
    card.text(MIDDLE, 282, summary, 28, INK, face=BOLD, align="center")

    rows = [
        ("Points", left.points, right.points, count),
        ("Messages", left.messages, right.messages, count),
        ("Voice time", left.voice_seconds, right.voice_seconds, hours),
        ("Debates won", left.wins, right.wins, count),
        ("Win rate", left.win_rate, right.win_rate, lambda value: f"{value}%"),
    ]
    top, step, gap, longest = 442, 51, 92, 258
    for index, (label, a, b, written) in enumerate(rows):
        y = top + index * step
        card.text(MIDDLE, y + 9, label, 26, INK, align="center")
        most = max(a, b)
        for value, other, direction in ((a, b, -1), (b, a, 1)):
            length = longest * value / most if most else 0.0
            start = MIDDLE + direction * gap
            card.rect(min(start, start + direction * longest), y - 7, longest, 14, QUIET, radius=0, opacity=0.18)
            card.rect(min(start, start + direction * length), y - 7, length, 14, INK, opacity=1.0 if value >= other else 0.55)
            card.text(start + direction * (longest + 16), y + 11, written(value), 31, INK, face=DISPLAY,
                      align="right" if direction < 0 else "left", max_width=122, smallest=22)
    return card.png()
