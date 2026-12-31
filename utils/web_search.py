"""Keyless web and news search with readable-article extraction.

No API key and no paid quota: results come from Google News RSS (best for
recency) and DuckDuckGo's HTML endpoint (best for general/evergreen queries),
merged and de-duplicated. Article bodies are extracted with trafilatura.

The network layer and the parsers are deliberately separate so the parsers can
be unit-tested against fixtures without touching the network.
"""

from __future__ import annotations

import asyncio
import logging
import re
import ssl
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterable
from xml.etree import ElementTree

import aiohttp
import trafilatura

log = logging.getLogger("debate_bot.web_search")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0 Safari/537.36 DebateBot/2.0"
)

NEWS_RSS_ENDPOINT = "https://news.google.com/rss/search"
DDG_HTML_ENDPOINT = "https://html.duckduckgo.com/html/"

_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=12)
_ARTICLE_TIMEOUT = aiohttp.ClientTimeout(total=10)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

# DuckDuckGo wraps outbound links as /l/?uddg=<percent-encoded-url>
_DDG_RESULT_RE = re.compile(
    r'<a[^>]+class="[^"]*result__a[^"]*"[^>]+href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_DDG_SNIPPET_RE = re.compile(
    r'<a[^>]+class="[^"]*result__snippet[^"]*"[^>]*>(?P<snippet>.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
# Hosts that proxy other publishers, so their host name is not the real outlet.
_AGGREGATOR_HOSTS = frozenset(
    {"news.google.com", "news.yahoo.com", "flipboard.com", "msn.com", "www.msn.com"}
)

_DDG_LITE_ROW_RE = re.compile(
    r'<a[^>]+class="result-link"[^>]+href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)


@dataclass(slots=True)
class SearchResult:
    """One search hit, before any article body has been fetched."""

    title: str
    url: str
    snippet: str = ""
    source: str = ""
    published: str = ""
    origin: str = "web"

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
            "source": self.source,
            "published": self.published,
            "origin": self.origin,
        }

    @property
    def outlet_key(self) -> str:
        """Key used to keep one article per publisher.

        Google News links all live on news.google.com, so the host is useless for
        news hits; the feed's <source> name identifies the real publisher.
        """
        host = _domain(self.url)
        if self.origin == "news" or host in _AGGREGATOR_HOSTS:
            return (self.source or host).casefold()
        return host


@dataclass(slots=True)
class SearchPayload:
    """What a search returns, cached verbatim in SQLite."""

    is_live: bool
    retrieved_date: str
    articles: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "is_live": self.is_live,
            "retrieved_date": self.retrieved_date,
            "articles": self.articles,
            "note": self.note,
        }


def _clean_text(raw: str | None) -> str:
    """Strip tags/entities and collapse whitespace.

    Feeds are frequently double-escaped (``&amp;ndash;``), so unescape twice and
    strip tags on both passes in case the second pass reveals markup.
    """
    if not raw:
        return ""
    import html as html_mod

    text = raw
    for _ in range(2):
        text = _TAG_RE.sub(" ", text)
        text = html_mod.unescape(text)
    text = _TAG_RE.sub(" ", text)
    return _WS_RE.sub(" ", text).strip()


def _normalise_url(url: str) -> str:
    """Unwrap DuckDuckGo redirect links and drop tracking parameters.

    An address that is not one, such as "http://[link]", comes back empty.
    """
    if not url:
        return ""
    # href attributes arrive HTML-escaped ("a=1&amp;b=2"); without unescaping,
    # the whole query string parses as a single parameter and nothing is stripped.
    import html as html_mod

    url = html_mod.unescape(url.strip())
    if url.startswith("//"):
        url = "https:" + url
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
            target = urllib.parse.parse_qs(parsed.query).get("uddg", [""])[0]
            if target:
                parsed = urllib.parse.urlsplit(target)
    except ValueError:
        return ""
    if parsed.query:
        kept = [
            (k, v)
            for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
            if not k.lower().startswith(
                ("utm_", "fbclid", "gclid", "ref", "at_")
            )
        ]
        parsed = parsed._replace(query=urllib.parse.urlencode(kept))
    return urllib.parse.urlunsplit(parsed)


def _domain(url: str) -> str:
    host = urllib.parse.urlsplit(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def _format_published(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        return parsedate_to_datetime(raw).astimezone(timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""


def parse_news_rss(xml_text: str, *, limit: int = 8) -> list[SearchResult]:
    """Parse a Google News RSS document into search results."""
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        log.debug("News RSS payload was not valid XML")
        return []

    results: list[SearchResult] = []
    for item in root.iter("item"):
        link = _normalise_url((item.findtext("link") or "").strip())
        title = _clean_text(item.findtext("title"))
        if not link or not title:
            continue
        source_el = item.find("source")
        source = _clean_text(source_el.text if source_el is not None else "") or _domain(link)
        # Google News descriptions are an HTML list of related headlines.
        results.append(
            SearchResult(
                title=title,
                url=link,
                snippet=_clean_text(item.findtext("description"))[:400],
                source=source,
                published=_format_published(item.findtext("pubDate")),
                origin="news",
            )
        )
        if len(results) >= limit:
            break
    return results


def parse_ddg_html(html_text: str, *, limit: int = 8) -> list[SearchResult]:
    """Parse DuckDuckGo's HTML or Lite results page into search results."""
    snippets = [_clean_text(m.group("snippet")) for m in _DDG_SNIPPET_RE.finditer(html_text)]
    matches = list(_DDG_RESULT_RE.finditer(html_text)) or list(
        _DDG_LITE_ROW_RE.finditer(html_text)
    )

    results: list[SearchResult] = []
    for index, match in enumerate(matches):
        url = _normalise_url(match.group("href"))
        title = _clean_text(match.group("title"))
        if not url or not title or not url.startswith("http"):
            continue
        results.append(
            SearchResult(
                title=title,
                url=url,
                snippet=snippets[index][:400] if index < len(snippets) else "",
                source=_domain(url),
                origin="web",
            )
        )
        if len(results) >= limit:
            break
    return results


def dedupe_results(groups: Iterable[Iterable[SearchResult]], *, limit: int) -> list[SearchResult]:
    """Interleave provider results, keeping the first hit per URL and per domain."""
    buckets = [list(g) for g in groups]
    seen_urls: set[str] = set()
    seen_domains: set[str] = set()
    merged: list[SearchResult] = []

    for position in range(max((len(b) for b in buckets), default=0)):
        for bucket in buckets:
            if position >= len(bucket):
                continue
            item = bucket[position]
            key = item.url.rstrip("/").lower()
            outlet = item.outlet_key
            if not key or key in seen_urls:
                continue
            # One article per outlet keeps a single publisher from filling the list.
            if outlet and outlet in seen_domains:
                continue
            seen_urls.add(key)
            if outlet:
                seen_domains.add(outlet)
            merged.append(item)
            if len(merged) >= limit:
                return merged
    return merged


async def _get_text(
    session: aiohttp.ClientSession, url: str, *, params: dict[str, str] | None = None
) -> str:
    try:
        async with session.get(
            url,
            params=params,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
            timeout=_REQUEST_TIMEOUT,
            allow_redirects=True,
        ) as resp:
            if resp.status != 200:
                log.debug("Search endpoint %s returned HTTP %s", url, resp.status)
                return ""
            return await resp.text(errors="ignore")
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        log.debug("Search endpoint %s failed: %s", url, exc)
        return ""


async def search_news(
    session: aiohttp.ClientSession, query: str, *, limit: int = 8
) -> list[SearchResult]:
    """Recent news for a query, via Google News RSS (no key required)."""
    xml_text = await _get_text(
        session,
        NEWS_RSS_ENDPOINT,
        params={"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"},
    )
    return parse_news_rss(xml_text, limit=limit) if xml_text else []


async def search_general(
    session: aiohttp.ClientSession, query: str, *, limit: int = 8
) -> list[SearchResult]:
    """General web results, via DuckDuckGo's HTML endpoint (no key required)."""
    html_text = await _get_text(session, DDG_HTML_ENDPOINT, params={"q": query, "kl": "us-en"})
    return parse_ddg_html(html_text, limit=limit) if html_text else []


async def fetch_article_text(
    session: aiohttp.ClientSession, url: str, *, max_chars: int = 2200
) -> tuple[str, str]:
    """Download a page and extract its body.

    Returns ``(body, final_url)``; the final URL matters because Google News
    links are redirects and readers should be sent to the publisher.
    """
    if not url:
        return "", url
    try:
        async with session.get(
            url,
            headers={"User-Agent": USER_AGENT},
            timeout=_ARTICLE_TIMEOUT,
            allow_redirects=True,
        ) as resp:
            final_url = str(resp.url) or url
            if resp.status != 200:
                return "", final_url
            ctype = resp.headers.get("Content-Type", "")
            if "html" not in ctype and "xml" not in ctype and ctype:
                return "", final_url
            html_text = await resp.text(errors="ignore")
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return "", url
    except Exception:  # pragma: no cover - defensive
        log.debug("Unexpected error fetching %s", url, exc_info=True)
        return "", url

    try:
        extracted = await asyncio.to_thread(
            trafilatura.extract,
            html_text,
            include_comments=False,
            include_tables=False,
            favor_precision=True,
        )
    except Exception:  # pragma: no cover - trafilatura can raise on odd input
        return "", final_url
    return (extracted or "")[:max_chars], final_url


async def run_search(
    query: str,
    *,
    limit: int = 5,
    prefer_news: bool = True,
    extract_articles: int = 3,
) -> SearchPayload:
    """Search the live web and return cache-ready article records.

    prefer_news biases toward Google News (current events); otherwise DuckDuckGo
    leads, which suits evergreen/background questions.
    """
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    query = (query or "").strip()
    if not query:
        return SearchPayload(False, today, [], "Empty search query.")

    connector = aiohttp.TCPConnector(ssl=ssl.create_default_context(), limit=8)
    try:
        async with aiohttp.ClientSession(connector=connector) as session:
            news, general = await asyncio.gather(
                search_news(session, query, limit=limit + 3),
                search_general(session, query, limit=limit + 3),
                return_exceptions=True,
            )
            news_list = news if isinstance(news, list) else []
            general_list = general if isinstance(general, list) else []
            order = (news_list, general_list) if prefer_news else (general_list, news_list)
            merged = dedupe_results(order, limit=limit)

            if not merged:
                return SearchPayload(
                    False, today, [], "No web results were available for this query."
                )

            to_extract = merged[: max(0, extract_articles)]
            bodies = await asyncio.gather(
                *(fetch_article_text(session, item.url) for item in to_extract),
                return_exceptions=True,
            )
            for item, outcome in zip(to_extract, bodies):
                if not isinstance(outcome, tuple):
                    continue
                body, final_url = outcome
                if body and len(body) > len(item.snippet):
                    item.snippet = body
                if final_url and _domain(final_url) not in _AGGREGATOR_HOSTS:
                    item.url = _normalise_url(final_url)
                    if item.origin == "news" and not item.source:
                        item.source = _domain(item.url)

            articles = [item.as_dict() for item in merged]
            return SearchPayload(True, today, articles, "Live web search")
    except Exception as exc:  # pragma: no cover - network/DNS level failures
        log.warning("Web search failed for %r: %s", query, exc)
        return SearchPayload(False, today, [], f"Web search unavailable: {exc}")
