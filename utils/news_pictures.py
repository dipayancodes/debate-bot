"""The picture of a news story, for its post in a debate forum.

An outlet names one picture per article for link previews. It is looked up on
the page that is linked first, and when that page has none, on the pages of the
other outlets that tell the same story.

Whatever arrives is opened, checked and saved again as a plain JPEG. A logo, a
tracking pixel or something that only claims to be a picture never gets posted,
and a story without a picture is simply posted without one.
"""

from __future__ import annotations

import asyncio
import html
import io
import ipaddress
import logging
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import aiohttp
from PIL import Image, ImageOps

from utils.news_feeds import NewsStory, news_session
from utils.news_sources import source_name
from utils.web_search import USER_AGENT

log = logging.getLogger(__name__)

PAGE_BYTES = 600_000  # the picture is named at the top of a page
PICTURE_BYTES = 8 * 1024 * 1024
MOST_PIXELS = 50_000_000
WIDEST = 1280
NARROWEST, LOWEST = 200, 110

AT_ONCE = 12
SECONDS_PER_STORY = 25
_TIMEOUT = aiohttp.ClientTimeout(total=10)

_META = re.compile(r"<meta\s[^>]*>", re.IGNORECASE)
_ATTRIBUTE = re.compile(r"""([a-zA-Z:_-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
_NAMES = ("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src")
# What a site shows for articles without a picture of their own.
_STAND_IN = re.compile(r"(?:^|[-_.])(?:logos?|placeholder|default|fallback|blank)(?:[-_.]|$)|\.svg$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Picture:
    data: bytes  # a JPEG
    outlet: str


def picture_in_page(page: str, address: str) -> str:
    """The picture an article names for link previews."""
    named: dict[str, str] = {}
    for tag in _META.findall(page):
        found = {key.casefold(): html.unescape(a or b or c).strip() for key, a, b, c in _ATTRIBUTE.findall(tag)}
        name = (found.get("property") or found.get("name") or "").casefold()
        if name in _NAMES and found.get("content"):
            named.setdefault(name, urljoin(address, found["content"]))
    return next((named[name] for name in _NAMES if name in named and is_usable(named[name])), "")


def is_usable(address: str) -> bool:
    """A picture on a public site that does not look like the site's logo."""
    try:
        parts = urlsplit(address)
        host = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or "." not in host or host.endswith((".local", ".internal")):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return not _STAND_IN.search(parts.path.rpartition("/")[2])


async def _read(session: aiohttp.ClientSession, address: str, limit: int) -> tuple[bytes, str]:
    """At most ``limit`` bytes from an address, and where it led to. Nothing if that fails."""
    try:
        async with session.get(
            address, headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
            timeout=_TIMEOUT, allow_redirects=True,
        ) as response:
            if response.status != 200:
                return b"", address
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                data += chunk
                if len(data) >= limit:
                    break
            return bytes(data[:limit]), str(response.url)
    except (aiohttp.ClientError, asyncio.TimeoutError, UnicodeError, ValueError) as exc:
        log.debug("Could not read %s: %s", address, exc)
        return b"", address


def as_jpeg(data: bytes) -> bytes | None:
    """The picture in a size and format that every phone shows, or nothing if it is not fit to post."""
    try:
        with Image.open(io.BytesIO(data)) as opened:
            if opened.width * opened.height > MOST_PIXELS:
                return None
            picture = ImageOps.exif_transpose(opened)
            if picture.width < NARROWEST or picture.height < LOWEST or not 0.4 <= picture.width / picture.height <= 3.5:
                return None
            picture.thumbnail((WIDEST, WIDEST))
            if picture.mode != "RGB":
                layer = picture.convert("RGBA")
                picture = Image.new("RGB", layer.size, "white")
                picture.paste(layer, mask=layer.getchannel("A"))
            saved = io.BytesIO()
            picture.save(saved, "JPEG", quality=85, optimize=True)
            return saved.getvalue()
    except Exception as exc:  # Pillow has a different error for every way a file can be broken
        log.debug("Not a usable picture: %s", exc)
        return None


async def find_picture(session: aiohttp.ClientSession, story: NewsStory, used: set[str]) -> Picture | None:
    """The first usable picture among the articles that are linked under a story.

    ``used`` holds the pictures of the other stories: the same one twice is
    something the site shows everywhere.
    """
    for page in (story.url, *story.extra_urls):
        text, address = await _read(session, page, PAGE_BYTES)
        candidates = [picture_in_page(text.decode("utf-8", "ignore"), address)]
        if page == story.url and is_usable(story.picture):
            candidates.append(story.picture)  # from the feed, for sites that do not let a bot open their pages
        for candidate in candidates:
            if not candidate or candidate in used:
                continue
            used.add(candidate)
            data, _address = await _read(session, candidate, PICTURE_BYTES)
            ready = await asyncio.to_thread(as_jpeg, data) if data else None
            if ready is not None:
                return Picture(ready, source_name(page))
    return None


async def find_pictures(stories: list[NewsStory]) -> list[Picture | None]:
    """A picture for each story, in the same order, or None where there is none."""
    used: set[str] = set()
    turns = asyncio.Semaphore(AT_ONCE)

    async with news_session() as session:

        async def one(story: NewsStory) -> Picture | None:
            async with turns:
                try:
                    return await asyncio.wait_for(find_picture(session, story, used), SECONDS_PER_STORY)
                except asyncio.TimeoutError:
                    return None

        return list(await asyncio.gather(*(one(story) for story in stories)))
