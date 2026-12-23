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

from utils.news_sources import is_trusted, source_name, source_tier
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
    # A Google News link is a redirect, not a publisher. The feed's
    # <source url> attribute names the real outlet, which is what the
    # allowlist has to be checked against -- before any fetch.
    publisher_url: str = ""

    @property
    def trust_url(self) -> str:
        return self.publisher_url or self.url

    @property
    def outlet_count(self) -> int:
        """How many trusted outlets carried this story.

        The prominence signal: a story several independent newsrooms ran is a
        major story, which is exactly what the digest is meant to surface.
        """
        return 1 + len(self.extra_urls)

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
    # Google News topic sections. Google curates these across every publisher
    # it indexes, so a category sourced from one is drawn from the whole news
    # web rather than from one broadcaster's desk.
    google_topics: tuple[str, ...] = ()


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
        'politics', 'POLITICS AND GOVERNMENT',
        google_topics=('NATION', 'WORLD'),
        bbc_sections=('politics',),
        query='government OR parliament OR election OR legislation OR "prime minister" OR president',
        include=(
            'election', 'parliament', 'congress', 'senate', 'mp', 'mps',
            'minister', 'prime minister', 'president', 'chancellor',
            'cabinet', 'government', 'policy', 'legislation', 'bill',
            'law passed', 'vote', 'voters', 'ballot', 'referendum',
            'campaign', 'party', 'labour', 'conservative', 'democrat',
            'republican', 'lawmaker', 'veto', 'coalition', 'downing street',
            'white house', 'budget', 'manifesto', 'reshuffle',
            'constituency', 'devolution',
        ),
        exclude=_INCIDENT + ('match', 'goal', 'league', 'film', 'album'),
    ),
    TopicSpec(
        'law', 'LAW AND JUSTICE',
        google_topics=(),
        bbc_sections=(),
        query='"court ruling" OR "supreme court" OR "trial verdict" OR lawsuit OR sentenced OR convicted',
        include=(
            'court', 'trial', 'judge', 'jury', 'verdict', 'sentenced',
            'sentencing', 'convicted', 'conviction', 'acquitted', 'lawsuit',
            'sued', 'prosecutor', 'prosecution', 'appeal', 'appeals court',
            'supreme court', 'high court', 'tribunal', 'legal challenge',
            'ruling', 'ruled', 'plea', 'charges filed', 'indicted',
            'injunction', 'settlement', 'barrister', 'attorney general',
            'human rights case', 'extradition',
        ),
        exclude=(
            'match', 'goal', 'league', 'album', 'box office',
        ),
    ),
    TopicSpec(
        'economics', 'ECONOMICS AND BUSINESS',
        google_topics=('BUSINESS',),
        bbc_sections=('business',),
        query='economy OR inflation OR markets OR trade OR unemployment OR "central bank"',
        include=(
            'economy', 'economic', 'market', 'markets', 'stocks', 'shares',
            'inflation', 'recession', 'gdp', 'trade', 'tariff', 'tariffs',
            'exports', 'imports', 'business', 'company', 'firm', 'earnings',
            'profit', 'losses', 'jobs', 'unemployment', 'wages', 'salary',
            'bank', 'central bank', 'interest rate', 'investment',
            'investors', 'merger', 'takeover', 'bankruptcy', 'startup',
            'ipo', 'currency', 'oil price', 'housing market',
            'cost of living',
        ),
        exclude=_INCIDENT + ('match', 'goal', 'league'),
    ),
    TopicSpec(
        'philosophy', 'PHILOSOPHY AND ETHICS',
        google_topics=(),
        bbc_sections=(),
        query='ethics OR "ethical debate" OR bioethics OR "moral question" OR "assisted dying"',
        wide_only=True,
        include=(
            'ethics', 'ethical', 'ethicist', 'moral', 'morality',
            'bioethics', 'philosophy', 'philosopher', 'philosophical',
            'moral dilemma', 'right to die', 'assisted dying',
            'consciousness', 'free will', 'utilitarian', 'moral question',
            'ethics committee',
        ),
    ),
    TopicSpec(
        'religion', 'RELIGION AND BELIEF',
        google_topics=(),
        bbc_sections=(),
        query='religion OR church OR mosque OR temple OR "religious freedom" OR "faith leaders"',
        wide_only=True,
        include=(
            'religion', 'religious', 'faith', 'church', 'mosque', 'temple',
            'synagogue', 'gurdwara', 'cathedral', 'pope', 'vatican',
            'bishop', 'archbishop', 'priest', 'imam', 'rabbi', 'monk',
            'clergy', 'christian', 'muslim', 'islam', 'hindu', 'buddhist',
            'jewish', 'sikh', 'worship', 'prayer', 'pilgrimage', 'scripture',
            'theology', 'atheist', 'secular',
        ),
    ),
    TopicSpec(
        'science', 'SCIENCE AND TECHNOLOGY',
        google_topics=('SCIENCE', 'TECHNOLOGY'),
        bbc_sections=('science', 'technology'),
        query='"scientific study" OR "research finding" OR "space mission" OR discovery',
        include=(
            'research', 'researchers', 'study', 'scientists', 'scientific',
            'discovery', 'experiment', 'laboratory', 'space', 'nasa',
            'spacecraft', 'satellite', 'rocket', 'telescope', 'astronomy',
            'physics', 'chemistry', 'biology', 'genome', 'dna', 'quantum',
            'technology', 'software', 'hardware', 'chip', 'semiconductor',
            'smartphone', 'app', 'internet', 'cyber', 'hacking',
            'data breach', 'robot', 'engineering', 'innovation',
        ),
        exclude=_INCIDENT,
    ),
    TopicSpec(
        'ai', 'ARTIFICIAL INTELLIGENCE',
        google_topics=('TECHNOLOGY',),
        bbc_sections=('technology',),
        query='"artificial intelligence" OR "AI model" OR "machine learning" OR chatbot',
        include=(
            'artificial intelligence', 'ai model', 'ai system', 'ai tool',
            'chatbot', 'openai', 'anthropic', 'deepmind', 'chatgpt',
            'claude', 'gemini', 'llm', 'large language model',
            'machine learning', 'neural network', 'deepfake',
            'generative ai', 'algorithm', 'automation', 'self-driving',
        ),
    ),
    TopicSpec(
        'environment', 'ENVIRONMENT AND CLIMATE',
        google_topics=('SCIENCE',),
        bbc_sections=('science',),
        query='"climate change" OR emissions OR wildlife OR pollution OR conservation',
        include=(
            'climate', 'climate change', 'global warming', 'emissions',
            'carbon', 'net zero', 'pollution', 'plastic', 'wildlife',
            'species', 'endangered', 'biodiversity', 'conservation',
            'deforestation', 'rainforest', 'ecosystem', 'renewable',
            'solar power', 'wind farm', 'fossil fuel', 'flooding', 'flood',
            'drought', 'wildfire', 'heatwave', 'hurricane', 'cyclone',
            'earthquake', 'glacier', 'sea level', 'recycling',
        ),
    ),
    TopicSpec(
        'health', 'HEALTH AND MEDICINE',
        google_topics=('HEALTH',),
        bbc_sections=('health',),
        query='"public health" OR "disease outbreak" OR vaccine OR hospital OR "medical study"',
        include=(
            'health', 'healthcare', 'hospital', 'nhs', 'doctor', 'doctors',
            'nurse', 'patient', 'patients', 'disease', 'virus', 'infection',
            'outbreak', 'epidemic', 'pandemic', 'vaccine', 'vaccination',
            'cancer', 'diabetes', 'dementia', 'medicine', 'drug trial',
            'treatment', 'surgery', 'mental health', 'therapy', 'diagnosis',
            'obesity', 'antibiotic', 'clinical trial', 'who warns',
        ),
    ),
    TopicSpec(
        'history', 'HISTORY',
        google_topics=(),
        bbc_sections=(),
        query='archaeology OR "archaeological discovery" OR "ancient excavation" OR "declassified documents"',
        wide_only=True,
        include=(
            'archaeology', 'archaeologist', 'archaeological', 'excavation',
            'excavated', 'ancient', 'artefact', 'artifact', 'fossil',
            'historian', 'historical', 'medieval', 'roman', 'viking',
            'egyptian', 'prehistoric', 'tomb', 'ruins', 'manuscript',
            'heritage', 'declassified', 'anniversary of', 'centuries old',
            'shipwreck', 'museum collection',
        ),
    ),
    TopicSpec(
        'education', 'EDUCATION',
        google_topics=(),
        bbc_sections=('education',),
        query='schools OR universities OR students OR "education policy" OR exams',
        include=(
            'school', 'schools', 'pupils', 'university', 'universities',
            'student', 'students', 'teacher', 'teachers', 'classroom',
            'curriculum', 'exam', 'exams', 'gcse', 'a-level', 'ofsted',
            'tuition fees', 'degree', 'graduate', 'college', 'headteacher',
            'education', 'literacy', 'apprenticeship', 'nursery',
        ),
        exclude=_INCIDENT,
    ),
    TopicSpec(
        'international', 'INTERNATIONAL RELATIONS',
        google_topics=('WORLD',),
        bbc_sections=('world',),
        query='"united nations" OR diplomacy OR treaty OR summit OR sanctions OR ceasefire',
        include=(
            'united nations', 'un security council', 'treaty', 'summit',
            'diplomatic', 'diplomacy', 'embassy', 'ambassador', 'sanctions',
            'foreign minister', 'foreign secretary', 'nato',
            'european union', 'alliance', 'ceasefire', 'peace talks',
            'peace deal', 'war', 'troops', 'military', 'invasion',
            'border dispute', 'refugees', 'aid convoy', 'peacekeepers',
            'bilateral', 'trade deal', 'geneva', 'brussels',
        ),
    ),
    TopicSpec(
        'society', 'SOCIETY AND CULTURE',
        google_topics=('NATION',),
        bbc_sections=('uk',),
        query='"social issues" OR inequality OR housing OR immigration OR protest OR community',
        include=_INCIDENT + (
            'community', 'social', 'society', 'inequality', 'poverty',
            'homeless', 'housing', 'immigration', 'migrants', 'asylum',
            'protest', 'protesters', 'strike', 'charity', 'volunteers',
            'welfare', 'benefits', 'discrimination', 'racism', 'gender',
            'lgbt', 'disability', 'family', 'culture', 'tradition', 'crime',
            'knife crime', 'antisocial', 'disorder', 'neighbourhood',
        ),
        exclude=(
            'match', 'goal', 'league', 'box office',
        ),
    ),
    TopicSpec(
        'sports', 'SPORTS',
        google_topics=('SPORTS',),
        bbc_sections=('sport',),
        query='football OR cricket OR tennis OR olympics OR championship OR league',
        include=(
            'football', 'cricket', 'tennis', 'rugby', 'golf', 'boxing',
            'olympics', 'olympic', 'athletics', 'swimming', 'cycling',
            'formula 1', 'f1', 'premier league', 'champions league',
            'world cup', 'match', 'fixture', 'goal', 'goals', 'striker',
            'manager', 'coach', 'squad', 'transfer', 'tournament',
            'championship', 'title race', 'player', 'wicket', 'innings',
        ),
    ),
    TopicSpec(
        'entertainment', 'ENTERTAINMENT AND MEDIA',
        google_topics=('ENTERTAINMENT',),
        bbc_sections=('entertainment',),
        query='film OR music OR television OR streaming OR awards OR festival',
        include=(
            'film', 'movie', 'cinema', 'box office', 'director', 'actor',
            'actress', 'music', 'album', 'single', 'song', 'singer', 'band',
            'concert', 'tour dates', 'festival', 'television', 'tv series',
            'drama series', 'documentary', 'netflix', 'bbc one', 'streaming',
            'celebrity', 'award', 'awards', 'oscar', 'bafta', 'grammy',
            'theatre', 'podcast', 'video game',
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
        publisher_url = ""
        if source_el is not None:
            publisher_url = (source_el.get("url") or "").strip()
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
                publisher_url=publisher_url,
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
                # Keep the more authoritative outlet as the primary citation
                # and demote the other to an extra link, so a wire service is
                # cited ahead of a paper that ran the same wire copy.
                if source_tier(story.trust_url) < source_tier(existing.trust_url):
                    existing.url, story.url = story.url, existing.url
                    existing.publisher_url, story.publisher_url = (
                        story.publisher_url, existing.publisher_url,
                    )
                    existing.source, story.source = story.source, existing.source
                    if not existing.summary:
                        existing.summary = story.summary
                if story.url not in existing.extra_urls and len(existing.extra_urls) < 3:
                    existing.extra_urls.append(story.url)
                seen_urls.add(story.url)
                continue
            seen_urls.add(story.url)
            if key:
                seen_titles[key] = story
            merged.append(story)
    return merged


def filter_trusted(stories: list[NewsStory]) -> list[NewsStory]:
    """Drop anything not published by an outlet on the allowlist.

    This is the only guard against fabricated stories: nothing reaches the
    digest unless a vetted newsroom published it, so an invented domain cannot
    get in however highly a search ranks it.
    """
    kept = []
    for story in stories:
        if not is_trusted(story.trust_url):
            continue
        story.source = source_name(story.trust_url, story.source)
        kept.append(story)
    return kept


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


# Google News regional editions. One national broadcaster gives a national
# digest, so the pool is drawn from several editions instead -- the user's own
# region included -- and then filtered to the allowlist.
NEWS_REGIONS: tuple[tuple[str, str], ...] = (
    ("IN", "en-IN"),   # India
    ("US", "en-US"),
    ("GB", "en-GB"),
    ("AU", "en-AU"),
    ("CA", "en-CA"),
    ("ZA", "en-ZA"),   # South Africa
    ("SG", "en-SG"),   # Singapore, for Asia-Pacific coverage
    ("IE", "en-IE"),
)

GOOGLE_NEWS_TOP = "https://news.google.com/rss"
GOOGLE_NEWS_TOPIC = "https://news.google.com/rss/headlines/section/topic"

# Editions used for the shared pool. Every Google topic is fetched once per
# edition, so this stays shorter than the full region list; the remaining
# regions still arrive through the per-category searches, and the allowlist
# spans all of them either way.
POOL_REGIONS: tuple[tuple[str, str], ...] = (
    ("US", "en-US"), ("GB", "en-GB"), ("IN", "en-IN"), ("AU", "en-AU"),
)


async def fetch_google_topic(session: aiohttp.ClientSession, topic: str,
                             gl: str, hl: str) -> list[NewsStory]:
    """One of Google's curated sections, as a country's edition ranks it.

    These are the breadth a single broadcaster cannot give: Google assembles
    each section from every publisher it indexes, so a category sourced from
    one is drawn from the whole news web.
    """
    xml = await _get(session, f"{GOOGLE_NEWS_TOPIC}/{topic}",
                     params={"hl": hl, "gl": gl, "ceid": f"{gl}:en"})
    return parse_feed(xml, limit=30, strip_suffix=True)


async def fetch_regional_top(session: aiohttp.ClientSession, gl: str,
                             hl: str) -> list[NewsStory]:
    """Top stories as one country's edition ranks them."""
    xml = await _get(session, GOOGLE_NEWS_TOP,
                     params={"hl": hl, "gl": gl, "ceid": f"{gl}:en"})
    return parse_feed(xml, limit=30, strip_suffix=True)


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
    """Fetch the day's news worldwide, from vetted outlets only.

    The pool is built from Google's curated topic sections across several
    national editions. Earlier versions read a broadcaster's own sections plus
    a general headline feed, which meant narrow categories -- law, education,
    history -- were starved, because a general feed is mostly the day's top
    politics. Sourcing each section separately gives every category its own
    supply from the whole news web.

    BBC's direct feeds are still read, because their summaries are real
    sentences rather than Google's list of related headlines, but they are now
    one source among many rather than the backbone.
    """
    exclude = exclude_urls or set()
    groups: list[list[NewsStory]] = []

    wanted = {t for spec in TOPICS for t in spec.google_topics}
    for gl, hl in POOL_REGIONS:
        for topic in sorted(wanted):
            groups.append(await fetch_google_topic(session, topic, gl, hl))

    for section in BBC_FEEDS:
        groups.append(await fetch_bbc_section(session, section))

    merged = dedupe_stories(groups)
    merged = filter_trusted(merged)
    merged = filter_fresh(merged, max_age_hours=max_age_hours)
    return [story for story in merged if story.url not in exclude]


async def collect_topic(session: aiohttp.ClientSession, spec: TopicSpec, *,
                        max_age_hours: int = 24, want: int = 3,
                        exclude_urls: set[str] | None = None) -> list[NewsStory]:
    """Search the news web for one category specifically.

    Used to top up a category the shared pool left thin, and as the only
    supply for the four that no curated section covers -- law, philosophy,
    religion and history. Searching across editions rather than one means a
    category is not limited to what one country's press happened to run.

    Results pass the same allowlist and the same classifier as everything
    else, so a search for "ethics" that returns a football story is rejected.
    """
    exclude = exclude_urls or set()
    groups: list[list[NewsStory]] = []

    for topic in spec.google_topics:
        groups.append(await fetch_google_topic(session, topic, "US", "en-US"))
    for section in spec.bbc_sections:
        groups.append(await fetch_bbc_section(session, section))

    for gl, hl in (("US", "en-US"), ("IN", "en-IN"), ("GB", "en-GB")):
        xml = await _get(
            session, GOOGLE_NEWS_RSS,
            params={"q": f"when:{max_age_hours}h {spec.query}", "hl": hl,
                    "gl": gl, "ceid": f"{gl}:en"},
        )
        groups.append(parse_feed(xml, limit=25, strip_suffix=True))
        candidate = filter_fresh(filter_trusted(dedupe_stories(groups)),
                                 max_age_hours=max_age_hours)
        candidate = [c for c in candidate
                     if c.url not in exclude and matches_topic(c, spec)]
        if len(candidate) >= want:
            return rank_stories(candidate)[:want]

    merged = filter_fresh(filter_trusted(dedupe_stories(groups)),
                          max_age_hours=max_age_hours)
    keep = [c for c in merged if c.url not in exclude and matches_topic(c, spec)]
    return rank_stories(keep)[:want]


def rank_stories(stories: list[NewsStory]) -> list[NewsStory]:
    """Major stories first.

    How many independent trusted outlets ran a story is a far better measure
    of importance than how recently it was filed, so outlet count leads and
    recency breaks the tie.
    """
    return sorted(stories, key=lambda s: (s.outlet_count, -s.age_hours), reverse=True)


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


def topic_weight(stories: list[NewsStory]) -> tuple[int, int, float]:
    """Rank topics so the digest opens with the day's strongest section.

    Leading measure is the most-covered story in the topic: a section holding
    a story that eight newsrooms ran outranks one holding four stories nobody
    else picked up. Story count and recency break ties.
    """
    if not stories:
        return (0, 0, 0.0)
    top_coverage = max(s.outlet_count for s in stories)
    newest = min(s.age_hours for s in stories)
    return (top_coverage, len(stories), -newest)
