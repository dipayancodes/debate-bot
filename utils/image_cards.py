"""White-and-navy PNG image cards using Pillow with avatar caching."""

from __future__ import annotations

import asyncio
import io
import logging
import ssl
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

import aiohttp
from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger("debate_bot.cards")

# Palette: white background with navy structure and readable text.
BG_DARK = (248, 250, 253)
CARD_BG = (255, 255, 255)
CARD_INNER = (239, 244, 250)
BORDER_NAVY = (27, 55, 91)
GOLD = (27, 55, 91)
GOLD_BRIGHT = (21, 43, 73)
TEXT_WHITE = (24, 38, 58)
TEXT_MUTED = (89, 105, 124)
NAVY = (24, 48, 80)
LIGHT_TEXT = (248, 250, 253)
EMERALD = (46, 204, 113)
CRIMSON = (231, 76, 60)

# Decorative accents drawn from the server crest (navy + ivory + brass).
# These are deliberately separate from the text colours above: the existing
# text colours are already contrast-checked against the light card, and a pale
# gold would not be readable as body text. Gold is used only for rules,
# emblems, brackets and edge accents -- never for text on a light surface.
ACCENT_GOLD = (176, 141, 74)
ACCENT_GOLD_SOFT = (212, 186, 130)
IVORY = (245, 241, 230)
NAVY_DEEP = (18, 35, 62)
HAIRLINE = (240, 244, 249)

_ASSET_DIR = Path(__file__).resolve().parent.parent / "assets"
_CREST_CACHE: dict[tuple[str, int], Image.Image] = {}


def _crest(height: int, *, ivory: bool = False) -> Image.Image | None:
    """Load the server crest at a given height, cached per size.

    Returns None when the asset is absent so cards still render on an install
    that has not shipped it.
    """
    key = ("ivory" if ivory else "full", height)
    hit = _CREST_CACHE.get(key)
    if hit is not None:
        return hit
    path = _ASSET_DIR / ("crest_ivory.png" if ivory else "crest.png")
    if not path.is_file():
        return None
    try:
        with Image.open(path) as raw:
            img = raw.convert("RGBA")
        ratio = height / img.height
        img = img.resize((max(1, round(img.width * ratio)), height), Image.Resampling.LANCZOS)
    except Exception as exc:  # a broken asset must never break a card
        log.debug("Crest could not be loaded: %s", exc)
        return None
    _CREST_CACHE[key] = img
    return img


def _paste_crest(canvas: Image.Image, box: tuple[int, int], height: int, *, ivory: bool = False,
                 opacity: float = 1.0) -> int:
    """Paste the crest and return the width used (0 if unavailable)."""
    crest = _crest(height, ivory=ivory)
    if crest is None:
        return 0
    if opacity < 1.0:
        crest = crest.copy()
        crest.putalpha(crest.getchannel("A").point(lambda a: int(a * opacity)))
    canvas.paste(crest, box, crest)
    return crest.width


def _hairline_field(img: Image.Image, spacing: int = 26) -> None:
    """Lay a faint diagonal hairline texture over the page background.

    Drawn before the card body so it only shows in the margin, giving the
    flat background a little depth without touching anything inside the card.
    """
    draw = ImageDraw.Draw(img)
    w, h = img.size
    for x in range(-h, w + h, spacing):
        draw.line((x, 0, x + h, h), fill=HAIRLINE, width=1)


def _gold_rule(draw: ImageDraw.ImageDraw, x0: int, x1: int, y: int, *, width: int = 2,
               color: tuple[int, int, int] = ACCENT_GOLD) -> None:
    """A single brass rule -- the strongest signal of the crest's palette."""
    draw.rectangle((x0, y, x1, y + width - 1), fill=color)


def _corner_brackets(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], *,
                     length: int = 26, width: int = 2,
                     color: tuple[int, int, int] = ACCENT_GOLD) -> None:
    """Brass corner brackets just inside the card edge."""
    x0, y0, x1, y1 = box
    for (cx, cy, dx, dy) in ((x0, y0, 1, 1), (x1, y0, -1, 1), (x0, y1, 1, -1), (x1, y1, -1, -1)):
        draw.line((cx, cy, cx + dx * length, cy), fill=color, width=width)
        draw.line((cx, cy, cx, cy + dy * length), fill=color, width=width)


def _fleuron(draw: ImageDraw.ImageDraw, cx: int, cy: int, *, reach: int = 54,
             color: tuple[int, int, int] = ACCENT_GOLD) -> None:
    """A small brass diamond flanked by tapering rules.

    Used in place of a wordmark: it finishes the card without putting any
    invented text on it.
    """
    draw.polygon([(cx, cy - 4), (cx + 4, cy), (cx, cy + 4), (cx - 4, cy)], fill=color)
    for direction in (-1, 1):
        start = cx + direction * 10
        end = cx + direction * reach
        draw.line((start, cy, end, cy), fill=color, width=1)
        draw.ellipse(
            (end + direction * 3 - 2, cy - 2, end + direction * 3 + 2, cy + 2), fill=color
        )


def _spaced(text: str, gap: str = "\u2009") -> str:
    """Letterspacing for small-caps labels, using thin spaces."""
    return gap.join(text)

class AvatarCache:
    """In-memory LRU+TTL cache for user avatar bytes."""

    def __init__(self, max_items: int = 256, ttl_seconds: float = 1800.0) -> None:
        self.max_items = max_items
        self.ttl_seconds = ttl_seconds
        self._store: OrderedDict[str, tuple[float, bytes]] = OrderedDict()

    def get(self, url: str) -> bytes | None:
        entry = self._store.get(url)
        if not entry:
            return None
        ts, data = entry
        if time.monotonic() - ts > self.ttl_seconds:
            self._store.pop(url, None)
            return None
        self._store.move_to_end(url)
        return data

    def set(self, url: str, data: bytes) -> None:
        self._store[url] = (time.monotonic(), data)
        self._store.move_to_end(url)
        while len(self._store) > self.max_items:
            self._store.popitem(last=False)


_AVATAR_CACHE = AvatarCache()


async def fetch_avatar_bytes(url: str | None) -> bytes | None:
    if not url:
        return None
    cached = _AVATAR_CACHE.get(url)
    if cached is not None:
        return cached
    try:
        ctx = ssl.create_default_context()
        async with aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=ctx),
            timeout=aiohttp.ClientTimeout(total=8),
        ) as session:
            async with session.get(url) as resp:
                if resp.status == 200:
                    data = await resp.read()
                    _AVATAR_CACHE.set(url, data)
                    return data
    except Exception as exc:
        log.debug("Avatar fetch failed (%s): %s", url, exc)
    return None


def _load_font(size: int, *, bold: bool = False, font_path: str = "", bold_path: str = "",
               serif: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = []
    if bold and bold_path:
        candidates.append(bold_path)
    if font_path:
        candidates.append(font_path)
    if serif:
        # A serif face for card titles only, to match the crest's academic
        # feel. Falls through to the sans stack wherever it is unavailable.
        candidates.extend(
            [
                "C:/Windows/Fonts/georgiab.ttf" if bold else "C:/Windows/Fonts/georgia.ttf",
                "C:/Windows/Fonts/timesbd.ttf" if bold else "C:/Windows/Fonts/times.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"
                if bold
                else "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
            ]
        )
    if bold:
        candidates.extend(
            [
                "C:/Windows/Fonts/segoeuib.ttf",
                "C:/Windows/Fonts/arialbd.ttf",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            ]
        )
    candidates.extend(
        [
            "C:/Windows/Fonts/segoeui.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        ]
    )
    for path in candidates:
        if path and Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _paste_circular_avatar(
    canvas: Image.Image, avatar_bytes: bytes | None, pos: tuple[int, int], size: int, initials: str = "?"
) -> None:
    x, y = pos
    if avatar_bytes:
        try:
            with Image.open(io.BytesIO(avatar_bytes)) as av:
                av = av.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)
                mask = Image.new("L", (size, size), 0)
                ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
                canvas.paste(av, (x, y), mask)
                draw = ImageDraw.Draw(canvas)
                draw.ellipse((x - 2, y - 2, x + size + 1, y + size + 1), outline=GOLD, width=3)
                return
        except Exception:
            pass

    draw = ImageDraw.Draw(canvas)
    draw.ellipse((x, y, x + size, y + size), fill=CARD_INNER, outline=GOLD, width=3)
    f = _load_font(max(16, size // 2), bold=True)
    draw.text((x + size // 2, y + size // 2), initials[:2].upper(), fill=GOLD_BRIGHT, font=f, anchor="mm")




def render_profile_card_sync(
    *,
    username: str,
    avatar_bytes: bytes | None,
    stats: dict[str, Any],
    achievements: list[dict[str, Any]],
    debate_messages: int = 0,
    progression_rank: str = "Newcomer",
    next_rank_name: str = "Debater",
    next_rank_count: int | None = 10_000,
    rank_progress: float = 0.0,
    font_path: str = "",
    bold_path: str = "",
) -> bytes:
    """Render a progression profile card with debate-message progress and match stats."""
    img = Image.new("RGB", (960, 560), BG_DARK)
    draw = ImageDraw.Draw(img)
    f_title = _load_font(30, bold=True, font_path=font_path, bold_path=bold_path, serif=True)
    f_sub = _load_font(18, bold=True, font_path=font_path, bold_path=bold_path)
    f_body = _load_font(16, font_path=font_path, bold_path=bold_path)
    f_sm = _load_font(13, bold=True, font_path=font_path, bold_path=bold_path)
    f_stat = _load_font(26, bold=True, font_path=font_path, bold_path=bold_path)

    _hairline_field(img)
    draw.rounded_rectangle((20, 20, 940, 540), radius=18, fill=CARD_BG, outline=BORDER_NAVY, width=2)
    draw.rounded_rectangle((21, 21, 939, 164), radius=16, fill=NAVY)
    draw.rectangle((21, 136, 939, 164), fill=NAVY)
    _gold_rule(draw, 21, 939, 165, width=3)
    _paste_crest(img, (862, 40), 86, ivory=True, opacity=0.9)
    draw.ellipse((40, 36, 164, 160), fill=LIGHT_TEXT)
    _paste_circular_avatar(img, avatar_bytes, (48, 44), 108, initials=username)
    draw.text((180, 44), username[:26], fill=LIGHT_TEXT, font=f_title)
    draw.rounded_rectangle((180, 80, 370, 111), radius=14, fill=(237, 243, 250), outline=(255, 255, 255), width=1)
    draw.text((275, 96), progression_rank.upper(), fill=NAVY, font=f_sub, anchor="mm")
    draw.text((388, 88), f"{debate_messages:,} counted debate messages", fill=LIGHT_TEXT, font=f_body)
    bx0, by0, bx1, by1 = 180, 122, 620, 144
    draw.rounded_rectangle((bx0, by0, bx1, by1), radius=8, fill=(213, 224, 237))
    fraction = max(0.0, min(1.0, rank_progress))
    fill_width = int((bx1 - bx0) * fraction)
    if fill_width:
        draw.rounded_rectangle((bx0, by0, bx0 + fill_width, by1), radius=8, fill=(104, 163, 224))
    milestone = f"Next: {next_rank_name} ({next_rank_count:,})" if next_rank_count is not None else "Highest rank"
    draw.text((638, 123), milestone[:29], fill=LIGHT_TEXT, font=f_body)

    wins = int(stats.get("wins", 0))
    losses = int(stats.get("losses", 0))
    draws = int(stats.get("draws", 0))
    total = wins + losses + draws
    win_rate = f"{round((wins / total) * 100)}%" if total else "0%"
    cur_streak = int(stats.get("current_streak", 0))
    best_streak = int(stats.get("best_streak", 0))
    fav_topic = str(stats.get("favorite_topic", "Open Topics"))[:18]
    fav_fmt = str(stats.get("favorite_format", "1v1")).upper()
    tiles = [
        ("WINS / LOSSES", f"{wins}W - {losses}L ({draws}D)", TEXT_WHITE),
        ("WIN RATE", win_rate, (35, 126, 81)),
        ("STREAK (CUR / BEST)", f"{cur_streak} / {best_streak}", NAVY),
        ("FAVORITE TOPIC", fav_topic, TEXT_WHITE),
        ("FAVORITE FORMAT", fav_fmt, TEXT_WHITE),
        ("DEBATES JOINED", str(stats.get("debates_joined", 0)), TEXT_WHITE),
    ]
    for idx, (label, value, color) in enumerate(tiles):
        col_i, row_i = idx % 3, idx // 3
        tx0, ty0 = 48 + col_i * 292, 176 + row_i * 86
        draw.rounded_rectangle((tx0, ty0, tx0 + 276, ty0 + 74), radius=12, fill=CARD_INNER, outline=BORDER_NAVY)
        draw.rectangle((tx0 + 2, ty0 + 14, tx0 + 4, ty0 + 60), fill=ACCENT_GOLD)
        draw.text((tx0 + 14, ty0 + 12), label, fill=GOLD, font=f_sm)
        draw.text((tx0 + 14, ty0 + 36), value, fill=color, font=f_stat if len(value) <= 10 else f_sub)

    draw.rounded_rectangle((48, 356, 488, 514), radius=12, fill=CARD_INNER, outline=BORDER_NAVY)
    draw.text((62, 366), f"ACHIEVEMENTS ({len(achievements)})", fill=GOLD, font=f_sm)
    if achievements:
        for idx, achievement in enumerate(achievements[:4]):
            draw.text((64, 394 + idx * 28), f"★ {achievement['title']}", fill=NAVY, font=f_body)
    else:
        draw.text((64, 410), "Join debates to unlock badges.", fill=TEXT_MUTED, font=f_body)

    draw.rounded_rectangle((508, 356, 912, 514), radius=12, fill=CARD_INNER, outline=BORDER_NAVY)
    draw.text((524, 366), "DEBATE ACTIVITY", fill=GOLD, font=f_sm)
    draw.text((524, 394), f"{debate_messages:,}", fill=NAVY, font=_load_font(34, bold=True, font_path=font_path, bold_path=bold_path))
    draw.text((524, 438), "counted debate messages", fill=TEXT_MUTED, font=f_body)
    if next_rank_count is not None:
        draw.text((524, 474), f"{max(0, next_rank_count - debate_messages):,} to {next_rank_name}", fill=TEXT_WHITE, font=f_sub)
    else:
        draw.text((524, 474), "Highest progression rank", fill=TEXT_WHITE, font=f_sub)

    _corner_brackets(draw, (32, 176, 928, 528))
    _fleuron(draw, 480, 528)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()



def render_leaderboard_card_sync(
    *,
    title: str,
    entries: list[dict[str, Any]],
    page: int,
    total_pages: int,
    font_path: str = "",
    bold_path: str = "",
) -> bytes:
    """Render a 960x680 top-10 leaderboard PNG card."""
    img = Image.new("RGB", (960, 680), BG_DARK)
    draw = ImageDraw.Draw(img)

    f_title = _load_font(26, bold=True, font_path=font_path, bold_path=bold_path)
    f_row = _load_font(18, bold=True, font_path=font_path, bold_path=bold_path)
    f_sm = _load_font(15, font_path=font_path, bold_path=bold_path)

    _hairline_field(img)
    draw.rounded_rectangle((20, 20, 940, 660), radius=18, fill=CARD_BG, outline=BORDER_NAVY, width=2)
    draw.rounded_rectangle((21, 21, 939, 82), radius=16, fill=NAVY)
    draw.rectangle((21, 58, 939, 82), fill=NAVY)
    _gold_rule(draw, 21, 939, 83, width=3)
    crest_w = _paste_crest(img, (44, 28), 48, ivory=True, opacity=0.95)
    draw.text((44 + crest_w + 16, 38), title, fill=LIGHT_TEXT, font=f_title)
    draw.text((820, 46), f"Page {page + 1}/{total_pages}", fill=LIGHT_TEXT, font=f_sm)

    for idx, entry in enumerate(entries[:10]):
        y0 = 88 + idx * 54
        # Zebra striping stays within the light palette. This previously
        # alternated to a dark navy left over from the old dark theme, which
        # made every second row dark-on-dark and effectively unreadable.
        fill = CARD_INNER if idx % 2 == 0 else CARD_BG
        draw.rounded_rectangle((42, y0, 918, y0 + 46), radius=10, fill=fill, outline=BORDER_NAVY)

        rank_num = entry["rank"]
        rank_col = GOLD_BRIGHT if rank_num <= 3 else TEXT_MUTED
        if rank_num <= 3:
            # Brass edge on the podium rows, deepening toward first place.
            shade = (ACCENT_GOLD, ACCENT_GOLD_SOFT, (196, 176, 142))[rank_num - 1]
            draw.rectangle((42, y0 + 6, 45, y0 + 40), fill=shade)
        draw.text((60, y0 + 13), f"#{rank_num}", fill=rank_col, font=f_row)
        _paste_circular_avatar(img, entry.get("avatar_bytes"), (110, y0 + 5), 36, initials=entry["name"])
        draw.text((160, y0 + 13), entry["name"][:24], fill=TEXT_WHITE, font=f_row)

        draw.text((480, y0 + 14), str(entry.get("rank_name", "Newcomer")), fill=GOLD, font=f_sm)
        draw.text((640, y0 + 13), f"{entry.get('debate_messages', 0):,} msgs", fill=GOLD_BRIGHT, font=f_row)
        draw.text(
            (780, y0 + 14),
            f"{entry['wins']}W-{entry['losses']}L-{entry['draws']}D",
            fill=TEXT_MUTED,
            font=f_sm,
        )

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_head_to_head_card_sync(
    *,
    name_a: str,
    avatar_a: bytes | None,
    rank_a: str,
    messages_a: int,
    progress_a: float,
    name_b: str,
    avatar_b: bytes | None,
    rank_b: str,
    messages_b: int,
    progress_b: float,
    h2h: dict[str, int],
    font_path: str = "",
    bold_path: str = "",
) -> bytes:
    """Render a 920x420 Head-to-Head comparison PNG card."""
    img = Image.new("RGB", (920, 420), BG_DARK)
    draw = ImageDraw.Draw(img)
    f_title = _load_font(26, bold=True, font_path=font_path, bold_path=bold_path, serif=True)
    f_big = _load_font(34, bold=True, font_path=font_path, bold_path=bold_path)
    f_sub = _load_font(17, font_path=font_path, bold_path=bold_path)

    _hairline_field(img)
    draw.rounded_rectangle((20, 20, 900, 400), radius=18, fill=CARD_BG, outline=BORDER_NAVY, width=2)
    draw.rounded_rectangle((21, 21, 899, 82), radius=16, fill=NAVY)
    draw.rectangle((21, 58, 899, 82), fill=NAVY)
    _gold_rule(draw, 21, 899, 83, width=3)
    _paste_crest(img, (36, 28), 48, ivory=True, opacity=0.95)
    _paste_crest(img, (838, 28), 48, ivory=True, opacity=0.95)
    draw.text((460, 44), "HEAD-TO-HEAD COMPARISON", fill=LIGHT_TEXT, font=f_title, anchor="mm")

    _paste_circular_avatar(img, avatar_a, (80, 90), 110, initials=name_a)
    draw.text((135, 224), name_a[:18], fill=TEXT_WHITE, font=f_title, anchor="mm")
    draw.text((135, 250), rank_a[:18], fill=NAVY, font=f_sub, anchor="mm")
    draw.text((135, 274), f"{messages_a:,} debate messages", fill=TEXT_MUTED, font=f_sub, anchor="mm")
    draw.rounded_rectangle((48, 294, 222, 306), radius=6, fill=(220, 229, 239))
    if progress_a > 0:
        draw.rounded_rectangle((48, 294, 48 + max(8, int(174 * min(1, progress_a))), 306), radius=6, fill=(83, 137, 194))

    _paste_circular_avatar(img, avatar_b, (730, 90), 110, initials=name_b)
    draw.text((785, 224), name_b[:18], fill=TEXT_WHITE, font=f_title, anchor="mm")
    draw.text((785, 250), rank_b[:18], fill=NAVY, font=f_sub, anchor="mm")
    draw.text((785, 274), f"{messages_b:,} debate messages", fill=TEXT_MUTED, font=f_sub, anchor="mm")
    draw.rounded_rectangle((698, 294, 872, 306), radius=6, fill=(220, 229, 239))
    if progress_b > 0:
        draw.rounded_rectangle((698, 294, 698 + max(8, int(174 * min(1, progress_b))), 306), radius=6, fill=(83, 137, 194))

    # Brass centre line separating the two sides, broken around the score.
    draw.line((460, 196, 460, 316), fill=ACCENT_GOLD_SOFT, width=1)
    draw.ellipse((456, 252, 464, 260), fill=ACCENT_GOLD)
    draw.text((460, 155), f"{h2h['a_wins']}  —  {h2h['b_wins']}", fill=TEXT_WHITE, font=f_big, anchor="mm")
    draw.text(
        (460, 200),
        f"Draws: {h2h['draws']}  •  Total Matches: {h2h['total']}",
        fill=TEXT_MUTED,
        font=f_sub,
        anchor="mm",
    )

    # Ratio bar
    bx0, by0, bx1, by1 = 160, 330, 760, 360
    draw.rounded_rectangle((bx0, by0, bx1, by1), radius=10, fill=CARD_INNER, outline=BORDER_NAVY)
    total = max(1, h2h["a_wins"] + h2h["b_wins"])
    if h2h["total"] > 0:
        a_w = int((bx1 - bx0) * (h2h["a_wins"] / total))
        if a_w > 0:
            draw.rounded_rectangle((bx0, by0, bx0 + max(10, a_w), by1), radius=10, fill=EMERALD)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_simple_summary_card_sync(
    *,
    title: str,
    subtitle: str,
    rows: list[tuple[str, str]],
    font_path: str = "",
    bold_path: str = "",
) -> bytes:
    """Render a clean dark-navy & gold PNG card for achievements, seasons, or standings."""
    height = max(360, 140 + len(rows) * 52)
    img = Image.new("RGB", (920, height), BG_DARK)
    draw = ImageDraw.Draw(img)

    f_title = _load_font(26, bold=True, font_path=font_path, bold_path=bold_path)
    f_sub = _load_font(16, font_path=font_path, bold_path=bold_path)
    f_row = _load_font(17, bold=True, font_path=font_path, bold_path=bold_path)

    _hairline_field(img)
    draw.rounded_rectangle((20, 20, 900, height - 20), radius=18, fill=CARD_BG, outline=BORDER_NAVY, width=2)
    draw.rounded_rectangle((21, 21, 899, 104), radius=16, fill=NAVY)
    draw.rectangle((21, 78, 899, 104), fill=NAVY)
    _gold_rule(draw, 21, 899, 105, width=3)
    _paste_crest(img, (824, 26), 60, ivory=True, opacity=0.9)
    draw.text((46, 40), title, fill=LIGHT_TEXT, font=f_title)
    draw.text((46, 74), subtitle, fill=(220, 231, 243), font=f_sub)

    for idx, (left, right) in enumerate(rows[:10]):
        y0 = 116 + idx * 50
        draw.rounded_rectangle((42, y0, 878, y0 + 42), radius=10, fill=CARD_INNER, outline=BORDER_NAVY)
        draw.text((60, y0 + 12), left[:45], fill=TEXT_WHITE, font=f_row)
        draw.text((860, y0 + 12), right[:40], fill=GOLD_BRIGHT, font=f_sub, anchor="ra")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def render_in_thread(fn, **kwargs) -> bytes:
    return await asyncio.to_thread(fn, **kwargs)
