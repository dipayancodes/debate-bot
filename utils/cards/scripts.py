"""Puts the letters of a name into the order and the shapes they are drawn in.

Arabic letters join up and change shape, Arabic and Hebrew run from right to
left, and some vowels of Hindi and Bengali are written before the letter they
follow. Pillow can do all of that with the help of FriBiDi, a library that its
Windows version does not come with. Without it a name such as محمد came out
backwards and in pieces. This covers what a name needs, and is only used where
that library is missing.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from itertools import groupby

_MIRRORED = str.maketrans("()[]{}<>«»", ")(][}{><»«")
_LAM_ALIF = {"\u0644" + alif for alif in "\u0622\u0623\u0625\u0627"}  # always written as one sign
_TATWEEL = "\u0640"  # a stroke that only makes a word longer; everything joins it


@lru_cache(maxsize=1)
def _arabic_forms() -> dict[str, dict[str, str]]:
    """For each letter, how it looks alone, at the start, in the middle and at the end."""
    forms: dict[str, dict[str, str]] = {}
    for code in range(0xFB50, 0xFEFD):
        kind, *letters = unicodedata.decomposition(chr(code)).split() or ("",)
        plain = "".join(chr(int(letter, 16)) for letter in letters)
        if kind in ("<isolated>", "<initial>", "<medial>", "<final>") and (len(plain) == 1 or plain in _LAM_ALIF):
            forms.setdefault(plain, {}).setdefault(kind.strip("<>"), chr(code))
    return forms


def _join_arabic(text: str) -> str:
    forms = _arabic_forms()
    letters: list[str] = []
    for char in text:
        if letters and letters[-1] + char in _LAM_ALIF:
            letters[-1] += char
        else:
            letters.append(char)

    def reaches_on(letter: str) -> bool:
        return letter == _TATWEEL or "initial" in forms.get(letter, {})

    def is_reached(letter: str) -> bool:
        return letter == _TATWEEL or "final" in forms.get(letter, {})

    drawn = []
    for index, letter in enumerate(letters):
        before = index > 0 and reaches_on(letters[index - 1]) and is_reached(letter)
        after = index + 1 < len(letters) and reaches_on(letter) and is_reached(letters[index + 1])
        place = "medial" if before and after else "final" if before else "initial" if after else "isolated"
        drawn.append(forms.get(letter, {}).get(place, letter))
    return "".join(drawn)


def _runs_leftward(char: str) -> bool | None:
    kind = unicodedata.bidirectional(char)
    return True if kind in ("R", "AL") else False if kind in ("L", "EN", "AN") else None


def _order_right_to_left(text: str) -> str:
    # Vowel points would need to be placed on their letters; names do without them
    text = "".join(c for c in text if not (unicodedata.category(c) == "Mn" and 0x590 <= ord(c) < 0x700))
    known = [_runs_leftward(char) for char in text]
    whole = next(direction for direction in known if direction is not None)
    # A space or a sign goes with the letters around it, or with the line if those differ
    directions: list[bool] = []
    for index, direction in enumerate(known):
        if direction is None:
            before = directions[index - 1] if index else whole
            after = next((later for later in known[index:] if later is not None), whole)
            direction = before if before == after else whole
        directions.append(direction)
    pieces = []
    for leftward, group in groupby(zip(directions, text), key=lambda pair: pair[0]):
        piece = "".join(char for _, char in group)
        pieces.append(_join_arabic(piece)[::-1].translate(_MIRRORED) if leftward else piece)
    return "".join(reversed(pieces) if whole else pieces)


def _vowels_that_go_first() -> re.Pattern[str]:
    """A group of consonants in an Indic script, and the vowel sign that is written before it."""
    groups = []
    for block, signs in ((0x900, (0x3F,)), (0x980, (0x3F, 0x47, 0x48)), (0xA00, (0x3F,)), (0xA80, (0x3F,))):
        # These scripts have the same letters at the same places of their blocks
        letter = f"[{chr(block + 0x15)}-{chr(block + 0x39)}{chr(block + 0x58)}-{chr(block + 0x5F)}]{chr(block + 0x3C)}?"
        vowels = "".join(chr(block + sign) for sign in signs)
        groups.append(f"((?:{letter}{chr(block + 0x4D)})*{letter})([{vowels}])")
    return re.compile("|".join(groups))


_BEFORE = _vowels_that_go_first()


def as_drawn(text: str) -> str:
    """The text for an engine that draws one character after the other, from left to right."""
    if text.isascii():
        return text
    text = text.replace("\u09CB", "\u09C7\u09BE").replace("\u09CC", "\u09C7\u09D7")  # signs with two halves
    text = _BEFORE.sub(lambda found: "".join(part for part in reversed(found.groups()) if part), text)
    if any(_runs_leftward(char) for char in text):
        text = _order_right_to_left(text)
    return text
