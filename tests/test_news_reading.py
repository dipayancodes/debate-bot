"""Reading more than two hundred feeds on a small host: everybody gets their time, and nothing is worked out twice."""

from __future__ import annotations

import asyncio
import logging
import math
import random
import time
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import aiohttp
import pytest

import utils.news_feeds as news_feeds
from utils.news_events import SAME_EVENT, _Board, _Weights, words_of
from utils.news_feeds import AT_ONCE, NO_ANSWER, NOTHING_IN_IT, TOPICS, NewsStory, _text_of, parse_feed, read_news, score_topic
from utils.web_search import _clean_text, _normalise_url

WHEN = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S GMT")
LINKS = {"feeds.bbci.co.uk": "www.bbc.co.uk", "feeds.npr.org": "www.npr.org", "rss.dw.com": "www.dw.com"}
Answer = tuple[float, int, str | None]  # seconds, status, text


def feed(url: str) -> str:
    """A feed with one story in it."""
    host = urlsplit(url).netloc
    link = f"https://{LINKS.get(host, host) if 'example' not in host else 'www.dw.com'}/{abs(hash(url))}"
    return f"<rss><channel><item><title>News of {abs(hash(url))}</title><link>{link}</link><pubDate>{WHEN}</pubDate></item></channel></rss>"


class Web:
    """All sites at once. ``answer`` says how long one takes and what it sends, given how often it was asked."""

    def __init__(self, answer: Callable[[str, int], Answer]) -> None:
        self.answer = answer
        self.asked: Counter[str] = Counter()
        self.open: Counter[str] = Counter()
        self.most: Counter[str] = Counter()

    @asynccontextmanager
    async def get(self, url: str, *, timeout: aiohttp.ClientTimeout, **_kwargs: Any) -> AsyncIterator[Any]:
        self.asked[url] += 1
        counted = ("everybody", urlsplit(url).netloc)
        for name in counted:
            self.open[name] += 1
            self.most[name] = max(self.most[name], self.open[name])
        try:
            await asyncio.sleep(0.001)
            seconds, status, text = self.answer(url, self.asked[url])
            if seconds > (timeout.total or math.inf):
                raise asyncio.TimeoutError
            yield SimpleNamespace(status=status, text=AsyncMock(return_value=feed(url) if text is None else text))
        finally:
            self.open.subtract(counted)


BBC, GUARDIAN, NPR, DW = (
    [f"https://{start}{n}" for n in range(count)]
    for start, count in (
        ("feeds.bbci.co.uk/news/", 12), ("www.theguardian.com/", 23), ("feeds.npr.org/", 15), ("rss.dw.com/rdf/", 5),
    )
)


async def read(monkeypatch: pytest.MonkeyPatch, urls: list[str], answer: Callable[[str, int], Answer]) -> tuple[news_feeds.News, Web]:
    monkeypatch.setattr(news_feeds, "FEEDS", {"politics": urls})
    web = Web(answer)
    return await read_news(web), web  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Asking the sites
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_few_pages_at_a_time_and_every_one_of_them(monkeypatch: pytest.MonkeyPatch) -> None:
    urls = BBC + GUARDIAN + NPR + DW + [f"https://site{n}.example/feed" for n in range(60)]
    news, web = await read(monkeypatch, urls, lambda _url, _times: (1, 200, None))
    assert [check.url for check in news.feeds] == urls and not any(check.problem for check in news.feeds)
    assert len(news.stories) == len(urls)
    # Sent off all together, the last ones would run out of time before the site is even asked.
    assert web.most["everybody"] == AT_ONCE
    assert all(count <= 3 for site, count in web.most.items() if site != "everybody")


@pytest.mark.asyncio
async def test_a_page_keeps_its_turn_until_it_is_worked_through(monkeypatch: pytest.MonkeyPatch) -> None:
    parsing: set[str] = set()
    most = 0

    def parse(text: str, **kwargs: Any) -> list[NewsStory]:
        nonlocal most
        parsing.add(text)
        most = max(most, len(parsing) + web.open["everybody"])
        time.sleep(0.005)  # a slow host
        parsing.discard(text)
        return parse_feed(text, **kwargs)

    monkeypatch.setattr(news_feeds, "FEEDS", {"politics": [f"https://site{n}.example/feed" for n in range(80)]})
    monkeypatch.setattr(news_feeds, "parse_feed", parse)
    web = Web(lambda _url, _times: (1, 200, None))
    news = await read_news(web)  # type: ignore[arg-type]
    assert len(news.stories) == 80 and 2 <= most <= AT_ONCE


@pytest.mark.asyncio
async def test_who_may_still_answer_is_asked_once_more(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    def answer(url: str, times: int) -> Answer:
        if "google" in url:
            return 1, 200 if times > 1 else 503, "<rss><channel><item><title>A</title></item></channel></rss>"
        return {
            BBC[0]: (25, 200, None),                       # slow, so it needs the longer time of the second try
            BBC[1]: (1, 503 if times == 1 else 200, None),  # busy
            NPR[0]: (1, 403, None),                        # turns the bot away
            GUARDIAN[0]: (99, 200, None),                  # never answers
            GUARDIAN[1]: (1, 200, None),
            DW[0]: (1, 429, None),                         # asked too often, again and again
            DW[1]: (1, 200, "<rss></rss>"),
        }[url]

    caplog.set_level(logging.INFO)
    news, web = await read(monkeypatch, [BBC[0], BBC[1], NPR[0], GUARDIAN[0], GUARDIAN[1], DW[0], DW[1]], answer)
    assert {check.url: check.problem for check in news.feeds} == {
        BBC[0]: "", BBC[1]: "", NPR[0]: "HTTP 403", GUARDIAN[0]: NO_ANSWER, GUARDIAN[1]: "", DW[0]: "HTTP 429", DW[1]: NOTHING_IN_IT,
    }
    assert {url: times for url, times in web.asked.items() if "google" not in url} == {
        BBC[0]: 2, BBC[1]: 2, NPR[0]: 1, GUARDIAN[0]: 2, GUARDIAN[1]: 1, DW[0]: 2, DW[1]: 1,
    }
    assert news.google_pages == 45  # they get a second try as well
    # An outlet with one working feed is not missing. Of the others, the log says why.
    assert news.silent() == {"DW": NOTHING_IN_IT, "NPR": "HTTP 403"}
    assert "Read 3 of 7 news feeds and 45 of 45 Google News pages in 0 seconds: 3 stories from 2 outlets. " \
           "Nothing from DW (no stories in it), NPR (HTTP 403)" in [record.getMessage() for record in caplog.records]


@pytest.mark.asyncio
async def test_reading_ends_even_if_nobody_answers(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(news_feeds, "READ_SECONDS", -1)
    news, web = await read(monkeypatch, BBC, lambda _url, _times: (1, 200, None))
    assert not web.asked and {check.problem for check in news.feeds} == {NO_ANSWER}
    assert news.stories == [] and news.google_pages == 0
    assert "Read 0 of 12 news feeds and 0 of 45 Google News pages (no answer in time) in 0 seconds" in caplog.text


@pytest.mark.asyncio
async def test_one_odd_feed_costs_only_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    def parse(text: str, **kwargs: Any) -> list[NewsStory]:
        if text == "odd":
            raise RecursionError
        return parse_feed(text, **kwargs)

    monkeypatch.setattr(news_feeds, "parse_feed", parse)
    news, _web = await read(monkeypatch, BBC[:3], lambda url, _times: (1, 200, "odd" if url == BBC[1] else None))
    assert [check.problem for check in news.feeds] == ["", NOTHING_IN_IT, ""]


@pytest.mark.asyncio
async def test_only_news_of_vetted_outlets_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    text = "".join(
        f"<item><title>{title}</title><link>{link}</link><pubDate>{WHEN}</pubDate></item>" for title, link in (
            ("Parliament votes", "https://www.bbc.co.uk/news/1"),
            ("Win a phone", "https://prizes.example/1"),
            ("Quiz: how much do you know about the vote?", "https://www.bbc.co.uk/news/2"),
        )
    )
    news, _web = await read(monkeypatch, BBC[:1], lambda _url, _times: (1, 200, f"<rss><channel>{text}</channel></rss>"))
    kept, = news.stories
    assert (kept.title, kept.source, kept.hint) == ("Parliament votes", "BBC News", "politics")
    assert [(check.outlet, check.stories, check.problem) for check in news.feeds] == [("BBC News", 1, "")]


# ---------------------------------------------------------------------------
# Reading a feed
# ---------------------------------------------------------------------------


def rss(*items: str) -> str:
    return f'<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>{"".join(items)}</channel></rss>'


def item(title: str, link: str, summary: str = "", article: str = "") -> str:
    return (f"<item><title>{title}</title><link>{link}</link><description><![CDATA[{summary}]]></description>"
            f"<content:encoded><![CDATA[{article}]]></content:encoded></item>")


@pytest.mark.parametrize(("written", "address"), [
    ("https://www.dw.com/1?utm_source=rss&amp;id=3", "https://www.dw.com/1?id=3"),
    ("//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.dw.com%2F1%3Futm_source%3Drss%26id%3D3", "https://www.dw.com/1?id=3"),
    ("http://[broken/1", ""),
    ("//duckduckgo.com/l/?uddg=http%3A%2F%2F%5Bbroken", ""),
    ("", ""),
])
def test_an_address_is_cleaned_up(written: str, address: str) -> None:
    assert _normalise_url(written) == address


def test_a_broken_link_costs_only_its_own_story() -> None:
    found = parse_feed(rss(item("One", "http://[broken/1"), item("Two", "https://www.dw.com/2")))
    assert [story.title for story in found] == ["Two"]


def test_of_a_whole_article_only_the_beginning_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    sizes: list[int] = []
    monkeypatch.setattr(news_feeds, "_clean_text", lambda code: sizes.append(len(code or "")) or _clean_text(code))
    paragraph = '<p class="text">The river rose again, and the old town is under water. <a href="https://www.dw.com/x">More</a></p>\n'
    long, = parse_feed(rss(item("Flood", "https://www.dw.com/1", "Short.", paragraph * 2000 + "<p>The post Flood appeared first on DW.</p>")))
    assert len(long.body) == news_feeds.BODY_LIMIT and "<" not in long.body
    assert long.body.startswith("The river rose again, and the old town is under water. More The river")
    assert len(paragraph) * 2000 > 200_000 and max(sizes) <= 20_000  # cleaning up all of it takes a small host long

    summary = "After a week of rain, the river rose again. Read more"
    short, = parse_feed(rss(item("Flood", "https://www.dw.com/1", summary, paragraph * 9 + "<p>The post Flood appeared first on DW.</p>")))
    assert short.body.endswith("under water. More") and short.body.count("river") == 9
    assert short.summary == "After a week of rain, the river rose again."


# ---------------------------------------------------------------------------
# Quick ways that must come to the same result as the plain ones
# ---------------------------------------------------------------------------


def test_one_word_has_one_form() -> None:
    assert words_of("Britain’s O'Brien visits the cities' flooded markets") == words_of("UK: OBrien visit city flood, market")


def test_the_best_match_is_the_one_a_plain_comparison_finds() -> None:
    rnd = random.Random(1)
    # A few words are in nearly every text, and those do not bring texts together on their own.
    words = [f"word{n}" for n in range(150)]
    texts = [" ".join([*rnd.sample(words, rnd.randint(2, 7)), *rnd.sample(["market", "city", "party"], rnd.randint(0, 2))]) for _ in range(400)]
    weights = _Weights([set(words_of(text)) for text in texts])
    board, matched = _Board(weights), 0
    assert not weights.is_telling("market")

    def plain(vector: dict[str, float], skip: int = -1) -> int | None:
        best: tuple[float, int] = (SAME_EVENT, -1)
        for number, event in enumerate(board.events):
            if number == skip or not any(word in event.words and weights.is_telling(word) for word in vector):
                continue
            length = math.sqrt(sum(value * value for value in event.words.values()))
            best = max(best, (round(sum(value * event.words.get(word, 0) for word, value in vector.items()) / length, 12), number))
        return None if best[1] < 0 else best[1]

    for text in texts:
        vector = weights.vector(text)
        number = board.best_match(vector, SAME_EVENT)
        assert number == plain(vector)
        matched += number is not None
        board.add(number, [vector])
    assert 50 < matched < 350  # both happened often enough

    for number in (0, 5, len(board.events) - 1):
        event = board.events[number]
        length = math.sqrt(sum(value * value for value in event.words.values()))
        vector = {word: value / length for word, value in event.words.items()}
        assert board.best_match(vector, SAME_EVENT) == number  # it is most like itself
        assert board.best_match(vector, SAME_EVENT, number) == plain(vector, number)


def test_joined_events_are_found_under_their_new_place_only() -> None:
    titles = ["quake chile coast", "quake chile tsunami", "budget vote"]
    weights = _Weights([set(words_of(title)) for title in titles] * 3)
    board = _Board(weights)
    for title in titles:
        board.add(None, [weights.vector(title)])
    board.join_halves(SAME_EVENT)
    left = [number for number, event in enumerate(board.events) if event.words]
    assert len(left) == 2 and 2 in left
    joined = next(number for number in left if number != 2)
    assert set(board.events[joined].words) == set(words_of("quake chile coast tsunami"))
    assert board.best_match(weights.vector("tsunami coast"), SAME_EVENT) == joined
    assert board.best_match(weights.vector("vote budget"), SAME_EVENT) == 2


def test_a_topic_is_scored_word_by_word() -> None:
    def plain(story: NewsStory, spec: news_feeds.TopicSpec) -> int:
        title_words, all_words, blob = _text_of(story)
        if any(term in (blob if " " in term else all_words) for term in spec.exclude):
            return 0
        score = 0
        for term in spec.include:
            title, everything = (story.title.casefold(), blob) if " " in term else (title_words, all_words)
            score += 3 if term in title else 1 if term in everything else 0
        return score

    rnd = random.Random(2)
    terms = [term for spec in TOPICS for term in (*spec.include, *spec.exclude)]
    scores = []
    for _ in range(300):
        story = NewsStory(" ".join(rnd.sample(terms, 3)).title(), "https://www.dw.com/1", "DW", summary=" and ".join(rnd.sample(terms, 4)))
        for spec in TOPICS:
            scores.append(score_topic(story, spec))
            assert scores[-1] == plain(story, spec), (story, spec.key)
    assert {0, 1, 3} < set(scores)
