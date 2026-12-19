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
    """How one debate topic is sourced and recognised."""

    key: str
    heading: str
    bbc_sections: tuple[str, ...] = ()
    # Terms for the CNN query and for the wider search that backs thin topics.
    query: str = ""
    # Topics with no section feed anywhere need the general web, and are the
    # ones most likely to be empty on a given day.
    wide_only: bool = False
    # Words that put a story IN this topic. A hit in the headline counts for
    # more than one in the summary, because headlines name the subject.
    include: tuple[str, ...] = ()
    # Words that rule a story OUT of this topic even if something matched.
    # These carry the load: a section feed is almost always broader than the
    # topic it is feeding, so without them UK general news lands in politics.
    exclude: tuple[str, ...] = ()


# The server's fifteen debate forums, in forum order. Dynamic ordering at post
# time decides what actually leads the digest.
#
# Every topic carries include/exclude terms. Earlier versions gated only the
# two narrowest topics and let the rest accept whatever their section feed
# returned, which put house fires and road accidents under "Politics and
# Government" because they arrived on BBC's general UK feed. A story is now
# scored against all fifteen topics and filed where it scores highest.

# Crime, accidents and local incidents. These belong to society, and must not
# be allowed to drift into politics or law just because of where they aired.
_INCIDENT = (
    "arrested", "arrest", "police", "murder", "stabbed", "stabbing", "shot",
    "shooting", "assault", "robbery", "burglary", "crash", "collision",
    "accident", "fire", "blaze", "died", "dies", "dead", "death", "killed",
    "injured", "critical condition", "missing", "rescue", "rescued",
    "manhunt", "suspect", "victim", "body found", "inquest", "funeral",
)

TOPICS: tuple[TopicSpec, ...] = (
    TopicSpec(
        "politics", "POLITICS AND GOVERNMENT", ("politics",),
        "politics government election parliament policy",
        include=(
            "election", "parliament", "congress", "senate", "mp", "mps",
            "minister", "prime minister", "president", "chancellor", "cabinet",
            "government", "policy", "legislation", "bill", "law passed",
            "vote", "voters", "ballot", "referendum", "campaign", "party",
            "labour", "conservative", "democrat", "republican", "lawmaker",
            "veto", "coalition", "downing street", "white house", "budget",
            "manifesto", "reshuffle", "constituency", "devolution",
        ),
        # Without this, BBC's general UK feed fills politics with crime.
        exclude=_INCIDENT + ("match", "goal", "league", "film", "album"),
    ),
    TopicSpec(
        "law", "LAW AND JUSTICE", (),
        "court ruling trial verdict lawsuit supreme court",
        include=(
            "court", "trial", "judge", "jury", "verdict", "sentenced",
            "sentencing", "convicted", "conviction", "acquitted", "lawsuit",
            "sued", "prosecutor", "prosecution", "appeal", "appeals court",
            "supreme court", "high court", "tribunal", "legal challenge",
            "ruling", "ruled", "plea", "charges filed", "indicted",
            "injunction", "settlement", "barrister", "attorney general",
            "human rights case", "extradition",
        ),
        exclude=("match", "goal", "league", "album", "box office"),
    ),
    TopicSpec(
        "economics", "ECONOMICS AND BUSINESS", ("business",),
        "economy business markets inflation trade",
        include=(
            "economy", "economic", "market", "markets", "stocks", "shares",
            "inflation", "recession", "gdp", "trade", "tariff", "tariffs",
            "exports", "imports", "business", "company", "firm", "earnings",
            "profit", "losses", "jobs", "unemployment", "wages", "salary",
            "bank", "central bank", "interest rate", "investment", "investors",
            "merger", "takeover", "bankruptcy", "startup", "ipo", "currency",
            "oil price", "housing market", "cost of living",
        ),
        exclude=_INCIDENT + ("match", "goal", "league"),
    ),
    TopicSpec(
        "philosophy", "PHILOSOPHY AND ETHICS", (),
        "ethics moral debate bioethics ethical questions", wide_only=True,
        include=(
            "ethics", "ethical", "ethicist", "moral", "morality", "bioethics",
            "philosophy", "philosopher", "philosophical", "moral dilemma",
            "right to die", "assisted dying", "consciousness", "free will",
            "utilitarian", "moral question", "ethics committee",
        ),
    ),
    TopicSpec(
        "religion", "RELIGION AND BELIEF", (),
        "religion faith church mosque temple religious freedom", wide_only=True,
        include=(
            "religion", "religious", "faith", "church", "mosque", "temple",
            "synagogue", "gurdwara", "cathedral", "pope", "vatican", "bishop",
            "archbishop", "priest", "imam", "rabbi", "monk", "clergy",
            "christian", "muslim", "islam", "hindu", "buddhist", "jewish",
            "sikh", "worship", "prayer", "pilgrimage", "scripture",
            "theology", "atheist", "secular",
        ),
    ),
    TopicSpec(
        "science", "SCIENCE AND TECHNOLOGY", ("science", "technology"),
        "science research discovery study technology",
        include=(
            "research", "researchers", "study", "scientists", "scientific",
            "discovery", "experiment", "laboratory", "space", "nasa",
            "spacecraft", "satellite", "rocket", "telescope", "astronomy",
            "physics", "chemistry", "biology", "genome", "dna", "quantum",
            "technology", "software", "hardware", "chip", "semiconductor",
            "smartphone", "app", "internet", "cyber", "hacking", "data breach",
            "robot", "engineering", "innovation",
        ),
        exclude=_INCIDENT,
    ),
    TopicSpec(
        "ai", "ARTIFICIAL INTELLIGENCE", ("technology",),
        "artificial intelligence AI model chatbot",
        include=(
            "artificial intelligence", "ai model", "ai system", "ai tool",
            "chatbot", "openai", "anthropic", "deepmind", "chatgpt", "claude",
            "gemini", "llm", "large language model", "machine learning",
            "neural network", "deepfake", "generative ai", "algorithm",
            "automation", "self-driving",
        ),
    ),
    TopicSpec(
        "environment", "ENVIRONMENT AND CLIMATE", ("science",),
        "climate environment emissions wildlife pollution",
        include=(
            "climate", "climate change", "global warming", "emissions",
            "carbon", "net zero", "pollution", "plastic", "wildlife",
            "species", "endangered", "biodiversity", "conservation",
            "deforestation", "rainforest", "ecosystem", "renewable",
            "solar power", "wind farm", "fossil fuel", "flooding", "flood",
            "drought", "wildfire", "heatwave", "hurricane", "cyclone",
            "earthquake", "glacier", "sea level", "recycling",
        ),
    ),
    TopicSpec(
        "health", "HEALTH AND MEDICINE", ("health",),
        "health medicine disease hospital vaccine",
        include=(
            "health", "healthcare", "hospital", "nhs", "doctor", "doctors",
            "nurse", "patient", "patients", "disease", "virus", "infection",
            "outbreak", "epidemic", "pandemic", "vaccine", "vaccination",
            "cancer", "diabetes", "dementia", "medicine", "drug trial",
            "treatment", "surgery", "mental health", "therapy", "diagnosis",
            "obesity", "antibiotic", "clinical trial", "who warns",
        ),
    ),
    TopicSpec(
        "history", "HISTORY", (),
        "archaeology historical discovery declassified ancient excavation",
        wide_only=True,
        include=(
            "archaeology", "archaeologist", "archaeological", "excavation",
            "excavated", "ancient", "artefact", "artifact", "fossil",
            "historian", "historical", "medieval", "roman", "viking",
            "egyptian", "prehistoric", "tomb", "ruins", "manuscript",
            "heritage", "declassified", "anniversary of", "centuries old",
            "shipwreck", "museum collection",
        ),
    ),
    TopicSpec(
        "education", "EDUCATION", ("education",),
        "education school university students teachers",
        include=(
            "school", "schools", "pupils", "university", "universities",
            "student", "students", "teacher", "teachers", "classroom",
            "curriculum", "exam", "exams", "gcse", "a-level", "ofsted",
            "tuition fees", "degree", "graduate", "college", "headteacher",
            "education", "literacy", "apprenticeship", "nursery",
        ),
        exclude=_INCIDENT,
    ),
    TopicSpec(
        "international", "INTERNATIONAL RELATIONS", ("world",),
        "diplomacy united nations treaty foreign policy summit",
        include=(
            "united nations", "un security council", "treaty", "summit",
            "diplomatic", "diplomacy", "embassy", "ambassador", "sanctions",
            "foreign minister", "foreign secretary", "nato", "european union",
            "alliance", "ceasefire", "peace talks", "peace deal", "war",
            "troops", "military", "invasion", "border dispute", "refugees",
            "aid convoy", "peacekeepers", "bilateral", "trade deal",
            "geneva", "brussels",
        ),
    ),
    TopicSpec(
        "society", "SOCIETY AND CULTURE", ("uk",),
        "society culture social issues inequality community crime",
        include=_INCIDENT + (
            "community", "social", "society", "inequality", "poverty",
            "homeless", "housing", "immigration", "migrants", "asylum",
            "protest", "protesters", "strike", "charity", "volunteers",
            "welfare", "benefits", "discrimination", "racism", "gender",
            "lgbt", "disability", "family", "culture", "tradition",
            "crime", "knife crime", "antisocial", "disorder", "neighbourhood",
        ),
        exclude=("match", "goal", "league", "box office"),
    ),
    TopicSpec(
        "sports", "SPORTS", ("sport",), "sport match tournament championship",
        include=(
            "football", "cricket", "tennis", "rugby", "golf", "boxing",
            "olympics", "olympic", "athletics", "swimming", "cycling",
            "formula 1", "f1", "premier league", "champions league",
            "world cup", "match", "fixture", "goal", "goals", "striker",
            "manager", "coach", "squad", "transfer", "tournament",
            "championship", "title race", "player", "wicket", "innings",
        ),
    ),
    TopicSpec(
        "entertainment", "ENTERTAINMENT AND MEDIA", ("entertainment",),
        "film music television media streaming",
        include=(
            "film", "movie", "cinema", "box office", "director", "actor",
            "actress", "music", "album", "single", "song", "singer", "band",
            "concert", "tour dates", "festival", "television", "tv series",
            "drama series", "documentary", "netflix", "bbc one", "streaming",
            "celebrity", "award", "awards", "oscar", "bafta", "grammy",
            "theatre", "podcast", "video game",
        ),
    ),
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


_WORD_RE = re.compile(r"[a-z0-9'-]+")


def _expand(words: set[str]) -> set[str]:
    """Add singular forms so plurals match their term and vice versa.

    "Ethicists" in a headline should match the term "ethicist", and "matches"
    should match "match". Listing every form by hand is what breaks first, so
    the common English plural endings are stripped here instead.
    """
    out = set(words)
    for word in words:
        if len(word) > 4 and word.endswith("ies"):
            out.add(word[:-3] + "y")
        elif len(word) > 3 and word.endswith("es"):
            out.add(word[:-2])
            out.add(word[:-1])
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            out.add(word[:-1])
    return out


def _text_of(story: NewsStory) -> tuple[set[str], set[str], str]:
    """Return the headline's words, all words, and the full lowercased text.

    Single-word terms are matched against the word sets, never as substrings:
    "mp" would otherwise match inside "camp" and "ai" inside "said". Only
    multi-word phrases are matched against the joined text, where a substring
    match is safe because the phrase already carries its own boundaries.
    """
    title = story.title.casefold()
    blob = f"{title} {story.summary.casefold()}"
    return (
        _expand(set(_WORD_RE.findall(title))),
        _expand(set(_WORD_RE.findall(blob))),
        blob,
    )


def score_topic(story: NewsStory, spec: TopicSpec) -> int:
    """How strongly a story belongs to one topic.

    A hit in the headline is worth more than one in the summary, because a
    headline names its subject while a summary may only mention it in passing.
    An excluded term vetoes the topic outright rather than subtracting, which
    is what keeps a road accident out of politics however many political words
    its summary happens to contain.
    """
    title_words, all_words, blob = _text_of(story)
    for term in spec.exclude:
        if (" " in term and term in blob) or (term in all_words):
            return 0

    score = 0
    for term in spec.include:
        if " " in term:
            if term in blob:
                score += 3 if term in story.title.casefold() else 1
        elif term in title_words:
            score += 3
        elif term in all_words:
            score += 1
    return score


# A story must clear this to be filed anywhere. One passing word in a summary
# is not enough to call something a politics story.
MIN_TOPIC_SCORE = 3


def classify_story(story: NewsStory,
                   specs: tuple[TopicSpec, ...] = ()) -> tuple[str, int]:
    """File a story under the topic it scores highest for.

    Returns ``(topic_key, score)``, or ``("", 0)`` when nothing fits. Scoring
    against every topic and taking the best is the point: the alternative --
    accepting whatever a section feed hands over -- is what put house fires
    under politics.
    """
    candidates = specs or TOPICS
    best_key, best_score = "", 0
    for spec in candidates:
        score = score_topic(story, spec)
        if score > best_score:
            best_key, best_score = spec.key, score
    if best_score < MIN_TOPIC_SCORE:
        return "", 0
    return best_key, best_score


def distribute(stories: list[NewsStory],
               specs: tuple[TopicSpec, ...] = ()) -> dict[str, list[NewsStory]]:
    """Sort a mixed pool of stories into topics, best fit first."""
    buckets: dict[str, list[tuple[int, NewsStory]]] = {}
    for story in stories:
        key, score = classify_story(story, specs)
        if not key:
            continue
        buckets.setdefault(key, []).append((score, story))
    out: dict[str, list[NewsStory]] = {}
    for key, scored in buckets.items():
        scored.sort(key=lambda pair: (pair[0], -(pair[1].age_hours)), reverse=True)
        out[key] = [story for _score, story in scored]
    return out


def matches_topic(story: NewsStory, spec: TopicSpec) -> bool:
    """Whether a story is a plausible member of one topic."""
    return score_topic(story, spec) >= MIN_TOPIC_SCORE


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


async def collect_pool(session: aiohttp.ClientSession, *, max_age_hours: int = 24,
                       exclude_urls: set[str] | None = None) -> list[NewsStory]:
    """Fetch every source once into a single pool of fresh stories.

    Collecting per topic meant fetching the same BBC section several times and,
    worse, trusting the feed to decide the topic -- which is how general UK
    news ended up filed as politics. One pool, classified afterwards, fixes
    both: each story is filed where it scores highest, not where it arrived.
    """
    exclude = exclude_urls or set()
    groups: list[list[NewsStory]] = []

    for section in BBC_FEEDS:
        groups.append(await fetch_bbc_section(session, section))

    # CNN carries the US angle BBC is thinner on.
    groups.append(
        await fetch_via_google_news(session, "news", site="cnn.com",
                                    hours=max_age_hours, limit=25)
    )

    merged = filter_fresh(dedupe_stories(groups), max_age_hours=max_age_hours)
    return [story for story in merged if story.url not in exclude]


async def collect_topic(session: aiohttp.ClientSession, spec: TopicSpec, *,
                        max_age_hours: int = 24, want: int = 3,
                        exclude_urls: set[str] | None = None) -> list[NewsStory]:
    """Targeted search for one topic, used to top up a thin bucket.

    This is the path that carries history, philosophy and religion, which have
    no section feed anywhere. Results are classified like everything else, so a
    search for "ethics" that returns a football story still gets rejected.
    """
    exclude = exclude_urls or set()
    groups: list[list[NewsStory]] = []

    for section in spec.bbc_sections:
        groups.append(await fetch_bbc_section(session, section))

    sites = ("cnn.com", "") if not spec.wide_only else ("", "apnews.com")
    for site in sites:
        groups.append(
            await fetch_via_google_news(session, spec.query, site=site,
                                        hours=max_age_hours)
        )
        candidate = filter_fresh(dedupe_stories(groups), max_age_hours=max_age_hours)
        candidate = [s for s in candidate
                     if s.url not in exclude and matches_topic(s, spec)]
        if len(candidate) >= want:
            return candidate[:want]

    merged = filter_fresh(dedupe_stories(groups), max_age_hours=max_age_hours)
    return [s for s in merged
            if s.url not in exclude and matches_topic(s, spec)][:want]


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
