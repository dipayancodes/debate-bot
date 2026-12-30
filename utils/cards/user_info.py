"""/userinfo: the facts about an account, laid out like a membership card."""

from __future__ import annotations

from datetime import datetime

from utils.cards import lettering
from utils.cards.canvas import (
    BOLD, Canvas, Color, DISPLAY, INK, IVORY, NAVY, QUIET, SHADOW, SLATE, STEEL, TEXT, VELLUM,
    WATERMARK,
)
from utils.cards.lettering import readable
from utils.cards.wording import ago, date, ordinal

WIDTH, HEIGHT = 1100, 660
COLUMN = 356


def render_user_info_card(
    *,
    name: str,
    username: str,
    user_id: int,
    avatar: bytes | None,
    joined_at: datetime | None,
    created_at: datetime,
    join_place: int | None,
    members: int,
    boosting_since: datetime | None = None,
    notes: list[str] | None = None,
    roles: list[tuple[str, Color | None]] = (),
    now: datetime | None = None,
) -> bytes:
    card = Canvas(WIDTH, HEIGHT, IVORY)
    card.field([(0, 0), (COLUMN, 0), (COLUMN, HEIGHT), (0, HEIGHT)], NAVY)
    card.glow(120, 80, 420, STEEL, 0.7)
    card.emblem("gavels", 178, 560, 300, SHADOW, 0.38)
    card.emblem("scales", 930, 505, 420, WATERMARK, 0.42)
    card.frame()

    shown = readable(name, username)
    # The photo, with the crest stamped over its corner
    side = 240
    x, y = 58, 62
    card.rect(x - 7, y - 7, side + 14, side + 14, IVORY)
    card.square_avatar(x, y, side, avatar, shown)
    card.crest(COLUMN - 74, y + side - 84, 148)
    if join_place:
        card.text(x - 6, 452, ordinal(join_place), 76, INK, face=DISPLAY, max_width=COLUMN - 80)
        card.text(x - 4, 490, f"of {members:,} to join", 28, QUIET)
    for index, note in enumerate((notes or [])[:2]):
        card.text(x - 4, 556 + index * 38, note, 27, INK, face=BOLD, max_width=COLUMN - 90)

    # The entries
    left, right = COLUMN + 104, WIDTH - 60
    card.text(left - 3, 122, shown, 72, INK, face=DISPLAY, max_width=right - left, smallest=42)
    card.text(left, 166, f"@{username}", 31, QUIET, max_width=right - left)
    entries: list[tuple[str, str, str]] = []
    if joined_at is not None:
        entries.append(("Joined the server", date(joined_at), ago(joined_at, now)))
    entries.append(("Joined Discord", date(created_at), ago(created_at, now)))
    if boosting_since is not None:
        entries.append(("Boosting since", date(boosting_since), ago(boosting_since, now)))
    entries.append(("User ID", str(user_id), ""))
    baseline, step = 236, 54
    for label, value, extra in entries:
        card.rect(left, baseline - 38, right - left, 2, VELLUM)
        card.text(left, baseline, label, 27, QUIET)
        end = left + 232 + card.text(left + 232, baseline, value, 29, INK, face=BOLD)
        if extra:
            card.text(end + 14, baseline, extra, 25, QUIET, max_width=right - end - 14)
        baseline += step
    card.rect(left, baseline - 38, right - left, 2, VELLUM)

    _roles(card, left, baseline + 12, right, HEIGHT - 48, list(roles))
    return card.png()


def _roles(card: Canvas, left: float, baseline: float, right: float, bottom: float, roles: list[tuple[str, Color | None]]) -> None:
    """The roles in their own colours, as many as fit, and how many more there are."""
    if not roles:
        card.text(left, baseline + 12, "No roles yet", 27, QUIET)
        return
    size, step = 27, 46
    x, y = left, baseline + 12
    for index, (title, color) in enumerate(roles):
        rest = len(roles) - index
        text = lettering.fit(readable(title, title), TEXT, size, 330)[0]
        wide = 30 + lettering.width_of(text, TEXT, size)
        more = f"and {rest} more"
        last_line = y + step > bottom
        needed = wide + (26 + lettering.width_of(f"and {rest - 1} more", TEXT, size) if last_line and rest > 1 else 0)
        if x + needed > right:
            if last_line:
                card.text(x, y, more, size, QUIET)
                return
            x, y = left, y + step
        card.polygon(card.outline(x, y - 21, 24), color or SLATE)
        if color and sum(color) > 640:
            card.shield_line(x, y - 21, 24, SLATE, 1.5)  # a very light colour would vanish on ivory
        card.text(x + 30, y, text, size, INK)
        x += wide + 26
