"""Finds out which outlets are telling the same piece of news.

A story that thirty newsrooms run is big news, and a story one newsroom runs
usually is not. No outlet says so itself, so it is worked out here: headlines
that share enough rare words are taken to be about the same event, and the
event counts how many different outlets are telling it.

Everything in this module is plain calculation on text, without any requests.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Iterable

from utils.news_sources import KNOWN_OUTLETS, is_paywalled, outlet_key, source_tier

if TYPE_CHECKING:
    from utils.news_feeds import NewsStory

# Two texts are the same news from this similarity on (0 to 1). Chosen by trying
# values on 7,000 headlines that Google News had sorted into stories: lower
# mixes stories up, higher splits one story into several.
SAME_EVENT = 0.28
# A headline that comes back almost word for word was posted before.
SAME_HEADLINE = 0.72

_WORD = re.compile(r"\d+(?:[.,]\d+)*|[^\W_]+(?:['’][^\W_]+)?")
# What newsrooms call the same thing.
_SAME_WORD = {
    "earthquake": "quake", "dead": "die", "death": "die", "died": "die", "dies": "die", "dying": "die",
    "killed": "die", "kill": "die", "kills": "die", "killing": "die", "britain": "uk", "british": "uk",
    "america": "american", "pm": "minister", "premier": "minister", "judge": "court", "wildfire": "fire",
    "blaze": "fire", "jailed": "prison", "jail": "prison", "imprisoned": "prison", "probe": "investigation",
    "investigate": "investigation", "investigates": "investigation", "talks": "negotiation", "negotiations": "negotiation",
    "vaccination": "vaccine", "ukrainian": "ukraine", "russian": "russia", "israeli": "israel", "iranian": "iran",
    "chinese": "china", "indian": "india", "french": "france", "german": "germany", "japanese": "japan",
}
_COMMON = frozenset("""
a about after again against all also am amid an and any are around as at back be because been before being
between both but by can could day days did do does down during each even ever first for from get gets getting go
goes going got had has have he her here hers him his how if in inside into is it its just last latest let like
live made make makes making may me might more most much must my near need new news next no not now of off on once
one only or other our out over own part people per put report reports reported s said same say saying says see set
she should show shows since so some still such take takes than that the their them then there these they thing
things this those three through time times to today together told tonight too top two under until up update updates
us use used very via video want wants was watch way we week weeks well were what when where which while who whom
whose why will with without year years yesterday yet you your
monday tuesday wednesday thursday friday saturday sunday
january february march april june july august september october november december
""".split())


def words_of(text: str) -> list[str]:
    """The telling words of a text, cut down so that "strikes" meets "strike"."""
    return [telling for word in _WORD.findall(text.casefold()) if (telling := _telling(word))]


@lru_cache(maxsize=20_000)
def _telling(word: str) -> str:
    """The form a word is compared in, or nothing if it says nothing about the subject."""
    word = re.sub(r"['’]s?$|['’]", "", word)
    return "" if len(word) < 2 or word in _COMMON else _stem(_SAME_WORD.get(word, word))


def _stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    if len(word) > 6 and word.endswith("ing"):
        word = word[:-3]
    elif len(word) > 5 and word.endswith("ed"):
        word = word[:-2]
    return word[:-1] if len(word) > 4 and word.endswith("e") else word


@dataclass(slots=True)
class Headline:
    """What an outlet called a story, without a link that leads to it."""

    title: str
    outlet: str


@dataclass(slots=True)
class Event:
    """One piece of news, as told by everybody who carried it."""

    stories: list[NewsStory] = field(default_factory=list)
    outlets: set[str] = field(default_factory=set)
    headlines: list[str] = field(default_factory=list)
    words: dict[str, float] = field(default_factory=dict)

    @property
    def size(self) -> int:
        """How many different outlets told it."""
        return max(1, len(self.outlets))

    @property
    def age_hours(self) -> float:
        return min((story.age_hours for story in self.stories), default=999.0)

    def lead(self, used: Counter[str] | None = None) -> NewsStory:
        """The telling to quote: readable without paying, with something to say,
        and from an outlet that has not been quoted much yet."""
        used = used or Counter()
        return min(self.stories, key=lambda story: (
            is_paywalled(story.url), len(story.best_material) < 200, used[outlet_key(story.source)],
            source_tier(story.url), story.age_hours,
        ))

    def others(self, lead: NewsStory, limit: int = 2, used: Counter[str] | None = None) -> list[NewsStory]:
        """More outlets to link to, one story from each, again the less quoted ones first."""
        used = used or Counter()
        seen, found = {outlet_key(lead.source)}, []
        for story in sorted(self.stories, key=lambda story: (
            is_paywalled(story.url), used[outlet_key(story.source)], source_tier(story.url), story.age_hours,
        )):
            if outlet_key(story.source) not in seen:
                seen.add(outlet_key(story.source))
                found.append(story)
        return found[:limit]


class _Weights:
    """Rare words say more about what a text is about than frequent ones."""

    def __init__(self, texts: list[set[str]]) -> None:
        counts: Counter[str] = Counter()
        for words in texts:
            counts.update(words)
        self._total = max(len(texts), 1)
        self._counts = counts
        self._everyday = max(12, self._total // 25)

    def of(self, word: str) -> float:
        return math.log(1 + self._total / (1 + self._counts[word]))

    def is_telling(self, word: str) -> bool:
        """Whether a word is rare enough to look other texts up by."""
        return self._counts[word] <= self._everyday

    def vector(self, title: str, summary: str = "") -> dict[str, float]:
        weights: Counter[str] = Counter()
        for word in set(words_of(title)):
            weights[word] += 2
        for word in set(words_of(summary[:300])):
            weights[word] += 1
        vector = {word: count * self.of(word) for word, count in weights.items()}
        length = math.sqrt(sum(value * value for value in vector.values()))
        return {word: value / length for word, value in vector.items()} if length else {}


def group_events(
    stories: Iterable[NewsStory], known_groups: Iterable[list[Headline]] = (), *, same: float = SAME_EVENT
) -> list[Event]:
    """Sort stories into events. The biggest event comes first.

    ``known_groups`` are headlines somebody else has already put together, such
    as the "full coverage" lists of Google News. They have no usable link, but
    they tell how many outlets carry an event and what else it is called.
    """
    stories, known_groups = list(stories), [group for group in known_groups if group]
    texts = [set(words_of(f"{story.title} {story.summary[:300]}")) for story in stories]
    texts += [set(words_of(line.title)) for group in known_groups for line in group]
    board = _Board(_Weights(texts))

    for group in known_groups:
        vectors = [vector for vector in (board.weights.vector(line.title) for line in group) if vector]
        if not vectors:
            continue
        event = board.add(board.best_match(vectors[0], same), vectors)
        event.headlines.extend(line.title for line in group)
        event.outlets.update({outlet_key(line.outlet) for line in group} & KNOWN_OUTLETS)

    for story in stories:
        vector = board.weights.vector(story.title, story.summary)
        if not vector:
            continue
        event = board.add(board.best_match(vector, same), [vector])
        event.stories.append(story)
        event.headlines.append(story.title)
        event.outlets.add(outlet_key(story.source))

    # Two halves of one event often only recognise each other once both have
    # collected a few headlines.
    board.join_halves(same)
    told = [event for event in board.events if event.stories]  # the rest has no link to give
    told.sort(key=lambda event: (event.size, -event.age_hours), reverse=True)
    return told


class _Board:
    """All events so far, and how much each word weighs in which of them.

    Every text is compared with every event it shares a telling word with, which
    for a day's news is more than half a million comparisons. The board is laid
    out by word, so that one comparison only touches the words both sides have.
    """

    def __init__(self, weights: _Weights) -> None:
        self.weights = weights
        self.events: list[Event] = []
        self._lengths: list[float] = []
        self._index: dict[str, dict[int, float]] = defaultdict(dict)  # word -> event number -> weight

    def best_match(self, vector: dict[str, float], enough: float, skip: int = -1) -> int | None:
        scores: dict[int, float] = {}
        frequent: list[tuple[float, dict[int, float]]] = []
        for word, value in vector.items():
            found = self._index.get(word)
            if not found:
                continue
            if not self.weights.is_telling(word):
                frequent.append((value, found))
                continue
            for number, weight in found.items():
                scores[number] = scores.get(number, 0.0) + value * weight
        # A frequent word brings no new candidates, but it does count for those there are.
        for value, found in frequent:
            for number in scores.keys() & found.keys():
                scores[number] += value * found[number]
        scores.pop(skip, None)
        score, best = max(((score / self._lengths[number], number) for number, score in scores.items()), default=(0.0, -1))
        return best if score >= enough else None

    def add(self, number: int | None, vectors: list[dict[str, float]]) -> Event:
        if number is None:
            self.events.append(Event())
            self._lengths.append(1.0)
            number = len(self.events) - 1
        event = self.events[number]
        for vector in vectors:
            for word, value in vector.items():
                event.words[word] = self._index[word][number] = event.words.get(word, 0.0) + value
        self._lengths[number] = _length(event.words)
        return event

    def join_halves(self, enough: float) -> None:
        for number in sorted(range(len(self.events)), key=lambda n: self.events[n].size):
            event, length = self.events[number], self._lengths[number]
            other = self.best_match({word: value / length for word, value in event.words.items()}, enough, number)
            if other is None:
                continue
            into = self.add(other, [event.words])
            into.stories.extend(event.stories)
            into.headlines.extend(event.headlines)
            into.outlets.update(event.outlets)
            for word in event.words:
                del self._index[word][number]
            self.events[number] = Event()


def _length(vector: dict[str, float]) -> float:
    return math.sqrt(sum(value * value for value in vector.values())) or 1.0


def looks_posted(title: str, posted: Iterable[set[str]]) -> bool:
    """Whether nearly the same headline was posted before."""
    words = set(words_of(title))
    return any(
        len(words & before) / len(words | before) >= SAME_HEADLINE for before in posted if words and before
    )
