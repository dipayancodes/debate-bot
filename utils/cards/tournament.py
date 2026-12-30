"""/tournament standings and /tournament bracket."""

from __future__ import annotations

from dataclasses import dataclass

from utils.cards.canvas import (
    BOLD, Canvas, DISPLAY, INK, IVORY, NAVY, QUIET, SLATE, STEEL, TEXT, VELLUM, WATERMARK, curve,
    shield_width,
)
from utils.cards.lettering import readable

WIDTH = 1100
STANDINGS_SHOWN = 16
ROUNDS_SHOWN = 4


@dataclass(frozen=True, slots=True)
class Contestant:
    place: int
    name: str
    username: str
    avatar: bytes | None
    wins: int
    losses: int
    points: float
    out: bool = False


@dataclass(frozen=True, slots=True)
class Match:
    number: int               # what /tournament report asks for
    round: int
    first: str
    second: str
    first_id: int
    second_id: int | None
    winner_id: int | None = None


def _header(card: Canvas) -> None:
    card.field([(0, 0), *curve(card.width, 158, 190), (card.width, 0)], NAVY)
    card.glow(card.width / 2, 0, 480, STEEL, 0.85)


def _heading(card: Canvas, title: str, subtitle: str) -> None:
    height = 116
    card.crest(56, 38, height)
    x = 56 + shield_width(height) + 28
    card.text(x, 98, readable(title, "Tournament"), 50, INK, face=DISPLAY, max_width=card.width - 60 - x, smallest=30)
    card.text(x + 2, 136, subtitle, 28, QUIET, max_width=card.width - 60 - x)


def render_standings_card(*, title: str, subtitle: str, contestants: list[Contestant]) -> bytes:
    shown = contestants[:STANDINGS_SHOWN]
    two = len(shown) > 6
    per_side = max(4, -(-len(shown) // 2)) if two else max(3, len(shown))
    step = 72 if per_side > 5 else 84
    height = max(520, 222 + per_side * step + 40)
    card = Canvas(WIDTH, height, IVORY)
    _header(card)
    card.emblem("gavels", WIDTH / 2, (height + 190) / 2, 520, WATERMARK, 0.38)
    card.frame()
    _heading(card, title, subtitle)
    if not shown:
        card.text(WIDTH / 2, 330, "Nobody has signed up yet.", 44, INK, face=DISPLAY, align="center")
        card.text(WIDTH / 2, 380, "Enter with /tournament signup.", 28, QUIET, align="center")
        return card.png()
    column = 462 if two else WIDTH - 124
    for index, person in enumerate(shown):
        side, row = divmod(index, per_side)
        _row(card, person, 62 + side * (column + 52), 218 + row * step, column, step,
             rule=row < per_side - 1 and index < len(shown) - 1)
    if len(contestants) > len(shown):
        card.text(WIDTH - 60, height - 34, f"and {len(contestants) - len(shown)} more", 25, SLATE, align="right")
    return card.png()


def _row(card: Canvas, person: Contestant, x: float, y: float, width: float, step: float, *, rule: bool) -> None:
    middle, faint = y + step / 2, 0.5 if person.out else 1.0
    if rule:
        card.rect(x, y + step - 1, width, 2, VELLUM)
    card.text(x + 46, middle + 12, str(person.place), 34, INK, face=DISPLAY, align="right", opacity=faint)
    shown = readable(person.name, person.username)
    card.round_avatar(x + 84, middle, 25, person.avatar, shown, line=2)
    points = f"{person.points:g}"
    taken = card.text(x + width, middle + 12, points, 34, INK, face=DISPLAY, align="right", opacity=faint)
    record = "out" if person.out else f"{person.wins}–{person.losses}"
    taken += 20 + card.text(x + width - taken - 20, middle + 10, record, 26, QUIET, align="right")
    card.text(x + 126, middle + 10, shown, 29, INK, face=BOLD,
              max_width=width - 126 - taken - 16, smallest=22, opacity=faint)


def render_bracket_card(
    *, title: str, subtitle: str, matches: list[Match], signed_up: int = 0, knockout: bool = True
) -> bytes:
    rounds = sorted({match.round for match in matches})[-ROUNDS_SHOWN:]
    columns = [[match for match in matches if match.round == number] for number in rounds]
    most = max((len(column) for column in columns), default=0)
    slot = 104
    height = max(540, 256 + most * slot + 28)
    card = Canvas(WIDTH, height, IVORY)
    _header(card)
    card.emblem("gavels", WIDTH / 2, (height + 190) / 2, 520, WATERMARK, 0.34)
    card.frame()
    _heading(card, title, subtitle)
    if not matches:
        card.text(WIDTH / 2, 340, "The first round has not been paired yet.", 42, INK, face=DISPLAY, align="center")
        people = "Nobody has" if not signed_up else "1 debater has" if signed_up == 1 else f"{signed_up} debaters have"
        card.text(WIDTH / 2, 390, f"{people} signed up so far.", 28, QUIET, align="center")
        return card.png()

    count, gap = len(columns), 56
    wide = min(460.0 if count == 1 else 300.0, (WIDTH - 124 - gap * (count - 1)) / count)
    start = (WIDTH - (wide * count + gap * (count - 1))) / 2
    top, room = 248, height - 248 - 32
    spots: dict[int, tuple[float, float]] = {}
    for index, column in enumerate(columns):
        x = start + index * (wide + gap)
        for row, match in enumerate(column):
            # A match stands between the two it was fed by, wherever those are
            fed = [spots[earlier.number][1] for earlier in (columns[index - 1] if index else [])
                   if earlier.winner_id is not None and earlier.winner_id in (match.first_id, match.second_id)]
            y = sum(fed) / 2 if len(fed) == 2 else top + room * (row + 0.5) / len(column)
            spots[match.number] = (x, y)
    for index, column in enumerate(columns[1:], start=1):
        for match in column:
            x, y = spots[match.number]
            for earlier in columns[index - 1]:
                if earlier.winner_id is not None and earlier.winner_id in (match.first_id, match.second_id):
                    ex, ey = spots[earlier.number]
                    turn = x - gap / 2
                    card.line([(ex + wide, ey), (turn, ey), (turn, y), (x, y)], NAVY, 3)
    for index, column in enumerate(columns):
        x = start + index * (wide + gap)
        final = knockout and index == count - 1 and count > 1 and len(column) == 1
        card.text(x + wide / 2, 234, "Final" if final else f"Round {rounds[index]}", 26, INK, face=BOLD, align="center")
        for match in column:
            _match(card, match, x, spots[match.number][1], wide)
    return card.png()


def _match(card: Canvas, match: Match, x: float, middle: float, width: float) -> None:
    """Two names on top of each other. The winner's half is navy."""
    half = 40
    card.rect(x - 3, middle - half - 3, width + 6, half * 2 + 6, NAVY)
    card.field([(x, middle - half), (x + width, middle - half), (x + width, middle + half), (x, middle + half)], IVORY)
    for person, name, y in ((match.first_id, match.first, middle - half), (match.second_id, match.second, middle)):
        won = match.winner_id is not None and person == match.winner_id
        lost = match.winner_id is not None and not won
        if won:
            card.field([(x, y), (x + width, y), (x + width, y + half), (x, y + half)], NAVY)
        card.text(x + 14, y + 28, readable(name, "Unknown") if person is not None else "No opponent", 24, INK,
                  face=BOLD if won else TEXT, max_width=width - 28, smallest=20, opacity=0.6 if lost else 1.0)
    if match.winner_id is None:
        card.rect(x, middle - 1, width, 2, VELLUM)
        card.text(x + width, middle - half - 10, f"match {match.number}", 21, QUIET, align="right")
