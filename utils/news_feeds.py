"""News collection for the daily digest.

Separate from :mod:`utils.web_search` on purpose: that module backs the debate
topic generator and is used by live commands, so the news digest gets its own
fetch layer rather than widening a path other features depend on.

Two source shapes are handled, because the best outlets do not all publish
feeds any more:

* **BBC** publishes real section feeds, and its ``<description>`` is a genuine
  one-line summary. Those sections map almost one-to-one onto the server's
  debate forums, which makes BBC the natural primary source.
* **CNN, AP and Reuters** have no working public feed -- CNN's stopped in April
  2023, Reuters' in June 2020, and AP's own feed is closed. They are reached
  through a Google News search feed restricted with ``site:``, which is the
  standard workaround. Google News descriptions are an HTML list of related
  headlines rather than a summary, so those stories need their body fetched.

Every network call is wrapped so that one dead feed degrades to fewer stories
rather than failing the run.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree

import aiohttp

from utils.web_search import (
    USER_AGENT,
    _clean_text,
    _domain,
    _normalise_url,
    fetch_article_text,
)

log = logging.getLogger(__name__)

GOOGLE_NEWS_RSS = "https://news.google.com/rss/search"
_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=20)

# BBC section feeds. Verified against the published BBC feed list; if one ever
# moves, the collector logs it and carries on with the remaining sources.
BBC_FEEDS: dict[str, str] = {
    "top": "https://feeds.bbci.co.uk/news/rss.xml",
    "world": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "uk": "https://feeds.bbci.co.uk/news/uk/rss.xml",
    "politics": "https://feeds.bbci.co.uk/news/politics/rss.xml",
    "business": "https://feeds.bbci.co.uk/news/business/rss.xml",
    "health": "https://feeds.bbci.co.uk/news/health/rss.xml",
    "education": "https://feeds.bbci.co.uk/news/education/rss.xml",
    "science": "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml",
    "technology": "https://feeds.bbci.co.uk/news/technology/rss.xml",
    "entertainment": "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml",
    "sport": "https://feeds.bbci.co.uk/sport/rss.xml",
}


@dataclass(slots=True)
class NewsStory:
    """One story, before and after the AI rewrite."""

    title: str
    url: str
    source: str
    summary: str = ""
    published_at: datetime | None = None
    body: str = ""
    rewritten: str = ""
    extra_urls: list[str] = field(default_factory=list)

    @property
    def age_hours(self) -> float:
        if self.published_at is None:
            return 999.0
        delta = datetime.now(timezone.utc) - self.published_at
        return max(0.0, delta.total_seconds() / 3600.0)

    @property
    def best_text(self) -> str:
        """What the model should rewrite, best available first."""
        return self.rewritten or self.body or self.summary


@dataclass(slots=True)
class TopicSpec:
    """How one debate topic is sourced."""

    key: str
    heading: str
    bbc_sections: tuple[str, ...] = ()
    # Terms used for the CNN query and, when a topic has no BBC section, for the
    # wider search that backs it.
    query: str = ""
    # Topics with no section feed anywhere need the general web, and are the
    # ones most likely to be empty on a given day.
    wide_only: bool = False
    # Words that must appear in a headline for it to count towards this topic,
    # used where a section feed is broader than the topic.
    must_match: tuple[str, ...] = ()


# The server's fifteen debate forums, in forum order. Dynamic ordering at post
# time decides what actually leads the digest.
TOPICS: tuple[TopicSpec, ...] = (
    TopicSpec("politics", "POLITICS AND GOVERNMENT", ("politics", "uk"),
              "politics government election parliament"),
    TopicSpec("law", "LAW AND JUSTICE", (),
              "court ruling trial verdict lawsuit supreme court"),
    TopicSpec("economics", "ECONOMICS AND BUSINESS", ("business",),
              "economy business markets inflation trade"),
    TopicSpec("philosophy", "PHILOSOPHY AND ETHICS", (),
              "ethics moral debate bioethics ethical questions", wide_only=True),
    TopicSpec("religion", "RELIGION AND BELIEF", (),
              "religion faith church mosque temple religious freedom", wide_only=True),
    TopicSpec("science", "SCIENCE AND TECHNOLOGY", ("science", "technology"),
              "science research discovery study"),
    TopicSpec("ai", "ARTIFICIAL INTELLIGENCE", ("technology",),
              "artificial intelligence AI model chatbot",
              must_match=("ai", "artificial intelligence", "chatbot", "openai",
                          "anthropic", "machine learning", "algorithm")),
    TopicSpec("environment", "ENVIRONMENT AND CLIMATE", ("science",),
              "climate environment emissions wildlife pollution",
              must_match=("climate", "environment", "emission", "wildlife",
                          "pollution", "flood", "drought", "wildfire", "species",
                          "conservation", "weather", "earthquake")),
    TopicSpec("health", "HEALTH AND MEDICINE", ("health",),
              "health medicine disease hospital vaccine"),
    TopicSpec("history", "HISTORY", (),
              "archaeology historical discovery declassified ancient excavation",
              wide_only=True),
    TopicSpec("education", "EDUCATION", ("education",),
              "education school university students teachers"),
    TopicSpec("international", "INTERNATIONAL RELATIONS", ("world",),
              "diplomacy united nations treaty foreign policy summit"),
    TopicSpec("society", "SOCIETY AND CULTURE", (),
              "society culture social issues inequality community", wide_only=True),
    TopicSpec("sports", "SPORTS", ("sport",), "sport match tournament championship"),
    TopicSpec("entertainment", "ENTERTAINMENT AND MEDIA", ("entertainment",),
              "film music television media streaming"),
)

TOPICS_BY_KEY = {spec.key: spec for spec in TOPICS}


# ---------------------------------------------------------------------------
# Parsing -- pure, so it can be tested against fixtures without a network
# ---------------------------------------------------------------------------

def _parse_pubdate(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


# Google News appends " - Publisher" to every headline.
_GNEWS_SUFFIX = re.compile(r"\s+-\s+[^-]{2,40}$")


def parse_feed(xml_text: str, *, default_source: str = "", limit: int = 25,
               strip_suffix: bool = False) -> list[NewsStory]:
    """Parse an RSS 2.0 document into stories.

    Works for BBC's own feeds and for Google News search feeds alike; the two
    differ only in whether the title carries a publisher suffix and whether the
    description is worth keeping.
    """
    if not xml_text:
        return []
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        log.debug("Feed payload was not valid XML")
        return []

    stories: list[NewsStory] = []
    for item in root.iter("item"):
        url = _normalise_url((item.findtext("link") or "").strip())
        title = _clean_text(item.findtext("title"))
        if not url or not title:
            continue
        if strip_suffix:
            title = _GNEWS_SUFFIX.sub("", title).strip() or title
        source_el = item.find("source")
        source = (
            _clean_text(source_el.text if source_el is not None else "")
            or default_source
            or _domain(url)
        )
        summary = _clean_text(item.findtext("description"))
        # Google News descriptions are a list of related headlines wrapped in
        # HTML, never a summary of the story, so they are discarded.
        if strip_suffix or "<" in (item.findtext("description") or ""):
            summary = ""
        stories.append(
            NewsStory(
                title=title,
                url=url,
                source=source,
                summary=summary[:400],
                published_at=_parse_pubdate(item.findtext("pubDate")),
            )
        )
        if len(stories) >= limit:
            break
    return stories


def _title_key(title: str) -> str:
    """Loose key for spotting the same story reported twice."""
    words = re.findall(r"[a-z0-9]+", title.casefold())
    meaningful = [w for w in words if len(w) > 3]
    return " ".join(sorted(meaningful[:6]))


def dedupe_stories(groups: list[list[NewsStory]]) -> list[NewsStory]:
    """Merge source lists, keeping the first telling of each story.

    When two outlets carry the same story the second one's link is kept as an
    extra source rather than thrown away, so the digest can cite both.
    """
    seen_urls: set[str] = set()
    seen_titles: dict[str, NewsStory] = {}
    merged: list[NewsStory] = []
    for group in groups:
        for story in group:
            if story.url in seen_urls:
                continue
            key = _title_key(story.title)
            if key and key in seen_titles:
                existing = seen_titles[key]
                if story.url not in existing.extra_urls and len(existing.extra_urls) < 2:
                    existing.extra_urls.append(story.url)
                seen_urls.add(story.url)
                continue
            seen_urls.add(story.url)
            if key:
                seen_titles[key] = story
            merged.append(story)
    return merged


def filter_fresh(stories: list[NewsStory], *, max_age_hours: int = 24,
                 allow_undated: bool = False) -> list[NewsStory]:
    """Keep only stories published inside the window.

    Undated stories are dropped by default: a feed that omits pubDate would
    otherwise let the same evergreen page reappear every morning.
    """
    fresh = []
    for story in stories:
        if story.published_at is None:
            if allow_undated:
                fresh.append(story)
            continue
        if story.age_hours <= max_age_hours:
            fresh.append(story)
    fresh.sort(key=lambda s: s.published_at or datetime.min.replace(tzinfo=timezone.utc),
               reverse=True)
    return fresh


def matches_topic(story: NewsStory, spec: TopicSpec) -> bool:
    """Whether a story from a broad section belongs to a narrower topic."""
    if not spec.must_match:
        return True
    haystack = f"{story.title} {story.summary}".casefold()
    return any(term in haystack for term in spec.must_match)


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

async def _get(session: aiohttp.ClientSession, url: str,
               params: dict[str, str] | None = None) -> str:
    try:
        async with session.get(
            url,
            params=params,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
            timeout=_REQUEST_TIMEOUT,
            allow_redirects=True,
        ) as resp:
            if resp.status != 200:
                log.warning("Feed %s returned HTTP %s", url, resp.status)
                return ""
            return await resp.text(errors="ignore")
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        log.warning("Feed %s failed: %s", url, exc)
        return ""


async def fetch_bbc_section(session: aiohttp.ClientSession, section: str) -> list[NewsStory]:
    url = BBC_FEEDS.get(section)
    if not url:
        return []
    return parse_feed(await _get(session, url), default_source="BBC News")


async def fetch_via_google_news(session: aiohttp.ClientSession, query: str, *,
                                site: str = "", hours: int = 24,
                                limit: int = 12) -> list[NewsStory]:
    """Search feed, optionally pinned to one publisher.

    This is how CNN, AP and Reuters are reached: none of them has a working
    public feed, so a ``site:`` restricted Google News search is the only
    keyless route to their stories.
    """
    parts = [f"when:{hours}h", query]
    if site:
        parts.insert(0, f"site:{site}")
    return parse_feed(
        await _get(
            session,
            GOOGLE_NEWS_RSS,
            params={"q": " ".join(p for p in parts if p), "hl": "en-US",
                    "gl": "US", "ceid": "US:en"},
        ),
        limit=limit,
        strip_suffix=True,
    )


async def collect_topic(session: aiohttp.ClientSession, spec: TopicSpec, *,
                        max_age_hours: int = 24, want: int = 4,
                        exclude_urls: set[str] | None = None) -> list[NewsStory]:
    """Gather fresh stories for one topic, best sources first.

    BBC first because its feeds are native and carry real summaries, CNN next
    for the US angle, then the wider web only when the topic is still short --
    which is the normal case for history, philosophy and religion.
    """
    exclude = exclude_urls or set()
    groups: list[list[NewsStory]] = []

    for section in spec.bbc_sections:
        stories = await fetch_bbc_section(session, section)
        groups.append([s for s in stories if matches_topic(s, spec)])

    if not spec.wide_only:
        cnn = await fetch_via_google_news(session, spec.query, site="cnn.com",
                                          hours=max_age_hours)
        groups.append([s for s in cnn if matches_topic(s, spec)])

    merged = filter_fresh(dedupe_stories(groups), max_age_hours=max_age_hours)
    merged = [s for s in merged if s.url not in exclude]

    # Still thin -- widen to every outlet rather than post nothing. This is the
    # path that carries history, philosophy and religion on most days.
    if len(merged) < want:
        wide_groups = [merged]
        for site in ("", "apnews.com", "reuters.com", "aljazeera.com"):
            extra = await fetch_via_google_news(session, spec.query, site=site,
                                                hours=max_age_hours)
            wide_groups.append([s for s in extra if matches_topic(s, spec)])
            candidate = filter_fresh(dedupe_stories(wide_groups),
                                     max_age_hours=max_age_hours)
            candidate = [s for s in candidate if s.url not in exclude]
            if len(candidate) >= want:
                merged = candidate
                break
            merged = candidate

    return merged[:want]


async def hydrate_bodies(session: aiohttp.ClientSession, stories: list[NewsStory], *,
                         max_chars: int = 1800) -> None:
    """Fetch article text for stories whose feed gave no usable summary.

    BBC supplies a summary in the feed, so only the Google News ones normally
    need this. Fetching also resolves the aggregator redirect to the publisher's
    own URL, which is what readers should be given.
    """
    targets = [s for s in stories if not s.summary]
    if not targets:
        return
    for story in targets:
        body, final_url = await fetch_article_text(session, story.url, max_chars=max_chars)
        if body:
            story.body = body
        if final_url and final_url != story.url:
            story.url = _normalise_url(final_url)
            story.source = story.source or _domain(story.url)


def topic_weight(stories: list[NewsStory]) -> tuple[int, float]:
    """Rank topics so the digest opens with the day's strongest section.

    Sorting is by how many fresh stories a topic has, then by how recent its
    newest story is -- a busy, breaking topic leads; a quiet one sinks.
    """
    if not stories:
        return (0, 0.0)
    newest = min(s.age_hours for s in stories)
    return (len(stories), -newest)
