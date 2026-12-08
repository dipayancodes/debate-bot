"""Modern dark-navy & gold PNG image card generator using Pillow with avatar caching."""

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

# Palette: Dark Navy + Gold accents
BG_DARK = (11, 19, 43)       # #0B132B
CARD_BG = (20, 33, 61)       # #14213D
CARD_INNER = (28, 45, 82)    # #1C2D52
BORDER_NAVY = (44, 68, 118)
GOLD = (212, 175, 55)        # #D4AF37
GOLD_BRIGHT = (244, 208, 63)
TEXT_WHITE = (241, 245, 249)
TEXT_MUTED = (148, 163, 184)
EMERALD = (46, 204, 113)
CRIMSON = (231, 76, 60)

RANK_TIERS: tuple[tuple[str, int, int], ...] = (
    ("Newcomer", 0, 950),
    ("Debater", 950, 1100),
    ("Advocate", 1100, 1250),
    ("Orator", 1250, 1400),
    ("Rhetorician", 1400, 1550),
    ("Strategist", 1550, 1700),
    ("Veteran", 1700, 1900),
    ("Grandmaster", 1900, 2400),
)


def get_rank_tier(elo: int) -> tuple[str, int, int]:
    """Return (rank_title, floor_elo, next_elo) for an ELO rating."""
    for name, floor, ceil in RANK_TIERS:
        if elo < ceil:
            return name, floor, ceil
    return "Grandmaster", 1900, 2400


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


def _load_font(size: int, *, bold: bool = False, font_path: str = "", bold_path: str = "") -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = []
    if bold and bold_path:
        candidates.append(bold_path)
    if font_path:
        candidates.append(font_path)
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


def _draw_rating_chart(
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    history: list[int],
    font_sm: ImageFont.ImageFont,
) -> None:
    x0, y0, x1, y1 = box
    draw.rounded_rectangle(box, radius=12, fill=CARD_INNER, outline=BORDER_NAVY, width=1)
    draw.text((x0 + 14, y0 + 10), "RATING HISTORY", fill=GOLD, font=font_sm)

    pts = history if len(history) >= 2 else [history[0] if history else 1000, history[0] if history else 1000]
    lo = min(pts) - 20
    hi = max(pts) + 20
    span = max(1, hi - lo)

    gx0, gy0, gx1, gy1 = x0 + 18, y0 + 36, x1 - 18, y1 - 18
    # Baseline grid
    for frac in (0.0, 0.5, 1.0):
        gy = int(gy0 + frac * (gy1 - gy0))
        draw.line((gx0, gy, gx1, gy), fill=(40, 60, 100), width=1)

    coords: list[tuple[int, int]] = []
    step_x = (gx1 - gx0) / max(1, len(pts) - 1)
    for idx, val in enumerate(pts):
        px = int(gx0 + idx * step_x)
        py = int(gy1 - ((val - lo) / span) * (gy1 - gy0))
        coords.append((px, py))

    if len(coords) >= 2:
        draw.line(coords, fill=GOLD_BRIGHT, width=3)
    for px, py in coords:
        draw.ellipse((px - 3, py - 3, px + 3, py + 3), fill=TEXT_WHITE, outline=GOLD)


def render_profile_card_sync(
    *,
    username: str,
    avatar_bytes: bytes | None,
    stats: dict[str, Any],
    rating_history: list[int],
    achievements: list[dict[str, Any]],
    font_path: str = "",
    bold_path: str = "",
) -> bytes:
    """Render a 960x560 dark-navy & gold debater profile card as PNG bytes."""
    img = Image.new("RGB", (960, 560), BG_DARK)
    draw = ImageDraw.Draw(img)

    f_title = _load_font(30, bold=True, font_path=font_path, bold_path=bold_path)
    f_sub = _load_font(18, bold=True, font_path=font_path, bold_path=bold_path)
    f_body = _load_font(16, font_path=font_path, bold_path=bold_path)
    f_sm = _load_font(13, bold=True, font_path=font_path, bold_path=bold_path)
    f_stat = _load_font(26, bold=True, font_path=font_path, bold_path=bold_path)

    # Outer frame
    draw.rounded_rectangle((20, 20, 940, 540), radius=18, fill=CARD_BG, outline=GOLD, width=2)

    elo = int(stats.get("elo", 1000))
    rank_name, floor_elo, next_elo = get_rank_tier(elo)
    provisional = int(stats.get("provisional_matches", 0)) < 5
    rank_label = f"{rank_name} (Provisional)" if provisional else rank_name

    # Header: Avatar + Name + Rank + Progress bar
    _paste_circular_avatar(img, avatar_bytes, (48, 44), 108, initials=username)
    draw.text((180, 48), username[:26], fill=TEXT_WHITE, font=f_title)
    draw.text((180, 88), f"RANK: {rank_label.upper()}  •  {elo} ELO", fill=GOLD_BRIGHT, font=f_sub)

    # Progress bar toward next rank
    bar_x0, bar_y0, bar_x1, bar_y1 = 180, 122, 620, 144
    draw.rounded_rectangle((bar_x0, bar_y0, bar_x1, bar_y1), radius=8, fill=CARD_INNER, outline=BORDER_NAVY)
    progress = max(0.0, min(1.0, (elo - floor_elo) / max(1, next_elo - floor_elo)))
    fill_w = max(12, int((bar_x1 - bar_x0) * progress))
    draw.rounded_rectangle((bar_x0, bar_y0, bar_x0 + fill_w, bar_y1), radius=8, fill=GOLD)
    draw.text((635, 123), f"Next: {next_elo} ELO", fill=TEXT_MUTED, font=f_body)

    # Stats Grid (6 tiles)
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
        ("WIN RATE", win_rate, EMERALD),
        ("STREAK (CUR / BEST)", f"{cur_streak} / {best_streak}", GOLD_BRIGHT),
        ("FAVORITE TOPIC", fav_topic, TEXT_WHITE),
        ("FAVORITE FORMAT", fav_fmt, TEXT_WHITE),
        ("DEBATES JOINED", str(stats.get("debates_joined", 0)), TEXT_WHITE),
    ]
    for idx, (label, val, col) in enumerate(tiles):
        col_i = idx % 3
        row_i = idx // 3
        tx0 = 48 + col_i * 292
        ty0 = 176 + row_i * 86
        draw.rounded_rectangle((tx0, ty0, tx0 + 276, ty0 + 74), radius=12, fill=CARD_INNER, outline=BORDER_NAVY)
        draw.text((tx0 + 14, ty0 + 12), label, fill=GOLD, font=f_sm)
        draw.text((tx0 + 14, ty0 + 36), val, fill=col, font=f_stat if len(val) <= 10 else f_sub)

    # Bottom Left: Achievements
    draw.rounded_rectangle((48, 356, 488, 514), radius=12, fill=CARD_INNER, outline=BORDER_NAVY)
    draw.text((62, 366), f"ACHIEVEMENTS ({len(achievements)})", fill=GOLD, font=f_sm)
    if achievements:
        for i, ach in enumerate(achievements[:4]):
            ay = 394 + i * 28
            draw.text((64, ay), f"★ {ach['title']}", fill=GOLD_BRIGHT, font=f_body)
    else:
        draw.text((64, 410), "Win or join debates to unlock badges!", fill=TEXT_MUTED, font=f_body)

    # Bottom Right: Rating Chart
    _draw_rating_chart(draw, (508, 356, 912, 514), rating_history, f_sm)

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

    draw.rounded_rectangle((20, 20, 940, 660), radius=18, fill=CARD_BG, outline=GOLD, width=2)
    draw.text((46, 38), title, fill=GOLD_BRIGHT, font=f_title)
    draw.text((820, 46), f"Page {page + 1}/{total_pages}", fill=TEXT_MUTED, font=f_sm)

    for idx, entry in enumerate(entries[:10]):
        y0 = 88 + idx * 54
        fill = CARD_INNER if idx % 2 == 0 else (24, 38, 70)
        draw.rounded_rectangle((42, y0, 918, y0 + 46), radius=10, fill=fill, outline=BORDER_NAVY)

        rank_num = entry["rank"]
        rank_col = GOLD_BRIGHT if rank_num <= 3 else TEXT_MUTED
        draw.text((60, y0 + 13), f"#{rank_num}", fill=rank_col, font=f_row)
        _paste_circular_avatar(img, entry.get("avatar_bytes"), (110, y0 + 5), 36, initials=entry["name"])
        draw.text((160, y0 + 13), entry["name"][:24], fill=TEXT_WHITE, font=f_row)

        tier, _, _ = get_rank_tier(entry["elo"])
        draw.text((480, y0 + 14), tier, fill=GOLD, font=f_sm)
        draw.text((640, y0 + 13), f"{entry['elo']} ELO", fill=GOLD_BRIGHT, font=f_row)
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
    elo_a: int,
    name_b: str,
    avatar_b: bytes | None,
    elo_b: int,
    h2h: dict[str, int],
    font_path: str = "",
    bold_path: str = "",
) -> bytes:
    """Render a 920x420 Head-to-Head comparison PNG card."""
    img = Image.new("RGB", (920, 420), BG_DARK)
    draw = ImageDraw.Draw(img)
    f_title = _load_font(26, bold=True, font_path=font_path, bold_path=bold_path)
    f_big = _load_font(34, bold=True, font_path=font_path, bold_path=bold_path)
    f_sub = _load_font(17, font_path=font_path, bold_path=bold_path)

    draw.rounded_rectangle((20, 20, 900, 400), radius=18, fill=CARD_BG, outline=GOLD, width=2)
    draw.text((460, 44), "HEAD-TO-HEAD COMPARISON", fill=GOLD_BRIGHT, font=f_title, anchor="mm")

    _paste_circular_avatar(img, avatar_a, (80, 90), 110, initials=name_a)
    draw.text((135, 224), name_a[:18], fill=TEXT_WHITE, font=f_title, anchor="mm")
    draw.text((135, 256), f"{elo_a} ELO", fill=GOLD, font=f_sub, anchor="mm")

    _paste_circular_avatar(img, avatar_b, (730, 90), 110, initials=name_b)
    draw.text((785, 224), name_b[:18], fill=TEXT_WHITE, font=f_title, anchor="mm")
    draw.text((785, 256), f"{elo_b} ELO", fill=GOLD, font=f_sub, anchor="mm")

    draw.text((460, 155), f"{h2h['a_wins']}  —  {h2h['b_wins']}", fill=TEXT_WHITE, font=f_big, anchor="mm")
    draw.text(
        (460, 200),
        f"Draws: {h2h['draws']}  •  Total Matches: {h2h['total']}",
        fill=TEXT_MUTED,
        font=f_sub,
        anchor="mm",
    )

    # Ratio bar
    bx0, by0, bx1, by1 = 160, 315, 760, 345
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

    draw.rounded_rectangle((20, 20, 900, height - 20), radius=18, fill=CARD_BG, outline=GOLD, width=2)
    draw.text((46, 40), title, fill=GOLD_BRIGHT, font=f_title)
    draw.text((46, 74), subtitle, fill=TEXT_MUTED, font=f_sub)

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
