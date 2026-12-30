"""Fonts for the image cards, and the text that is set in them.

The fonts ship with the bot, so a card looks the same on every computer. A
name can hold any character there is, though: one that a font does not have is
taken from the next font in line, and one that no font has is left out rather
than drawn as an empty box.
"""

from __future__ import annotations

import logging
import mmap
import struct
import unicodedata
from functools import lru_cache
from pathlib import Path

from PIL import ImageFont, features

from utils.cards.scripts import as_drawn

log = logging.getLogger("debate_bot.cards")

FONT_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"

DISPLAY = "display"  # names, titles and figures
TEXT = "text"        # everything small
BOLD = "bold"

_OWN = {
    DISPLAY: "Piazzolla-ExtraBold.ttf",
    TEXT: "AtkinsonHyperlegibleNext-Medium.ttf",
    BOLD: "AtkinsonHyperlegibleNext-Bold.ttf",
}

# (file, size next to the main font). Shipped with the bot first, then what
# Windows, macOS and the common Linux distributions bring along for the scripts
# whose fonts are too large to ship: Chinese, Japanese, Korean, Indic, Thai.
_FALLBACKS: list[tuple[str, float]] = [
    (str(FONT_DIR / "DejaVuSans-Bold.ttf"), 0.88),
    (str(FONT_DIR / "NotoSansSymbols-Bold.ttf"), 0.96),
    ("C:/Windows/Fonts/Nirmala.ttc", 1.0),
    ("C:/Windows/Fonts/NirmalaB.ttf", 1.0),
    ("C:/Windows/Fonts/Nirmala.ttf", 1.0),
    ("C:/Windows/Fonts/msyhbd.ttc", 0.94),
    ("C:/Windows/Fonts/YuGothB.ttc", 0.94),
    ("C:/Windows/Fonts/malgunbd.ttf", 0.94),
    ("C:/Windows/Fonts/LeelaUIb.ttf", 1.0),
    ("C:/Windows/Fonts/segoeuib.ttf", 0.96),
    ("C:/Windows/Fonts/ebrimabd.ttf", 0.96),
    ("C:/Windows/Fonts/seguisym.ttf", 0.92),
    ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0.94),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0.94),
    ("/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf", 1.0),
    ("/usr/share/fonts/truetype/noto/NotoSansBengali-Bold.ttf", 1.0),
    ("/usr/share/fonts/truetype/noto/NotoSansThai-Bold.ttf", 1.0),
    ("/usr/share/fonts/truetype/freefont/FreeSansBold.ttf", 0.96),
    (str(FONT_DIR / "NotoEmoji-Bold.ttf"), 0.92),
]

# Whether Pillow itself can join and order the letters of scripts such as
# Arabic. On Windows it usually cannot, and utils/cards/scripts.py does it.
_SHAPED = features.check("raqm")

# "Small capitals" that people paste into their names. No single font has all
# of them, so they become the capitals they are standing in for.
_SMALL_CAPITALS = dict(zip("ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘꞯʀꜱᴛᴜᴠᴡʏᴢ", "ABCDEFGHIJKLMNOPQRSTUVWYZ"))


def add_fallback_font(path: str) -> None:
    """Try this font too, before the others, for characters the cards' own fonts lack."""
    if path and Path(path).is_file() and all(path != known for known, _ in _FALLBACKS):
        _FALLBACKS.insert(0, (path, 0.96))
        _chain.cache_clear()
        _runs.cache_clear()


# ----------------------------------------------------------------------
# Which characters a font file has
# ----------------------------------------------------------------------


@lru_cache(maxsize=64)
def _characters(path: str) -> frozenset[int]:
    """Every character a font can draw, read from its character table."""
    try:
        # Mapped and not read: a font for Chinese has twenty megabytes, its table a few kilobytes
        with open(path, "rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return frozenset(_read_character_table(data))
    except (OSError, struct.error, ValueError) as exc:
        log.debug("Font %s cannot be used: %s", path, exc)
        return frozenset()


def _read_character_table(data: mmap.mmap) -> set[int]:
    start = struct.unpack_from(">I", data, 12)[0] if data[:4] == b"ttcf" else 0
    count = struct.unpack_from(">H", data, start + 4)[0]
    table = None
    for index in range(count):
        tag, _, offset, _ = struct.unpack_from(">4sIII", data, start + 12 + index * 16)
        if tag == b"cmap":
            table = offset
    if table is None:
        raise ValueError("no character table")

    found: set[int] = set()
    for index in range(struct.unpack_from(">H", data, table + 2)[0]):
        platform, encoding, offset = struct.unpack_from(">HHI", data, table + 4 + index * 8)
        if (platform, encoding) not in ((0, 3), (0, 4), (0, 6), (3, 1), (3, 10)):
            continue
        at = table + offset
        kind = struct.unpack_from(">H", data, at)[0]
        if kind == 12:
            for group in range(struct.unpack_from(">I", data, at + 12)[0]):
                first, last, _ = struct.unpack_from(">III", data, at + 16 + group * 12)
                found.update(range(first, last + 1))
        elif kind == 4:
            segments = struct.unpack_from(">H", data, at + 6)[0] // 2
            ends = struct.unpack_from(f">{segments}H", data, at + 14)
            starts = struct.unpack_from(f">{segments}H", data, at + 16 + segments * 2)
            for first, last in zip(starts, ends):
                if first != 0xFFFF:
                    found.update(range(first, last + 1))
    return found


@lru_cache(maxsize=8)
def _chain(face: str) -> tuple[tuple[str, float], ...]:
    own = (str(FONT_DIR / _OWN[face]), 1.0)
    return tuple(entry for entry in (own, *_FALLBACKS) if Path(entry[0]).is_file())


@lru_cache(maxsize=512)
def _font(path: str, size: int, shaped: bool) -> ImageFont.FreeTypeFont:
    engine = ImageFont.Layout.RAQM if shaped else ImageFont.Layout.BASIC
    return ImageFont.truetype(path, size=size, layout_engine=engine)


# ----------------------------------------------------------------------
# Setting text
# ----------------------------------------------------------------------


def _joins_previous(char: str) -> bool:
    return unicodedata.category(char) in ("Mn", "Mc", "Me") or char in "\u200d\ufe0f\ufe0e"


@lru_cache(maxsize=2048)
def _runs(text: str, face: str) -> tuple[tuple[str, str, float], ...]:
    """Split text into stretches that one font can draw: ``(text, font file, size)``."""
    chain = _chain(face)
    runs: list[list] = []
    for char in text if _SHAPED else as_drawn(text):
        if _joins_previous(char):
            if runs and ord(char) in _characters(runs[-1][1]):
                runs[-1][0] += char
            continue
        found = next((entry for entry in chain if ord(char) in _characters(entry[0])), None)
        if found is None:
            continue
        if runs and (runs[-1][1] == found[0] or char == " "):
            runs[-1][0] += char
        else:
            runs.append([char, *found])
    return tuple((run[0], run[1], run[2]) for run in runs)


def layout(text: str, face: str, size: float) -> tuple[list[tuple[str, ImageFont.FreeTypeFont, float]], float]:
    """Everything needed to draw a line: ``(text, font, x)`` for each stretch, and the full width."""
    pieces, x = [], 0.0
    own = _chain(face)[0][0]
    for run, path, scale in _runs(text, face):
        font = _font(path, max(1, round(size * scale)), _SHAPED and path != own)
        pieces.append((run, font, x))
        x += font.getlength(run)
    return pieces, x


def width_of(text: str, face: str, size: float) -> float:
    return layout(text, face, size)[1]


def fit(text: str, face: str, size: float, max_width: float, *, smallest: float | None = None) -> tuple[str, float]:
    """Make a line fit: smaller letters first, and only then a shorter text."""
    smallest = min(size, smallest or size)
    width = width_of(text, face, size)
    if width > max_width and smallest < size:
        size = max(smallest, size * max_width / width)
        while size > smallest and width_of(text, face, size) > max_width:
            size -= 1
    if width_of(text, face, size) <= max_width:
        return text, size
    while text and width_of(text.rstrip() + "…", face, size) > max_width:
        text = text[:-1]
    return text.rstrip() + "…", size


def wrap(text: str, face: str, size: float, max_width: float, lines: int) -> list[str]:
    """Break text into at most this many lines, shortening the last one if it must be."""
    done: list[str] = []
    words = text.split()
    while words and len(done) < lines:
        line = words.pop(0)
        while words and width_of(f"{line} {words[0]}", face, size) <= max_width:
            line = f"{line} {words.pop(0)}"
        if words and len(done) == lines - 1:
            line = " ".join([line, *words])
        done.append(fit(line, face, size, max_width)[0])
    return done


def readable(name: str, otherwise: str = "") -> str:
    """A name as it can be drawn.

    Styled letters such as 𝓝𝓪𝓶𝓮 or ɴᴀᴍᴇ become ordinary ones, piles of accents
    are cleared away, and if nothing is left the second name is used.
    """
    for candidate in (name, otherwise):
        text = unicodedata.normalize("NFKC", "".join(_SMALL_CAPITALS.get(c, c) for c in candidate or ""))
        kept: list[str] = []
        for char in text:
            if unicodedata.category(char) in ("Mn", "Me") and kept and ord(kept[-1]) < 0x590:
                continue  # an accent that has no letter of its own: decoration
            if unicodedata.category(char) in ("Cc", "Cs", "Co", "Cn") or char in "\u200b\u200e\u200f\u2060\ufeff":
                continue
            kept.append(char)
        text = " ".join("".join(kept).split())
        drawn = "".join(run for run, _, _ in _runs(text, DISPLAY)).strip()
        if any(char.isalnum() for char in drawn) or (drawn and candidate is otherwise):
            return drawn
    return (otherwise or name or "?").strip()
