"""Reads the day's news from the outlets' own feeds, and files it by topic.

Separate from :mod:`utils.web_search` on purpose: that module backs the debate
topic generator and is used by live commands, so the news digest gets its own
fetch layer rather than widening a path other features depend on.

Every outlet is read through the feed it publishes itself (the list is in
:mod:`utils.news_sources`), because only that gives a real summary and a link
that leads straight to the article. Google News links used to lead there too.
They no longer do, which once left the digest with nothing but BBC stories, so
Google News is now only asked which outlets carry a story.

Every network call is wrapped so that one dead feed degrades to fewer stories
rather than failing the run.
"""

from __future__ import annotations

import asyncio
import logging
import re
import ssl
import time
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import lru_cache
from typing import Any, TypeVar
from xml.etree import ElementTree

import aiohttp

from utils.news_events import Event, Headline, group_events
from utils.news_sources import FEEDS, feed_outlet, is_trusted, source_name
from utils.web_search import (
    USER_AGENT,
    _clean_text,
    _domain,
    _normalise_url,
    fetch_article_text,
)

log = logging.getLogger(__name__)
_Found = TypeVar("_Found")

SUMMARY_LIMIT = 600
BODY_LIMIT = 1800
# Some feeds hold whole articles. This many characters of them are enough for
# the part that is kept, and cleaning up all of it takes a small host long.
_CODE_LIMIT = 20_000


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
    # The topic of the feed it came from, which is a hint and nothing more.
    hint: str = ""
    # How many outlets were found telling this story, linked here or not.
    carried_by: int = 1
    # The address of the picture its feed names, if there is one.
    picture: str = ""

    @property
    def trust_url(self) -> str:
        return self.publisher_url or self.url

    @property
    def outlet_count(self) -> int:
        """How many trusted outlets carried this story.

        The prominence signal: a story several independent newsrooms ran is a
        major story, which is exactly what the digest is meant to surface.
        """
        return max(self.carried_by, 1 + len(self.extra_urls))

    @property
    def age_hours(self) -> float:
        if self.published_at is None:
            return 999.0
        delta = datetime.now(timezone.utc) - self.published_at
        return max(0.0, delta.total_seconds() / 3600.0)

    @property
    def best_material(self) -> str:
        """What there is to write the explanation from, the longest first."""
        return max(self.body, self.summary, key=len)

    @property
    def best_text(self) -> str:
        """What gets posted. The article itself is only ever material: without
        a rewrite, readers get the outlet's own short summary."""
        return self.rewritten or self.summary or _first_sentences(self.body, 280)


def _first_sentences(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: end + 1] if end > 60 else cut.rsplit(" ", 1)[0] + "…"


@dataclass(slots=True)
class TopicSpec:
    """How one debate topic is sourced and recognised."""

    key: str
    heading: str
    # A Google News search for topics it has no section for.
    query: str = ""
    # Little happens here on a single day, so the last few days count as new.
    slow: bool = False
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

    @property
    def forum(self) -> str:
        """The name of the debate forum about this topic."""
        return self.heading.casefold().replace(" ", "-")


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

# The part of them that means a crime or an accident wherever it stands. "Fire",
# "crash" and "death" do not: markets crash, and stars die.
_CRIME = (
    "murder", "stabbed", "stabbing", "shooting", "assault", "robbery", "burglary", "collision", "manhunt",
    "body found", "inquest", "funeral", "arrested", "house fire", "critical condition",
)

TOPICS: tuple[TopicSpec, ...] = (
    TopicSpec(
        'politics', 'POLITICS AND GOVERNMENT',
        google_topics=('NATION', 'WORLD'),
        include=(
            'election', 'parliament', 'congress', 'senate', 'mp', 'mps',
            'minister', 'prime minister', 'president', 'chancellor',
            'cabinet', 'government', 'policy', 'legislation', 'bill',
            'law passed', 'vote', 'voters', 'ballot', 'referendum',
            'campaign', 'party', 'labour', 'conservative', 'democrat',
            'republican', 'lawmaker', 'veto', 'coalition', 'downing street',
            'white house', 'budget', 'manifesto', 'reshuffle',
            'constituency', 'devolution',
            'governor', 'mayor', 'senator', 'congressional', 'opposition',
            'parliamentary', 'presidential', 'electoral', 'poll',
            'impeachment', 'shutdown', 'executive order', 'coup', 'junta',
            'premier', 'lok sabha', 'bjp', 'gop',
        ),
        exclude=_INCIDENT + ('match', 'goal', 'league', 'film', 'album'),
    ),
    TopicSpec(
        'law', 'LAW AND JUSTICE',
        query='"court ruling" OR "supreme court" OR "trial verdict" OR lawsuit OR sentenced OR convicted',
        include=(
            'court', 'trial', 'judge', 'jury', 'verdict', 'sentenced',
            'sentencing', 'convicted', 'conviction', 'acquitted', 'lawsuit',
            'sued', 'prosecutor', 'prosecution', 'appeal', 'appeals court',
            'supreme court', 'high court', 'tribunal', 'legal challenge',
            'ruling', 'ruled', 'plea', 'charges filed', 'indicted',
            'injunction', 'settlement', 'barrister', 'attorney general',
            'human rights case', 'extradition',
            'lawyer', 'prison', 'jail', 'jailed', 'guilty', 'sentence', 'sue',
            'lawsuits', 'legal', 'unconstitutional', 'constitutional',
            'war crimes', 'justice department', 'bail', 'parole',
            'death penalty', 'magistrate', 'defendant', 'testimony',
        ),
        exclude=(
            'match', 'goal', 'league', 'album', 'box office',
        ),
    ),
    TopicSpec(
        'economics', 'ECONOMICS AND BUSINESS',
        google_topics=('BUSINESS',),
        include=(
            'economy', 'economic', 'market', 'markets', 'stocks', 'shares',
            'inflation', 'recession', 'gdp', 'trade', 'tariff', 'tariffs',
            'exports', 'imports', 'business', 'company', 'firm', 'earnings',
            'profit', 'losses', 'jobs', 'unemployment', 'wages', 'salary',
            'bank', 'central bank', 'interest rate', 'investment',
            'investors', 'merger', 'takeover', 'bankruptcy', 'startup',
            'ipo', 'currency', 'oil price', 'housing market',
            'cost of living',
            'economist', 'federal reserve', 'imf', 'world bank', 'opec', 'oil',
            'crude', 'dollar', 'rupee', 'wall street', 'nasdaq', 'sensex',
            'bond', 'debt', 'deficit', 'layoffs', 'revenue', 'sales',
            'consumer', 'retail', 'mortgage', 'tax', 'supply chain', 'factory',
            'manufacturing',
        ),
        exclude=_CRIME + ('match', 'goal', 'league'),
    ),
    TopicSpec(
        'philosophy', 'PHILOSOPHY AND ETHICS',
        query='ethics OR "ethical debate" OR bioethics OR "moral question" OR "assisted dying"',
        slow=True,
        include=(
            'ethics', 'ethical', 'ethicist', 'moral', 'morality',
            'bioethics', 'philosophy', 'philosopher', 'philosophical',
            'moral dilemma', 'right to die', 'assisted dying',
            'consciousness', 'free will', 'utilitarian', 'moral question',
            'ethics committee',
            'ethically', 'euthanasia', 'stoicism', 'kant', 'nietzsche',
            'plato', 'socrates', 'aristotle', 'animal rights',
            'meaning of life', 'thought experiment',
        ),
    ),
    TopicSpec(
        'religion', 'RELIGION AND BELIEF',
        query='religion OR church OR mosque OR temple OR "religious freedom" OR "faith leaders"',
        slow=True,
        include=(
            'religion', 'religious', 'faith', 'church', 'mosque', 'temple',
            'synagogue', 'gurdwara', 'cathedral', 'pope', 'vatican',
            'bishop', 'archbishop', 'priest', 'imam', 'rabbi', 'monk',
            'clergy', 'christian', 'muslim', 'islam', 'hindu', 'buddhist',
            'jewish', 'sikh', 'worship', 'prayer', 'pilgrimage', 'scripture',
            'theology', 'atheist', 'secular',
            'cardinal', 'catholic', 'protestant', 'evangelical', 'pastor',
            'ramadan', 'eid', 'hajj', 'mecca', 'diwali', 'hanukkah',
            'passover', 'easter', 'bible', 'quran', 'torah', 'blasphemy',
            'sermon', 'nun', 'monastery', 'shrine',
        ),
    ),
    TopicSpec(
        'science', 'SCIENCE AND TECHNOLOGY',
        google_topics=('SCIENCE', 'TECHNOLOGY'),
        include=(
            'research', 'researchers', 'study', 'scientists', 'scientific',
            'discovery', 'experiment', 'laboratory', 'space', 'nasa',
            'spacecraft', 'satellite', 'rocket', 'telescope', 'astronomy',
            'physics', 'chemistry', 'biology', 'genome', 'dna', 'quantum',
            'technology', 'software', 'hardware', 'chip', 'semiconductor',
            'smartphone', 'app', 'internet', 'cyber', 'hacking',
            'data breach', 'robot', 'engineering', 'innovation',
            'scientist', 'astronaut', 'moon', 'mars', 'planet', 'asteroid',
            'comet', 'galaxy', 'black hole', 'dinosaur', 'evolution', 'gene',
            'crispr', 'spacex', 'lunar', 'orbit', 'iphone', 'cyberattack',
            'hacker',
        ),
        exclude=_CRIME,
    ),
    TopicSpec(
        'ai', 'ARTIFICIAL INTELLIGENCE',
        google_topics=('TECHNOLOGY',),
        include=(
            'artificial intelligence', 'ai model', 'ai system', 'ai tool',
            'chatbot', 'openai', 'anthropic', 'deepmind', 'chatgpt',
            'claude', 'gemini', 'llm', 'large language model',
            'machine learning', 'neural network', 'deepfake',
            'generative ai', 'algorithm', 'automation', 'self-driving',
            'ai', 'nvidia', 'agi', 'superintelligence', 'xai', 'grok',
            'deepseek', 'copilot', 'ai models', 'ai chip',
        ),
    ),
    TopicSpec(
        'environment', 'ENVIRONMENT AND CLIMATE',
        google_topics=('SCIENCE',),
        include=(
            'climate', 'climate change', 'global warming', 'emissions',
            'carbon', 'net zero', 'pollution', 'plastic', 'wildlife',
            'species', 'endangered', 'biodiversity', 'conservation',
            'deforestation', 'rainforest', 'ecosystem', 'renewable',
            'solar power', 'wind farm', 'fossil fuel', 'flooding', 'flood',
            'drought', 'wildfire', 'heatwave', 'hurricane', 'cyclone',
            'earthquake', 'glacier', 'sea level', 'recycling',
            'warming', 'emission', 'coal', 'oil spill', 'air quality', 'smog',
            'typhoon', 'storm', 'monsoon', 'volcano', 'eruption', 'tsunami',
            'quake', 'landslide', 'tornado', 'blizzard', 'coral', 'whale',
            'fossil fuels',
        ),
    ),
    TopicSpec(
        'health', 'HEALTH AND MEDICINE',
        google_topics=('HEALTH',),
        include=(
            'health', 'healthcare', 'hospital', 'nhs', 'doctor', 'doctors',
            'nurse', 'patient', 'patients', 'disease', 'virus', 'infection',
            'outbreak', 'epidemic', 'pandemic', 'vaccine', 'vaccination',
            'cancer', 'diabetes', 'dementia', 'medicine', 'drug trial',
            'treatment', 'surgery', 'mental health', 'therapy', 'diagnosis',
            'obesity', 'antibiotic', 'clinical trial', 'who warns',
            'measles', 'flu', 'covid', 'ebola', 'cholera', 'mpox', 'polio',
            'dengue', 'malaria', 'tuberculosis', 'hiv', 'alzheimer',
            'abortion', 'opioid', 'weight loss', 'medication', 'fda', 'cdc',
            'surgeon', 'medical',
        ),
    ),
    TopicSpec(
        'history', 'HISTORY',
        query='archaeology OR "archaeological discovery" OR "ancient excavation" OR "declassified documents"',
        slow=True,
        include=(
            'archaeology', 'archaeologist', 'archaeological', 'excavation',
            'excavated', 'ancient', 'artefact', 'artifact', 'fossil',
            'historian', 'historical', 'medieval', 'roman', 'viking',
            'egyptian', 'prehistoric', 'tomb', 'ruins', 'manuscript',
            'heritage', 'declassified', 'anniversary of', 'centuries old',
            'shipwreck', 'museum collection',
            'bronze age', 'iron age', 'stone age', 'neolithic', 'mummy',
            'pharaoh', 'inscription', 'world war ii', 'second world war',
            'first world war', 'holocaust', 'skeleton', 'burial', 'unearthed',
            'relic', 'civilisation', 'civilization',
        ),
    ),
    TopicSpec(
        'education', 'EDUCATION',
        query='schools OR universities OR students OR "education policy" OR exams',
        include=(
            'school', 'schools', 'pupils', 'university', 'universities',
            'student', 'students', 'teacher', 'teachers', 'classroom',
            'curriculum', 'exam', 'exams', 'gcse', 'a-level', 'ofsted',
            'tuition fees', 'degree', 'graduate', 'college', 'headteacher',
            'education', 'literacy', 'apprenticeship', 'nursery',
            'campus', 'professor', 'academic', 'scholarship', 'syllabus',
            'higher education', 'student loan', 'schooling', 'kindergarten',
        ),
        exclude=_CRIME,
    ),
    TopicSpec(
        'international', 'INTERNATIONAL RELATIONS',
        google_topics=('WORLD',),
        include=(
            'united nations', 'un security council', 'treaty', 'summit',
            'diplomatic', 'diplomacy', 'embassy', 'ambassador', 'sanctions',
            'foreign minister', 'foreign secretary', 'nato',
            'european union', 'alliance', 'ceasefire', 'peace talks',
            'peace deal', 'war', 'troops', 'military', 'invasion',
            'border dispute', 'refugees', 'aid convoy', 'peacekeepers',
            'bilateral', 'trade deal', 'geneva', 'brussels',
            'un', 'gaza', 'ukraine', 'hostages', 'missile', 'airstrike',
            'air strike', 'drone', 'army', 'soldiers', 'rebels', 'militants',
            'militia', 'hezbollah', 'hamas', 'houthi', 'kremlin', 'pentagon',
            'nuclear', 'envoy', 'g7', 'g20', 'brics', 'asean', 'african union',
        ),
        exclude=('star wars', 'trade war', 'box office', 'trailer', 'album', 'league', 'world cup'),
    ),
    TopicSpec(
        'society', 'SOCIETY AND CULTURE',
        google_topics=('NATION',),
        include=_INCIDENT + (
            'community', 'social', 'society', 'inequality', 'poverty',
            'homeless', 'housing', 'immigration', 'migrants', 'asylum',
            'protest', 'protesters', 'strike', 'charity', 'volunteers',
            'welfare', 'benefits', 'discrimination', 'racism', 'gender',
            'lgbt', 'disability', 'family', 'culture', 'tradition', 'crime',
            'knife crime', 'antisocial', 'disorder', 'neighbourhood',
            'census', 'marriage', 'divorce', 'youth', 'elderly', 'gun control',
            'hate crime',
        ),
        exclude=(
            'match', 'goal', 'league', 'box office',
        ),
    ),
    TopicSpec(
        'sports', 'SPORTS',
        google_topics=('SPORTS',),
        include=(
            'football', 'cricket', 'tennis', 'rugby', 'golf', 'boxing',
            'olympics', 'olympic', 'athletics', 'swimming', 'cycling',
            'formula 1', 'f1', 'premier league', 'champions league',
            'world cup', 'match', 'fixture', 'goal', 'goals', 'striker',
            'manager', 'coach', 'squad', 'transfer', 'tournament',
            'championship', 'title race', 'player', 'wicket', 'innings',
            'nfl', 'nba', 'mlb', 'nhl', 'ipl', 'fifa', 'uefa', 't20',
            'test series', 'quarterback', 'touchdown', 'playoff', 'super bowl',
            'grand slam', 'wimbledon', 'ashes', 'semi-final', 'semifinal',
            'grand prix', 'marathon', 'medal', 'paralympic', 'ufc',
        ),
    ),
    TopicSpec(
        'entertainment', 'ENTERTAINMENT AND MEDIA',
        google_topics=('ENTERTAINMENT',),
        include=(
            'film', 'movie', 'cinema', 'box office', 'director', 'actor',
            'actress', 'music', 'album', 'single', 'song', 'singer', 'band',
            'concert', 'tour dates', 'festival', 'television', 'tv series',
            'drama series', 'documentary', 'netflix', 'bbc one', 'streaming',
            'celebrity', 'award', 'awards', 'oscar', 'bafta', 'grammy',
            'theatre', 'podcast', 'video game',
            'trailer', 'sequel', 'hollywood', 'bollywood', 'disney', 'spotify',
            'emmy', 'golden globe', 'rapper', 'comedian', 'tv show',
            'premiere', 'k-pop', 'playstation', 'xbox', 'nintendo', 'broadway',
        ),
    ),
)

TOPICS_BY_KEY = {spec.key: spec for spec in TOPICS}


# ---------------------------------------------------------------------------
# Parsing -- pure, so it can be tested against fixtures without a network
# ---------------------------------------------------------------------------

def _parse_date(raw: str | None) -> datetime | None:
    """Both spellings in use: "Thu, 31 Dec 2026 10:00:00 GMT" and "2026-12-31T10:00:00Z"."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


# Google News appends " - Publisher" to every headline.
_GNEWS_SUFFIX = re.compile(r"\s+-\s+[^-]{2,40}$")
_GNEWS_LINE = re.compile(r"<a [^>]*>(.*?)</a>(?:\s|&nbsp;|\xa0)*<font[^>]*>(.*?)</font>", re.DOTALL)

# Lines that feeds add under a summary.
_FILLER = re.compile(
    r"\s*(?:the post .{0,250}? (?:appeared first|first appeared) on .{0,80}|continue reading\W*.{0,80}"
    r"|read (?:more|the full (?:story|article))\b.{0,60}|\[?(?:…|\.\.\.)\]?)\s*$",
    re.IGNORECASE,
)

# Things in a news feed that are not news.
_NOT_NEWS_TITLE = re.compile(
    r"^(?:watch|video|listen|podcast|photos?|in pictures|pictures of|quiz|opinion|editorial|letters?|review|recipe"
    r"|live|live updates|live blog|as it happened|sponsored|cartoon|obituary|briefing|newsletter)\b\s*[:|–—-]"
    r"|\b(?:horoscopes?|crossword|wordle|sudoku|connections hints|gift guide|promo codes?|coupons?|best deals"
    r"|how to watch|where to watch|live stream|what to watch|week in pictures|photos of the (?:day|week)"
    r"|morning briefing|evening briefing|newsletter|as it happened|live updates|– live|- live)\b"
    r"|\bbest .{3,40} deals\b",
    re.IGNORECASE,
)
_NOT_NEWS_LINK = re.compile(
    r"/(?:videos?|opinions?|commentisfree|op-ed|podcasts?|audio|gallery|galleries|picture-?gallery|in-pictures|ng-interactive"
    r"|live|live-news|live-updates|crosswords?|horoscopes?|recipes?|shopping|coupons?|underscored|sponsored|quiz(?:zes)?"
    r"|newsletters?|advertorial|partner-content|paid-content)/",
    re.IGNORECASE,
)


def _plain(code: str) -> str:
    """The words of a summary or an article, without the "read more" at its end."""
    if len(code) > _CODE_LIMIT:
        code = code[:_CODE_LIMIT].rpartition("<")[0] or code[:_CODE_LIMIT]
    text = _clean_text(code)
    return text[:-400] + _FILLER.sub("", text[-400:])


def is_news(title: str, url: str) -> bool:
    """Whether an entry is a news story, and not a video, a quiz or somebody's opinion."""
    return not _NOT_NEWS_TITLE.search(title) and not _NOT_NEWS_LINK.search(url)


def _read_xml(xml_text: str) -> ElementTree.Element | None:
    try:
        return ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        pass
    # Some feeds hold a bare "&" or an invisible control character.
    repaired = re.sub(r"&(?!#?\w{1,10};)", "&amp;", re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xml_text)).lstrip("\ufeff \r\n\t")
    try:
        return ElementTree.fromstring(repaired)
    except ElementTree.ParseError:
        log.debug("Feed payload was not valid XML")
        return None


_PICTURE_FILE = re.compile(r"\.(?:jpe?g|png|webp)(?:$|\?)", re.IGNORECASE)
# <media:title> and <itunes:summary> describe a picture or a sound file.
_OTHER_KINDS = ("http://search.yahoo.com/mrss", "http://www.itunes.com/", "https://www.itunes.com/")


def _parts(entry: ElementTree.Element) -> dict[str, ElementTree.Element]:
    """An entry's parts by plain name, whichever format the feed is written in."""
    parts: dict[str, ElementTree.Element] = {}
    for child in entry:
        space, _, name = child.tag.rpartition("}") if isinstance(child.tag, str) else ("", "", "")
        if not name or space.lstrip("{").startswith(_OTHER_KINDS):
            continue
        if name == "news":  # a news sitemap keeps title and date one level down
            parts.update({part: found for part, found in _parts(child).items() if part not in parts})
        elif name == "link" and child.get("href"):
            if child.get("rel", "alternate") == "alternate":
                parts.setdefault("href", child)
        elif name not in parts or not (parts[name].text or "").strip():
            parts[name] = child
    return parts


def _picture_of(entry: ElementTree.Element) -> str:
    """The widest picture a feed names for a story."""
    widest, address = -1, ""
    for part in entry.iter():
        name = part.tag.rpartition("}")[2] if isinstance(part.tag, str) else ""
        url = (part.get("url") or "").strip()
        kind = part.get("type") or part.get("medium") or ""
        is_picture = name == "thumbnail" or (
            name in ("content", "enclosure")
            and (kind.startswith("image") or (not kind and _PICTURE_FILE.search(url) is not None))
        )
        if is_picture and url.startswith("http"):
            width = part.get("width") or ""
            size = int(width) if width.isdecimal() else 0
            if size > widest:
                widest, address = size, url
    return address


def parse_feed(xml_text: str, *, default_source: str = "", limit: int = 25,
               strip_suffix: bool = False, hint: str = "") -> list[NewsStory]:
    """Read a feed into stories.

    Outlets publish in different formats: RSS, the older RDF, Atom, and news
    sitemaps, which have headlines without summaries. ``strip_suffix`` is for
    Google News, whose headlines end in the publisher and whose descriptions
    are lists of other headlines.
    """
    root = _read_xml(xml_text) if xml_text else None
    if root is None:
        return []

    stories: list[NewsStory] = []
    for entry in root.iter():
        if not isinstance(entry.tag, str) or entry.tag.rpartition("}")[2] not in ("item", "entry", "url"):
            continue
        parts = _parts(entry)

        def text(*names: str) -> str:
            found = (("".join(parts[name].itertext())).strip() for name in names if name in parts)
            return next((value for value in found if value), "")

        link = text("link") or (parts["href"].get("href") or "" if "href" in parts else "") or text("loc")
        if not link.startswith("http"):
            link = text("guid", "id")
        url = _normalise_url(link) if link.startswith("http") else ""
        title = _clean_text(text("title"))
        if not url or not title:
            continue
        if strip_suffix:
            title = _GNEWS_SUFFIX.sub("", title).strip() or title
        source_el = parts.get("source")
        source = (_clean_text(source_el.text) if source_el is not None else "") or default_source or _domain(url)
        publisher_url = (source_el.get("url") or "").strip() if source_el is not None else ""

        summary = body = ""
        if not strip_suffix:
            summary = _plain(text("description", "summary"))
            body = _plain(text("encoded", "content"))
            if len(summary) < 40:
                summary = _first_sentences(body, SUMMARY_LIMIT)
        stories.append(NewsStory(
            title=title, url=url, source=source, summary=_first_sentences(summary, SUMMARY_LIMIT),
            body=body[:BODY_LIMIT] if len(body) > len(summary) else "",
            published_at=_parse_date(text("pubDate", "published", "date", "publication_date", "updated")),
            publisher_url=publisher_url if strip_suffix else "", hint=hint, picture=_picture_of(entry),
        ))
        if len(stories) >= limit:
            break
    return stories


def parse_coverage(xml_text: str, *, limit: int = 40) -> list[list[Headline]]:
    """Which outlets tell the same story, out of a Google News page.

    Every entry comes with a list of the same story's headlines elsewhere.
    """
    root = _read_xml(xml_text) if xml_text else None
    groups: list[list[Headline]] = []
    for item in (root.iter("item") if root is not None else ()):
        title = _GNEWS_SUFFIX.sub("", _clean_text(item.findtext("title"))).strip()
        group = [Headline(title, _clean_text(item.findtext("source")))] if title else []
        for headline, outlet in _GNEWS_LINE.findall(item.findtext("description") or ""):
            line = Headline(_clean_text(headline), _clean_text(outlet))
            if line.title and line.title != title:
                group.append(line)
        if group:
            groups.append(group)
        if len(groups) >= limit:
            break
    return groups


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


@lru_cache(maxsize=64)
def _terms(terms: tuple[str, ...]) -> tuple[frozenset[str], tuple[str, ...]]:
    """A topic's single words, and its phrases of several words."""
    return frozenset(term for term in terms if " " not in term), tuple(term for term in terms if " " in term)


def score_topic(story: NewsStory, spec: TopicSpec,
                text: tuple[set[str], set[str], str] | None = None) -> int:
    """How strongly a story belongs to one topic.

    A hit in the headline is worth more than one in the summary, because a
    headline names its subject while a summary may only mention it in passing.
    An excluded term vetoes the topic outright rather than subtracting, which
    is what keeps a road accident out of politics however many political words
    its summary happens to contain.
    """
    title_words, all_words, blob = text or _text_of(story)
    words, phrases = _terms(spec.exclude)
    if not words.isdisjoint(all_words) or any(phrase in blob for phrase in phrases):
        return 0

    words, phrases = _terms(spec.include)
    score = 2 * len(words & title_words) + len(words & all_words)  # a headline's words are in both
    for phrase in phrases:
        if phrase in blob:
            score += 3 if phrase in story.title.casefold() else 1
    if story.hint == spec.key:
        score += _HINT_WORTH.get(spec.key, 3)
    return score


# An outlet's sports or climate page holds nothing else, so coming from there
# is enough. Its politics, world and home news pages carry a bit of everything,
# which is how house fires once ended up under politics.
_HINT_WORTH = {"politics": 1, "society": 1, "international": 1, "economics": 2}

# A story must clear this to be filed anywhere. One passing word in a summary
# is not enough to call something a politics story.
MIN_TOPIC_SCORE = 3
# How many days back a topic looks in which little happens.
SLOW_TOPIC_DAYS = 3


def classify_event(event: Event, specs: tuple[TopicSpec, ...] = ()) -> tuple[str, float]:
    """What a piece of news is about, by what all its tellings say together.

    Returns ``(topic_key, score)``, or ``("", 0)`` when nothing fits. Scoring
    against every topic and taking the best is the point: the alternative --
    accepting whatever a section feed hands over -- is what put house fires
    under politics.
    """
    tellings = [(story, _text_of(story)) for story in event.stories[:12]]
    best_key, best_score = "", 0.0
    for spec in specs or TOPICS:
        score = sum(score_topic(story, spec, text) for story, text in tellings) / max(len(tellings), 1)
        if score > best_score:
            best_key, best_score = spec.key, score
    # Several outlets agreeing on a little is as good as one saying it clearly.
    needed = MIN_TOPIC_SCORE if len(tellings) < 3 else MIN_TOPIC_SCORE - 1
    return (best_key, best_score) if best_score >= needed else ("", 0.0)


def classify_story(story: NewsStory, specs: tuple[TopicSpec, ...] = ()) -> tuple[str, float]:
    """The same for a single story."""
    return classify_event(Event(stories=[story]), specs)


def matches_topic(story: NewsStory, spec: TopicSpec) -> bool:
    """Whether a story is a plausible member of one topic."""
    return score_topic(story, spec) >= MIN_TOPIC_SCORE


def file_events(events: list[Event], *, max_age_hours: int = 24) -> dict[str, list[Event]]:
    """Put every event under the one topic it is about, the biggest news first."""
    filed: dict[str, list[Event]] = {}
    for event in events:
        key, _score = classify_event(event)
        if not key:
            continue
        days = SLOW_TOPIC_DAYS if TOPICS_BY_KEY[key].slow else 1
        if event.age_hours <= max_age_hours * days:
            filed.setdefault(key, []).append(event)
    for found in filed.values():
        found.sort(key=lambda event: (event.size, -event.age_hours), reverse=True)
    return filed


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

GOOGLE_NEWS_RSS = "https://news.google.com/rss/search"
GOOGLE_NEWS_TOP = "https://news.google.com/rss"
GOOGLE_NEWS_TOPIC = "https://news.google.com/rss/headlines/section/topic"

# Google News regional editions. Each ranks the world as its own country sees
# it, so what is big is asked in several of them.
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
# The editions whose topic pages are read as well.
POOL_REGIONS: tuple[tuple[str, str], ...] = (
    ("US", "en-US"), ("GB", "en-GB"), ("IN", "en-IN"), ("AU", "en-AU"),
)


@dataclass(slots=True)
class FeedCheck:
    """Whether one feed answered, for /news sources."""

    outlet: str
    url: str
    stories: int = 0
    problem: str = ""


@dataclass(slots=True)
class News:
    """What one round of reading brought in."""

    stories: list[NewsStory]
    coverage: list[list[Headline]]
    feeds: list[FeedCheck]
    google_pages: int = 0  # how many of the Google News pages answered

    def silent(self) -> dict[str, str]:
        """The outlets without a single working feed, and why."""
        heard = {feed.outlet for feed in self.feeds if not feed.problem}
        return {
            feed.outlet: feed.problem
            for feed in sorted(self.feeds, key=lambda feed: feed.outlet) if feed.problem and feed.outlet not in heard
        }


def news_session() -> aiohttp.ClientSession:
    """Many outlets at once, but never more than a few requests to one of them."""
    connector = aiohttp.TCPConnector(ssl=ssl.create_default_context(), limit=24, limit_per_host=4)
    return aiohttp.ClientSession(connector=connector)


NO_ANSWER, NOTHING_IN_IT = "no answer in time", "no stories in it"
# How many pages are read at once. With many more, a small host falls behind,
# and then even a site that answers quickly looks as if it did not.
AT_ONCE = 16
# This many seconds after the start, no further page is asked for.
READ_SECONDS = 240


class _Reader:
    """Reads pages, a few at a time, and gives each of them its full time.

    The session has a queue of its own, but there the waiting counts as part of
    a request's time. With 231 feeds sent off together, the last ones ran out of
    time before the site was even asked, mostly those of outlets with many feeds.
    """

    def __init__(self, session: aiohttp.ClientSession, until: float, *, per_site: int = 3, seconds: float = 20) -> None:
        self._session = session
        self._until = until
        self._timeout = aiohttp.ClientTimeout(total=seconds)
        self._turns = asyncio.Semaphore(AT_ONCE)
        self._sites: defaultdict[str, asyncio.Semaphore] = defaultdict(lambda: asyncio.Semaphore(per_site))

    async def read(self, url: str, parse: Callable[[str], list[_Found]],
                   params: dict[str, str] | None = None) -> tuple[list[_Found], str]:
        """What ``parse`` finds in a page, and what went wrong if that is nothing.

        A page keeps its turn until it is worked through. So a slow host does
        not go on loading pages while the ones it already has pile up.
        """
        async with self._sites[_domain(url)], self._turns:
            if time.monotonic() > self._until:
                return [], NO_ANSWER
            text, problem = await self._text(url, params)
            if problem:
                return [], problem
            try:
                found = await asyncio.to_thread(parse, text)
            except Exception:  # one odd page must not cost the whole digest
                log.warning("Cannot read what %s sent", url, exc_info=True)
                found = []
            return found, "" if found else NOTHING_IN_IT

    async def _text(self, url: str, params: dict[str, str] | None) -> tuple[str, str]:
        try:
            async with self._session.get(
                url,
                params=params,
                headers={
                    "User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9",
                    "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8",
                },
                timeout=self._timeout,
                allow_redirects=True,
            ) as resp:
                if resp.status != 200:
                    return "", f"HTTP {resp.status}"
                return await resp.text(errors="ignore"), ""
        except asyncio.TimeoutError:
            return "", NO_ANSWER
        except (aiohttp.ClientError, OSError, UnicodeError, LookupError, ValueError) as exc:
            return "", type(exc).__name__


def _may_answer_later(problem: str) -> bool:
    """Whether a second try makes sense. A site that turns the bot away (403)
    or has no such page (404) will do the same again."""
    refused = problem.startswith("HTTP 4") and problem not in ("HTTP 408", "HTTP 425", "HTTP 429")
    return bool(problem) and problem != NOTHING_IN_IT and not refused


async def _read_feed(reader: _Reader, url: str, hint: str) -> tuple[FeedCheck, list[NewsStory]]:
    outlet = feed_outlet(url)

    def news_in(text: str) -> list[NewsStory]:
        stories = filter_trusted(parse_feed(text, default_source=outlet, limit=40, hint=hint))
        return [story for story in stories if is_news(story.title, story.url)]

    stories, problem = await reader.read(url, news_in)
    return FeedCheck(outlet, url, len(stories), problem), stories


async def _read_coverage(reader: _Reader, url: str, params: dict[str, str]) -> tuple[FeedCheck, list[list[Headline]]]:
    groups, problem = await reader.read(url, parse_coverage, params)
    return FeedCheck("Google News", url, len(groups), problem), groups


async def read_news(session: aiohttp.ClientSession, *, max_age_hours: int = 24) -> News:
    """Read every feed, and ask Google News which stories are carried widely."""
    def edition(country: str, language: str) -> dict[str, str]:
        return {"hl": language, "gl": country, "ceid": f"{country}:en"}

    sections = sorted({topic for spec in TOPICS for topic in spec.google_topics})
    pages: list[tuple[str, dict[str, str]]] = [(GOOGLE_NEWS_TOP, edition(*region)) for region in NEWS_REGIONS]
    pages += [(f"{GOOGLE_NEWS_TOPIC}/{topic}", edition(*region)) for region in POOL_REGIONS for topic in sections]
    pages += [
        (GOOGLE_NEWS_RSS, {"q": f"when:{max_age_hours}h {spec.query}", **edition("US", "en-US")})
        for spec in TOPICS if not spec.google_topics
    ]
    wanted: list[tuple[Any, str, Any]] = [
        (_read_feed, url, hint) for hint, urls in FEEDS.items() for url in urls
    ]
    feed_count = len(wanted)
    wanted += [(_read_coverage, url, params) for url, params in pages]

    started = time.monotonic()
    reader = _Reader(session, started + READ_SECONDS)
    found = list(await asyncio.gather(*(read(reader, url, about) for read, url, about in wanted)))
    late = [number for number, (check, _content) in enumerate(found) if _may_answer_later(check.problem)]
    if late:
        # The rush is over now. Whoever did not answer gets more time, and one request at a time.
        reader = _Reader(session, started + READ_SECONDS, per_site=1, seconds=30)
        again = await asyncio.gather(*(read(reader, url, about) for read, url, about in (wanted[n] for n in late)))
        for number, answer in zip(late, again):
            found[number] = answer

    seen: set[str] = set()
    stories: list[NewsStory] = []
    for _check, content in found[:feed_count]:
        for story in content:
            if story.url not in seen:
                seen.add(story.url)
                stories.append(story)
    stories = filter_fresh(stories, max_age_hours=max_age_hours * SLOW_TOPIC_DAYS)
    coverage = [groups for _check, groups in found[feed_count:] if groups]
    unread = next((f" ({check.problem})" for check, _groups in found[feed_count:] if check.problem), "")
    news = News(stories, [group for page in coverage for group in page],
                [check for check, _content in found[:feed_count]], len(coverage))
    log.info(
        "Read %d of %d news feeds and %d of %d Google News pages%s in %.0f seconds: %d stories from %d outlets%s",
        sum(not check.problem for check in news.feeds), feed_count, len(coverage), len(pages), unread,
        time.monotonic() - started, len(stories), len({story.source for story in stories}),
        "".join(f"{', ' if n else '. Nothing from '}{outlet} ({problem})"
                for n, (outlet, problem) in enumerate(news.silent().items())),
    )
    return news


def find_events(news: News, *, exclude_urls: set[str]) -> list[Event]:
    """What happened, biggest first, without what was posted before."""
    return group_events([story for story in news.stories if story.url not in exclude_urls], news.coverage)


# Enough to explain a story from. A summary of one line is not.
ENOUGH_MATERIAL = 350


async def write_out(session: aiohttp.ClientSession, event: Event, lead: NewsStory) -> bool:
    """Collect enough text to explain an event from. False if there is none."""
    if len(lead.best_material) < ENOUGH_MATERIAL:
        body, _final_url = await fetch_article_text(session, lead.url, max_chars=BODY_LIMIT)
        if len(body) > len(lead.best_material):
            lead.body = body
    if len(lead.best_material) < ENOUGH_MATERIAL:
        told = [f"{story.source}: {story.best_material}" for story in event.others(lead, 4) if story.best_material]
        if told:
            lead.body = "\n".join([f"{lead.source}: {lead.best_material}", *told])[:BODY_LIMIT]
    return len(lead.best_material) >= 60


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
