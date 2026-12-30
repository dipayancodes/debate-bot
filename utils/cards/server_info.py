"""/serverinfo: the server behind the crest."""

from __future__ import annotations

from datetime import datetime

from utils.cards.canvas import Canvas, DISPLAY, INK, NAVY, QUIET, SHADOW, STEEL, shield_width
from utils.cards.lettering import readable
from utils.cards.wording import count, date

WIDTH, HEIGHT = 1100, 600


def render_server_info_card(
    *,
    name: str,
    owner: str,
    created_at: datetime,
    members: int,
    text_channels: int,
    voice_channels: int,
    roles: int,
    boosts: int,
    boost_level: int,
) -> bytes:
    card = Canvas(WIDTH, HEIGHT, NAVY)
    card.glow(230, 280, 560, STEEL, 0.95)
    card.emblem("globe", 960, 330, 640, SHADOW, 0.3)
    card.frame()
    height = 420
    card.crest(66, 90, height)

    left, right = 66 + shield_width(height) + 66, WIDTH - 62
    card.text(left - 3, 182, readable(name, "Server"), 100, INK, face=DISPLAY, max_width=right - left, smallest=52)
    card.text(left, 228, f"Founded {date(created_at)} by {readable(owner, owner)}", 28, QUIET,
              max_width=right - left, smallest=22)

    figures = (
        (members, "members"), (text_channels, "text channels"), (voice_channels, "voice channels"),
        (roles, "roles"), (boosts, f"boost{'' if boosts == 1 else 's'}, level {boost_level}"),
    )
    step = (right - left) / 3
    for index, (figure, label) in enumerate(figures):
        row, column = divmod(index, 3)
        x, y = left + column * step, 338 + row * 128
        card.text(x, y, count(figure), 62, INK, face=DISPLAY, max_width=step - 16)
        card.text(x + 2, y + 36, label, 26, QUIET, max_width=step - 12, smallest=22)
    return card.png()
