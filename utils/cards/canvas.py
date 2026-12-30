"""The parts every card is made of, all of them taken from the server's crest.

The crest is a shield in two colours, divided into quarters that swap those
colours, with a book, scales, a globe and crossed gavels in them. The cards use
the same two colours, the curve that divides the quarters, the double border,
the outline of the shield and the four emblems. Whatever crosses from a navy
area into an ivory one swaps its colour on the way, as on the crest.

A card is drawn at twice its size and scaled down at the end, which is what
makes its edges smooth.
"""

from __future__ import annotations

import io
import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable, NamedTuple

from PIL import Image, ImageChops, ImageDraw

from utils.cards import lettering
from utils.cards.lettering import BOLD, DISPLAY, TEXT

__all__ = [
    "BOLD", "BRONZE", "Canvas", "Color", "DISPLAY", "Fill", "GOLD", "HAIRLINE", "INK", "IVORY", "MIDNIGHT",
    "MIST", "NAVY", "QUIET", "SHADOW", "SILVER", "SLATE", "STEEL", "Swap", "TEXT", "VELLUM", "WATERMARK",
    "curve", "shield_width",
]

Color = tuple[int, int, int]
Point = tuple[float, float]

NAVY: Color = (0, 25, 72)         # the crest's navy, #001948
IVORY: Color = (254, 249, 227)    # the crest's ivory, #FEF9E3
MIDNIGHT: Color = (0, 14, 44)     # navy in shadow
MIST: Color = (172, 187, 216)     # small text on navy
SLATE: Color = (82, 95, 128)      # small text on ivory
STEEL: Color = (38, 66, 122)      # lines and quiet shapes on navy
VELLUM: Color = (236, 227, 196)   # lines and quiet shapes on ivory
GOLD: Color = (221, 173, 74)      # only ever for a first place or a goal reached
SILVER: Color = (186, 196, 212)
BRONZE: Color = (190, 128, 84)

SCALE = 2
_CREST_DIR = Path(__file__).resolve().parents[2] / "assets" / "crest"


class Swap(NamedTuple):
    """A colour that depends on what it is painted on. None leaves that ground as it is."""

    on_navy: Color | None
    on_ivory: Color | None


INK = Swap(IVORY, NAVY)          # main text and emblems, readable on both
QUIET = Swap(MIST, SLATE)        # labels
HAIRLINE = Swap(STEEL, VELLUM)   # rules
SHADOW = Swap(STEEL, None)       # a large emblem behind the content, on navy only
WATERMARK = Swap(None, VELLUM)   # the same on ivory only

Fill = Color | Swap


@lru_cache(maxsize=1)
def _shield_data() -> dict:
    return json.loads((_CREST_DIR / "shield.json").read_text(encoding="utf-8"))


def shield_width(height: float) -> float:
    return height * _shield_data()["ratio"]


@lru_cache(maxsize=96)
def _emblem_mask(name: str, width: int) -> Image.Image:
    with Image.open(_CREST_DIR / f"{name}.png") as raw:
        mask = raw.convert("L")
    return mask.resize((width, max(1, round(mask.height * width / mask.width))), Image.Resampling.LANCZOS)


@lru_cache(maxsize=16)
def _crest_image(height: int) -> Image.Image:
    with Image.open(_CREST_DIR / "crest.png") as raw:
        crest = raw.convert("RGBA")
    return crest.resize((round(crest.width * height / crest.height), height), Image.Resampling.LANCZOS)


class Canvas:
    """A card while it is being drawn. All measures are in pixels of the finished card."""

    def __init__(self, width: int, height: int, ground: Color = NAVY) -> None:
        self.width, self.height = width, height
        size = (width * SCALE, height * SCALE)
        self.image = Image.new("RGB", size, ground)
        # Where the ground is navy. This is what lets text and emblems swap colour.
        self.navy = Image.new("L", size, 255 if ground == NAVY else 0)

    # ------------------------------------------------------------------
    # Painting through a mask: everything below ends up here
    # ------------------------------------------------------------------

    def _stamp(self, mask: Image.Image, at: tuple[int, int], fill: Fill, opacity: float = 1.0) -> None:
        if opacity < 1.0:
            mask = mask.point(lambda value: round(value * opacity))
        if not isinstance(fill, Swap):
            self.image.paste(fill, at, mask)
            return
        ground = self.navy.crop((*at, at[0] + mask.width, at[1] + mask.height))
        if fill.on_navy is not None:
            self.image.paste(fill.on_navy, at, ImageChops.multiply(mask, ground))
        if fill.on_ivory is not None:
            self.image.paste(fill.on_ivory, at, ImageChops.multiply(mask, ImageChops.invert(ground)))

    def _shape(
        self, box: tuple[float, float, float, float], draw: Callable[[ImageDraw.ImageDraw, Callable], None]
    ) -> tuple[Image.Image, tuple[int, int]]:
        """Draw a shape twice as large again, so that slanted and curved edges come out clean."""
        x0, y0 = math.floor(box[0] * SCALE) - 2, math.floor(box[1] * SCALE) - 2
        x1, y1 = math.ceil(box[2] * SCALE) + 2, math.ceil(box[3] * SCALE) + 2
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = max(x0 + 1, min(self.image.width, x1)), max(y0 + 1, min(self.image.height, y1))
        fine = Image.new("L", ((x1 - x0) * 2, (y1 - y0) * 2), 0)

        def place(point: Point) -> Point:
            return ((point[0] * SCALE - x0) * 2, (point[1] * SCALE - y0) * 2)

        draw(ImageDraw.Draw(fine), place)
        return fine.resize((x1 - x0, y1 - y0), Image.Resampling.BOX), (x0, y0)

    # ------------------------------------------------------------------
    # Shapes
    # ------------------------------------------------------------------

    def polygon(self, points: Iterable[Point], fill: Fill, opacity: float = 1.0) -> None:
        points = list(points)
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        mask, at = self._shape(
            (min(xs), min(ys), max(xs), max(ys)),
            lambda draw, place: draw.polygon([place(p) for p in points], fill=255),
        )
        self._stamp(mask, at, fill, opacity)

    def field(self, points: Iterable[Point], ground: Color) -> None:
        """Paint a part of the card navy or ivory, and remember which it is."""
        points = list(points)
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        mask, at = self._shape(
            (min(xs), min(ys), max(xs), max(ys)),
            lambda draw, place: draw.polygon([place(p) for p in points], fill=255),
        )
        self.image.paste(ground, at, mask)
        self.navy.paste(255 if ground == NAVY else 0, at, mask)

    def rect(self, x: float, y: float, width: float, height: float, fill: Fill,
             *, radius: float = 0.0, opacity: float = 1.0) -> None:
        if width <= 0 or height <= 0:
            return
        radius = min(radius, width / 2, height / 2)

        def draw(pen: ImageDraw.ImageDraw, place: Callable) -> None:
            (ax, ay), (bx, by) = place((x, y)), place((x + width, y + height))
            pen.rounded_rectangle((ax, ay, bx - 1, by - 1), radius=radius * SCALE * 2, fill=255)

        mask, at = self._shape((x, y, x + width, y + height), draw)
        self._stamp(mask, at, fill, opacity)

    def ellipse(self, cx: float, cy: float, radius: float, fill: Fill,
                *, line: float = 0.0, opacity: float = 1.0) -> None:
        """A disc, or a ring when a line width is given."""

        def draw(pen: ImageDraw.ImageDraw, place: Callable) -> None:
            (ax, ay), (bx, by) = place((cx - radius, cy - radius)), place((cx + radius, cy + radius))
            pen.ellipse((ax, ay, bx, by), fill=255)
            if line:
                inset = line * SCALE * 2
                pen.ellipse((ax + inset, ay + inset, bx - inset, by - inset), fill=0)

        mask, at = self._shape((cx - radius, cy - radius, cx + radius, cy + radius), draw)
        self._stamp(mask, at, fill, opacity)

    def line(self, points: list[Point], fill: Fill, width: float = 2.0, opacity: float = 1.0) -> None:
        xs, ys = [p[0] for p in points], [p[1] for p in points]

        def draw(pen: ImageDraw.ImageDraw, place: Callable) -> None:
            pen.line([place(p) for p in points], fill=255, width=max(1, round(width * SCALE * 2)), joint="curve")

        mask, at = self._shape(
            (min(xs) - width, min(ys) - width, max(xs) + width, max(ys) + width), draw
        )
        self._stamp(mask, at, fill, opacity)

    # ------------------------------------------------------------------
    # The crest
    # ------------------------------------------------------------------

    @staticmethod
    def outline(x: float, y: float, height: float, ring: int = 0) -> list[Point]:
        """The shield's outline. Rings 0 to 3 are the crest's own border lines, outside to inside."""
        width = shield_width(height)
        return [(x + px * width, y + py * height) for px, py in _shield_data()["rings"][ring]]

    def shield(self, x: float, y: float, height: float, *, border: tuple[Fill, Fill, Fill], inside: Fill | None) -> None:
        """A shield with the crest's double border. ``x, y`` is its top left corner."""
        for ring, fill in enumerate((*border, inside)):
            if fill is not None:
                self.polygon(self.outline(x, y, height, ring), fill)

    def shield_level(self, x: float, y: float, height: float, fraction: float) -> float:
        """Fill a shield with ivory from the bottom up. The surface is the crest's curve.

        The level is worked out from the area, not the height: the shield is
        pointed, and a third of its height is much less than a third of it.
        Returns where the lowest point of the surface is.
        """
        points = self.outline(x, y, height, 3)
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        mask, at = self._shape(
            (min(xs), min(ys), max(xs), max(ys)),
            lambda draw, place: draw.polygon([place(p) for p in points], fill=255),
        )
        surface_at = y
        if fraction < 1.0:
            swell = mask.width * 0.085
            rows = mask.reduce((mask.width, 1)).tobytes()  # how full each line of the shield is
            wanted, seen, level = sum(rows) * max(0.0, fraction), 0, mask.height
            for level in range(mask.height - 1, -1, -1):
                seen += rows[level]
                if seen >= wanted:
                    break
            fine = Image.new("L", (mask.width * 2, mask.height * 2), 0)
            surface = [(px * 2, (py + level - swell * 0.62) * 2) for px, py in curve(mask.width, 0.0, swell)]
            surface_at = (at[1] + level + swell * 0.38) / SCALE
            if fraction > 0:
                ImageDraw.Draw(fine).polygon([(0, fine.height), *surface, (fine.width, fine.height)], fill=255)
            mask = ImageChops.multiply(mask, fine.resize(mask.size, Image.Resampling.BOX))
        self.image.paste(IVORY, at, mask)
        self.navy.paste(0, at, mask)
        return surface_at

    def shield_line(self, x: float, y: float, height: float, fill: Fill, width: float = 2.5, opacity: float = 1.0) -> None:
        """Only the outline of a shield."""
        points = self.outline(x, y, height)
        self.line([*points, points[0], points[1]], fill, width, opacity)

    def crest(self, x: float, y: float, height: float) -> float:
        """The whole crest in its own colours. Returns its width."""
        crest = _crest_image(round(height * SCALE))
        self.image.paste(crest, (round(x * SCALE), round(y * SCALE)), crest)
        return crest.width / SCALE

    def emblem(self, name: str, cx: float, cy: float, width: float, fill: Fill = INK, opacity: float = 1.0) -> None:
        """One of the four emblems (book, scales, globe, gavels), centred on a point."""
        mask = _emblem_mask(name, max(1, round(width * SCALE)))
        x, y = round(cx * SCALE - mask.width / 2), round(cy * SCALE - mask.height / 2)
        left, top = max(0, -x), max(0, -y)
        right, bottom = min(mask.width, self.image.width - x), min(mask.height, self.image.height - y)
        if right > left and bottom > top:
            self._stamp(mask.crop((left, top, right, bottom)), (x + left, y + top), fill, opacity)

    def glow(self, cx: float, cy: float, radius: float, color: Color, opacity: float) -> None:
        """Soft light, only on navy, so that large areas are not flat."""
        size = round(radius * 2 * SCALE)
        light = ImageChops.invert(Image.radial_gradient("L")).resize((size, size), Image.Resampling.BILINEAR)
        light = light.point(lambda value: round(max(0, value - 74) / 181 * 255 * opacity))
        x, y = round((cx - radius) * SCALE), round((cy - radius) * SCALE)
        left, top = max(0, -x), max(0, -y)
        light = light.crop((left, top, min(size, self.image.width - x), min(size, self.image.height - y)))
        ground = self.navy.crop((x + left, y + top, x + left + light.width, y + top + light.height))
        self.image.paste(color, (x + left, y + top), ImageChops.multiply(light, ground))

    # ------------------------------------------------------------------
    # Text
    # ------------------------------------------------------------------

    def text(
        self, x: float, y: float, text: str, size: float, fill: Fill = INK, *, face: str = TEXT,
        align: str = "left", max_width: float | None = None, smallest: float | None = None, opacity: float = 1.0,
    ) -> float:
        """Set one line with its baseline at ``y``. Returns the width it takes."""
        text = str(text)
        if max_width is not None:
            text, size = lettering.fit(text, face, size, max_width, smallest=smallest)
        pieces, width = lettering.layout(text, face, size * SCALE)
        if not pieces:
            return 0.0
        start = x * SCALE - {"left": 0.0, "center": width / 2, "right": width}[align]
        margin = round(size * SCALE)
        x0, y0 = math.floor(start) - margin, round(y * SCALE) - margin * 2
        mask = Image.new("L", (math.ceil(width) + margin * 2, margin * 3), 0)
        pen = ImageDraw.Draw(mask)
        for piece, font, offset in pieces:
            pen.text((start - x0 + offset, margin * 2), piece, font=font, fill=255, anchor="ls")
        left, top = max(0, -x0), max(0, -y0)
        mask = mask.crop((left, top, min(mask.width, self.image.width - x0), min(mask.height, self.image.height - y0)))
        self._stamp(mask, (x0 + left, y0 + top), fill, opacity)
        return width / SCALE

    # ------------------------------------------------------------------
    # People
    # ------------------------------------------------------------------

    def _picture(self, data: bytes | None, name: str, width: int, height: int) -> Image.Image:
        """An avatar that fills this space, or the member's first letter in its place."""
        if data:
            try:
                with Image.open(io.BytesIO(data)) as raw:
                    picture = raw.convert("RGBA")
                side = max(width, height)
                picture = picture.resize((side, side), Image.Resampling.LANCZOS)
                left, top = (side - width) // 2, (side - height) // 2
                flat = Image.new("RGB", (width, height), STEEL)
                cut = picture.crop((left, top, left + width, top + height))
                flat.paste(cut, (0, 0), cut)
                return flat
            except Exception:  # a picture that cannot be read must not cost anyone their card
                lettering.log.debug("An avatar could not be read", exc_info=True)
        blank = Canvas(max(1, width // SCALE + 1), max(1, height // SCALE + 1), NAVY)
        blank.glow(blank.width / 2, 0, blank.height, STEEL, 0.9)
        letter = next((char for char in name if char.isalnum()), "?").upper()
        size = min(blank.width, blank.height) * 0.56
        blank.text(blank.width / 2, blank.height * 0.48 + size * 0.33, letter, size, IVORY, face=DISPLAY, align="center")
        return blank.image.crop((0, 0, width, height))

    def shield_avatar(self, cx: float, y: float, height: float, data: bytes | None, name: str,
                      *, border: tuple[Fill, Fill, Fill] = (NAVY, IVORY, NAVY)) -> None:
        """A member's picture inside the shield, with the crest's own border around it."""
        width = shield_width(height)
        x = cx - width / 2
        self.shield(x, y, height, border=border, inside=None)
        points = self.outline(x, y, height, 3)
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        mask, at = self._shape(
            (min(xs), min(ys), max(xs), max(ys)),
            lambda draw, place: draw.polygon([place(p) for p in points], fill=255),
        )
        self.image.paste(self._picture(data, name, mask.width, mask.height), at, mask)

    def round_avatar(self, cx: float, cy: float, radius: float, data: bytes | None, name: str,
                     *, ring: Fill = INK, line: float = 3.0) -> None:
        self.ellipse(cx, cy, radius + line, ring)
        mask, at = self._shape(
            (cx - radius, cy - radius, cx + radius, cy + radius),
            lambda draw, place: draw.ellipse((*place((cx - radius, cy - radius)), *place((cx + radius, cy + radius))), fill=255),
        )
        self.image.paste(self._picture(data, name, mask.width, mask.height), at, mask)

    def square_avatar(self, x: float, y: float, side: float, data: bytes | None, name: str) -> None:
        at = (round(x * SCALE), round(y * SCALE))
        self.image.paste(self._picture(data, name, round(side * SCALE), round(side * SCALE)), at)

    # ------------------------------------------------------------------
    # Finishing
    # ------------------------------------------------------------------

    def frame(self) -> None:
        """The crest's double border, around the whole card."""
        for inset, width, fill in ((0, 9, NAVY), (9, 5, IVORY), (14, 5, NAVY)):
            w, h = self.width - inset * 2, self.height - inset * 2
            for box in ((inset, inset, w, width), (inset, inset + h - width, w, width),
                        (inset, inset, width, h), (inset + w - width, inset, width, h)):
                x, y, bw, bh = (round(v * SCALE) for v in box)
                self.image.paste(fill, (x, y, x + bw, y + bh))

    def png(self) -> bytes:
        """The finished card, with its corners rounded off."""
        size = (self.width, self.height)
        card = self.image.resize(size, Image.Resampling.LANCZOS).convert("RGBA")
        corners = Image.new("L", (self.width * 4, self.height * 4), 0)
        ImageDraw.Draw(corners).rounded_rectangle((0, 0, self.width * 4 - 1, self.height * 4 - 1), radius=64, fill=255)
        card.putalpha(corners.resize(size, Image.Resampling.BOX))
        out = io.BytesIO()
        card.save(out, format="PNG", compress_level=6)
        return out.getvalue()


def curve(width: float, edge: float, middle: float, steps: int = 72) -> list[Point]:
    """The crest's dividing line, from left to right: highest at the sides, lowest in the middle."""
    half = width / 2
    return [
        (width * i / steps, middle - (middle - edge) * ((width * i / steps - half) / half) ** 2)
        for i in range(steps + 1)
    ]
