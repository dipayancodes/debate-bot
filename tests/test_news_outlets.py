"""The digest reads many outlets, finds the news most of them carry, and links to them."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import httpx
import pytest
from groq import RateLimitError

import cogs.news as news_cog
import utils.news_feeds as news_feeds
import utils.search_and_ai as search_and_ai
from cogs.news import DISCORD_LIMIT, NewsCog, next_posting, render_topic_messages, sources_report
from config import Config
from utils.news_events import Event, Headline, group_events, looks_posted, words_of
from utils.news_feeds import (
    TOPICS_BY_KEY,
    FeedCheck,
    News,
    NewsStory,
    classify_event,
    file_events,
    is_news,
    parse_coverage,
    parse_feed,
    write_out,
)
from utils.news_sources import (
    FEED_OUTLETS,
    FEEDS,
    KNOWN_OUTLETS,
    TRUSTED_SOURCES,
    is_paywalled,
    outlet_key,
    source_name,
)

NOW = datetime.now(timezone.utc)
RFC = (NOW - timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S GMT")
ISO = (NOW - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
LONG = "The river rose three metres in one night and flooded the old town. " * 8


def story(title: str, source: str = "BBC News", *, url: str = "", hours: float = 2, summary: str = "",
          hint: str = "") -> NewsStory:
    return NewsStory(
        title=title, url=url or f"https://{outlet_key(source).replace(' ', '')}.example/{abs(hash(title))}",
        source=source, summary=summary, published_at=NOW - timedelta(hours=hours), hint=hint,
    )


# ---------------------------------------------------------------------------
# Every format outlets publish in
# ---------------------------------------------------------------------------


def test_rss_with_the_whole_article_in_it() -> None:
    feed = f"""<?xml version="1.0"?><rss xmlns:content="http://purl.org/rss/1.0/modules/content/"
      xmlns:media="http://search.yahoo.com/mrss/" version="2.0"><channel><item>
      <media:title>A photo of a bridge</media:title><title>City floods &amp;amp; closes its bridges</title>
      <media:description>Getty Images</media:description>
      <link>https://grist.org/story?utm_source=rss</link>
      <description>&lt;p&gt;The river rose three metres in one night, the mayor said.&lt;/p&gt; The post City floods appeared first on Grist.</description>
      <content:encoded><![CDATA[<p>{LONG}</p>]]></content:encoded><pubDate>{RFC}</pubDate></item></channel></rss>"""
    found, = parse_feed(feed, default_source="Grist", hint="environment")
    assert found.title == "City floods & closes its bridges"
    assert found.url == "https://grist.org/story"
    assert found.summary == "The river rose three metres in one night, the mayor said."
    assert found.body.startswith("The river rose three metres") and found.best_material == found.body
    assert found.best_text == found.summary  # the article itself is never posted
    assert found.hint == "environment" and 1.9 < found.age_hours < 2.1


def test_atom() -> None:
    feed = f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
      <title type="html">Why we forgive</title><published>{ISO}</published><updated>2020-01-01T00:00:00Z</updated>
      <link rel="enclosure" href="https://theconversation.com/picture.jpg"/>
      <link rel="alternate" type="text/html" href="https://theconversation.com/why-we-forgive-1"/>
      <summary>A philosopher on what forgiveness asks of the person who was hurt.</summary>
      <content type="html">&lt;p&gt;{LONG}&lt;/p&gt;</content></entry></feed>"""
    found, = parse_feed(feed, default_source="The Conversation")
    assert found.url == "https://theconversation.com/why-we-forgive-1"
    assert found.summary.startswith("A philosopher on") and len(found.body) > 300
    assert found.age_hours < 3  # when it came out, not when it was last touched


def test_rdf() -> None:
    feed = f"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/"
      xmlns:dc="http://purl.org/dc/elements/1.1/"><channel rdf:about="x"><title>DW</title><link>https://www.dw.com</link></channel>
      <item rdf:about="y"><title>Berlin passes its budget</title><link>https://www.dw.com/en/a-1</link>
      <description>The coalition agreed on a budget after eleven hours of talks.</description><dc:date>{ISO}</dc:date></item></rdf:RDF>"""
    found, = parse_feed(feed, default_source="DW")
    assert (found.title, found.url) == ("Berlin passes its budget", "https://www.dw.com/en/a-1")
    assert found.age_hours < 3


def test_a_news_sitemap() -> None:
    feed = f"""<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:news="http://www.google.com/schemas/sitemap-news/0.9">
      <url><loc>https://www.cnn.com/2026/12/30/world/quake</loc><news:news><news:publication><news:name>CNN</news:name></news:publication>
      <news:publication_date>{ISO}</news:publication_date><news:title>Strong quake shakes Chile</news:title></news:news></url></urlset>"""
    found, = parse_feed(feed, default_source="CNN")
    assert (found.title, found.source, found.summary) == ("Strong quake shakes Chile", "CNN", "")
    assert found.age_hours < 3


def test_a_feed_with_a_bare_ampersand_is_repaired() -> None:
    feed = f"<rss><channel><item><title>Marks & Spencer hit\x0b by strike</title><link>https://www.bbc.co.uk/1</link><pubDate>{RFC}</pubDate></item></channel></rss>"
    assert parse_feed(feed)[0].title == "Marks & Spencer hit by strike"


def test_google_news_tells_who_else_has_the_story() -> None:
    lines = "".join(
        f'<li><a href="https://news.google.com/x" target="_blank">{title}</a>&nbsp;&nbsp;<font color="#6f6f6f">{outlet}</font></li>'
        for title, outlet in (("Quake hits Chile", "CNN"), ("Chile shaken by strong earthquake", "Reuters"))
    ).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    feed = f"""<rss><channel><item><title>Quake hits Chile - CNN</title><link>https://news.google.com/x</link>
      <description>&lt;ol&gt;{lines}&lt;/ol&gt;</description><source url="https://cnn.com">CNN</source></item></channel></rss>"""
    assert parse_coverage(feed) == [[Headline("Quake hits Chile", "CNN"), Headline("Chile shaken by strong earthquake", "Reuters")]]
    assert parse_coverage("") == [] and parse_coverage("<broken") == []


@pytest.mark.parametrize(("title", "url", "news"), [
    ("Parliament votes on the budget", "https://www.bbc.co.uk/news/articles/1", True),
    ("Live music returns to the old theatre", "https://www.nme.com/news/1", True),
    ("Watch: Parliament votes on the budget", "https://www.bbc.co.uk/news/1", False),
    ("Opinion | Why the budget is wrong", "https://www.nytimes.com/1", False),
    ("Your horoscope for Thursday", "https://www.independent.co.uk/1", False),
    ("Best laptop deals this week", "https://www.engadget.com/1", False),
    ("The budget explained", "https://www.aljazeera.com/video/newsfeed/1", False),
    ("The budget is wrong", "https://www.theguardian.com/commentisfree/2026/1", False),
])
def test_what_counts_as_news(title: str, url: str, news: bool) -> None:
    assert is_news(title, url) is news


# ---------------------------------------------------------------------------
# The same news from many outlets
# ---------------------------------------------------------------------------

QUAKE = [
    story("Powerful earthquake strikes off the coast of Chile, tsunami warning issued", "Reuters",
          summary="A magnitude 8.1 earthquake struck off northern Chile on Wednesday and officials ordered people away from the coast."),
    story("Chile earthquake: tsunami warning after magnitude 8.1 quake", "BBC News",
          summary="People along the coast have been told to move to higher ground."),
    story("Magnitude 8.1 quake hits Chile, triggering evacuations", "CNN"),
    story("Tsunami alert as major earthquake rocks northern Chile", "The Guardian",
          summary="Residents of Iquique leave their homes after the strongest quake in a decade."),
]
OTHERS = [
    story("Chile's new president takes office in Santiago", "The Hindu", summary="The ceremony in the capital was attended by leaders of the region."),
    story("Central bank keeps interest rates unchanged as inflation cools", "CNBC", summary="Economists had expected the decision."),
    story("Coral reefs show signs of recovery after hot summer", "Mongabay", summary="Divers counted more young corals than in any year since 2019."),
    story("Parliament rejects bill on assisted dying", "Sky News", summary="Lawmakers voted 312 to 290 against the proposal."),
]


def test_stories_about_one_event_are_put_together() -> None:
    biggest, *rest = group_events([OTHERS[0], *QUAKE[:2], *OTHERS[1:], *QUAKE[2:]])
    assert {s.source for s in biggest.stories} == {"Reuters", "BBC News", "CNN", "The Guardian"}
    assert biggest.size == 4
    assert sorted(len(event.stories) for event in rest) == [1, 1, 1, 1]


def test_two_halves_of_one_event_find_each_other() -> None:
    """The first two headlines share no word. The third shows that they belong together."""
    told = [
        story("Prime minister resigns after budget defeat", "Reuters"),
        story("Government collapses in Lisbon", "DW"),
        story("Prime minister resigns after budget defeat and government collapses in Lisbon", "BBC News"),
    ]
    assert len(group_events([*told[:2], *OTHERS])) == 2 + len(OTHERS)
    biggest, *rest = group_events([*told, *OTHERS])
    assert biggest.size == 3 and len(rest) == len(OTHERS)


def test_google_news_adds_outlets_the_bot_does_not_read() -> None:
    coverage = [
        [Headline("Chile earthquake triggers tsunami warning", "AP News"), Headline("Quake off Chile", "Nikkei Asia"),
         Headline("Chile earthquake", "Some Unknown Blog"), Headline("Tsunami warning for Chile", "BBC")],
        [Headline("A story no feed of ours has", "The Economist")],
    ]
    biggest, *rest = group_events([*QUAKE, *OTHERS], coverage)
    assert biggest.size == 6  # the four, and AP and Nikkei; the BBC once, and the blog not at all
    assert len(rest) == 4  # news without a link of its own cannot be posted


def test_the_quoted_outlet_is_free_to_read_and_changes() -> None:
    paid = story("Rates unchanged", "The New York Times", url="https://www.nytimes.com/1", summary=LONG[:400])
    short = story("Rates unchanged", "CNN", url="https://www.cnn.com/1")
    full = story("Rates unchanged", "CNBC", url="https://www.cnbc.com/1", summary=LONG[:400])
    also = story("Rates unchanged", "DW", url="https://www.dw.com/1", summary=LONG[:400], hours=5)
    event = Event(stories=[paid, short, full, also])
    assert event.lead() is also  # a public broadcaster before a business channel
    assert event.lead(Counter({outlet_key("DW"): 1})) is full
    assert Event(stories=[paid]).lead() is paid  # better than nothing
    assert [s.source for s in event.others(also)] == ["CNN", "CNBC"]
    assert [s.source for s in event.others(also, 5)] == ["CNN", "CNBC", "The New York Times"]
    assert [s.source for s in event.others(also, 1, Counter({"cnn": 1}))] == ["CNBC"]


def test_a_headline_is_not_posted_twice_under_another_link() -> None:
    before = [set(words_of("Parliament rejects bill on assisted dying after long debate"))]
    assert looks_posted("Parliament rejects assisted dying bill after long debate", before)
    assert not looks_posted("Parliament to vote again on assisted dying in March", before)
    assert not looks_posted("", before)


@pytest.mark.parametrize(("one", "other"), [
    ("BBC", "BBC News"), ("AP", "Associated Press"), ("AP News", "AP"), ("WSJ", "The Wall Street Journal"),
    ("The Hindu", "the hindu"), ("CNA", "Channel NewsAsia"), ("PBS", "PBS NewsHour"), ("CNN.com", "CNN"),
])
def test_an_outlet_counts_once_however_it_is_written(one: str, other: str) -> None:
    assert outlet_key(one) == outlet_key(other)
    assert outlet_key(one) in KNOWN_OUTLETS


# ---------------------------------------------------------------------------
# Topics
# ---------------------------------------------------------------------------


def test_a_sports_page_needs_no_sports_words_but_a_politics_page_does() -> None:
    assert classify_event(Event([story("Mahomes out for a month", "ESPN", hint="sports")]))[0] == "sports"
    assert classify_event(Event([story("Mahomes out for a month", "ESPN")]))[0] == ""
    assert classify_event(Event([story("A bakery reopens", "The Hill", hint="politics")]))[0] == ""


def test_all_tellings_decide_the_topic_together() -> None:
    event = Event([
        story("Minister killed in helicopter crash", "BBC News"),
        story("Government minister and three others die in crash", "CNN"),
        story("President mourns minister after helicopter crash", "DW"),
    ])
    assert classify_event(event)[0] == "society"  # an accident, whoever was in it


def test_quiet_topics_look_back_further() -> None:
    old = [
        story("Archaeologists uncover ancient Roman harbour", "Smithsonian Magazine", hours=60, hint="history"),
        story("Parliament votes on election law", "BBC News", hours=60, hint="politics"),
    ]
    assert set(file_events(group_events(old), max_age_hours=24)) == {"history"}


# ---------------------------------------------------------------------------
# The outlets themselves
# ---------------------------------------------------------------------------


def test_every_feed_belongs_to_a_vetted_outlet() -> None:
    names = {name for name, _region, _tier in TRUSTED_SOURCES.values()}
    assert set(FEED_OUTLETS) <= names
    assert len(FEED_OUTLETS) >= 100
    urls = [url for feeds in FEEDS.values() for url in feeds]
    assert len(urls) == len(set(urls)) and all(url.startswith("https://") for url in urls)
    bbc = sum("bbc" in url for url in urls)
    assert bbc / len(urls) < 0.08, "one broadcaster must not carry the digest again"


def test_paywalled_outlets_are_known() -> None:
    assert is_paywalled("https://www.nytimes.com/2026/1") and is_paywalled("https://asia.nikkei.com/1")
    assert not is_paywalled("https://www.bbc.co.uk/1") and not is_paywalled("https://notft.com/1")


# ---------------------------------------------------------------------------
# From event to message
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_thin_summary_is_filled_up_from_the_article(monkeypatch: pytest.MonkeyPatch) -> None:
    lead, other = story("Floods", "CNN", url="https://www.cnn.com/1"), story("Floods", "DW", url="https://www.dw.com/1")
    monkeypatch.setattr(news_feeds, "fetch_article_text", AsyncMock(return_value=(LONG, lead.url)))
    event = Event([lead, other], {"cnn", "dw", "ap"})
    assert await write_out(MagicMock(), event, lead)
    assert lead.best_material == LONG


@pytest.mark.asyncio
async def test_other_outlets_help_when_the_article_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(news_feeds, "fetch_article_text", AsyncMock(return_value=("", "x")))
    lead = story("Floods", "CNN", summary="The river rose three metres in one night, officials say.")
    other = story("Floods", "DW", summary="The old town of Verden is under water and the army is helping.")
    assert await write_out(MagicMock(), Event([lead, other]), lead)
    assert lead.body == f"CNN: {lead.summary}\nDW: {other.summary}"
    assert lead.best_text == lead.summary

    empty = story("Floods", "CNN")
    assert not await write_out(MagicMock(), Event([empty]), empty)


def test_the_links_name_their_outlets_and_make_no_embed() -> None:
    lead = story("Quake hits Chile", "Reuters", url="https://www.reuters.com/1", summary="It was strong.")
    lead.extra_urls = ["https://www.dw.com/1", "https://www.cnn.com/1", "https://www.bbc.co.uk/1"]
    (text, _used), = render_topic_messages(TOPICS_BY_KEY["environment"], [lead])
    assert text.endswith("Sources: Reuters <https://www.reuters.com/1> · DW <https://www.dw.com/1> · CNN <https://www.cnn.com/1>")
    lead.extra_urls = []
    (text, _used), = render_topic_messages(TOPICS_BY_KEY["environment"], [lead])
    assert text.endswith("\nSource: Reuters <https://www.reuters.com/1>")


def test_further_links_give_way_before_a_story_does() -> None:
    stories = []
    for n in range(4):
        one = story(f"Headline number {n} of the day", "Reuters", url=f"https://www.reuters.com/{n}/" + "a" * 90, summary="x" * 560)
        one.extra_urls = [f"https://www.dw.com/{n}/" + "b" * 90, f"https://www.cnn.com/{n}/" + "c" * 90]
        stories.append(one)
    few = render_topic_messages(TOPICS_BY_KEY["law"], stories[:2])
    assert len(few) == 2 or few[0][0].count("<https://") == 6
    both = render_topic_messages(TOPICS_BY_KEY["law"], stories)
    assert [len(used) for _text, used in both] == [2, 2]
    assert [text.count("<https://") for text, _used in both] == [4, 4]      # two links each, not three
    assert all("reuters.com" in text and len(text) <= DISCORD_LIMIT for text, _used in both)


# ---------------------------------------------------------------------------
# The whole digest, with the network and the AI stood in for
# ---------------------------------------------------------------------------


def digest_cog(monkeypatch: pytest.MonkeyPatch, stories: list[NewsStory], coverage: Any = ()) -> NewsCog:
    cog = NewsCog.__new__(NewsCog)
    cog.bot = MagicMock()
    # The posts in the debate forums have their own tests, in test_news_forums.py
    cog.bot.config = Config(token="dummy", guild_id=1, news_channel_id=2, news_role_id=3, news_forum_posts=False)
    cog.bot.db.get_recent_news = AsyncMock(return_value={})
    cog.bot.db.record_posted_news = AsyncMock()
    cog._running, cog._last_run_date, cog._news = False, "", None
    news = News(list(stories), list(coverage), [FeedCheck("BBC News", "https://feeds.bbci.co.uk/x", 5)], 3)
    monkeypatch.setattr(news_cog, "read_news", AsyncMock(return_value=news))
    monkeypatch.setattr(news_feeds, "fetch_article_text", AsyncMock(return_value=(LONG, "x")))
    monkeypatch.setattr(news_cog, "choose_news_events", AsyncMock(return_value=None))
    monkeypatch.setattr(news_cog, "rewrite_news_stories", AsyncMock(return_value={}))
    monkeypatch.setattr(news_cog.asyncio, "sleep", AsyncMock())
    return cog


def posted_by(channel: MagicMock) -> list[str]:
    return [call.args[0] for call in channel.send.await_args_list]


@pytest.mark.asyncio
async def test_the_digest_leads_with_what_most_outlets_carry(monkeypatch: pytest.MonkeyPatch) -> None:
    cog = digest_cog(monkeypatch, [*OTHERS, *QUAKE])
    channel = MagicMock(send=AsyncMock())
    result = await cog.run_digest(channel=channel, announce=False)

    header, first, *_rest = posted_by(channel)
    assert "<@&3>" in header and result["stories"] == 5
    assert first.startswith("# ENVIRONMENT AND CLIMATE")
    quake, reefs = first.split("\n\n## ")[1:]
    assert quake.startswith("Powerful earthquake") and "Sources: Reuters <https://reuters.example/" in quake
    assert quake.count("<https://") == 3 and reefs.count("<https://") == 1
    assert all(call.kwargs["suppress_embeds"] for call in channel.send.await_args_list)
    pings = channel.send.await_args_list[0].kwargs["allowed_mentions"]
    assert pings.roles is True and pings.users is False and pings.everyone is False
    recorded = cog.bot.db.record_posted_news.await_args.args[1]
    assert len([row for row in recorded if row[1] == "environment"]) == 3 + 1  # with the links beside it


@pytest.mark.asyncio
async def test_the_model_chooses_and_corrects_topics(monkeypatch: pytest.MonkeyPatch) -> None:
    cog = digest_cog(monkeypatch, [*OTHERS, *QUAKE])
    seen: dict[str, Any] = {}

    async def choose(_config: Any, listed: dict[str, Any], **options: Any) -> dict[str, list[str]]:
        seen.update(listed, **options)
        names = {title: name for lines in listed.values() for name, _count, title in lines}
        return {"philosophy": [next(name for title, name in names.items() if "assisted dying" in title)]}

    monkeypatch.setattr(news_cog, "choose_news_events", choose)
    collected = await cog.gather(exclude=set(), per_topic=4, max_age_hours=24, deadline=99.0)
    assert [(spec.key, [s.source for s in stories]) for spec, stories in collected] == [("philosophy", ["Sky News"])]
    assert seen["want"] == 6 and seen["deadline"] == 99.0
    assert seen["environment"][0][1] == 4  # it is told how many newsrooms ran the quake


@pytest.mark.asyncio
async def test_posted_news_does_not_come_back(monkeypatch: pytest.MonkeyPatch) -> None:
    cog = digest_cog(monkeypatch, [*OTHERS, *QUAKE])
    collected = await cog.gather(
        exclude={s.url for s in QUAKE}, posted_titles=["Coral reefs show signs of recovery after a hot summer"],
        per_topic=4, max_age_hours=24,
    )
    titles = [s.title for _spec, stories in collected for s in stories]
    assert not any("quake" in title or "Coral" in title for title in titles) and len(titles) == 3

    # And the digest itself looks up what was posted.
    cog.bot.db.get_recent_news.return_value = {s.url: "an older headline" for s in [*QUAKE, *OTHERS[1:]]}
    channel = MagicMock(send=AsyncMock())
    assert (await cog.run_digest(channel=channel, announce=False))["stories"] == 1


@pytest.mark.asyncio
async def test_news_without_any_text_makes_room_for_the_next(monkeypatch: pytest.MonkeyPatch) -> None:
    unread = [story("Speed limit raised in parliament vote", name) for name in ("BBC News", "Reuters", "DW")]
    read = story("Pension age lowered in parliament vote", "Sky News", summary=LONG[:380])
    cog = digest_cog(monkeypatch, [*unread, read])
    monkeypatch.setattr(news_feeds, "fetch_article_text", AsyncMock(return_value=("", "x")))
    (_spec, stories), = await cog.gather(exclude=set(), per_topic=1, max_age_hours=24)
    assert [s.source for s in stories] == ["Sky News"]


@pytest.mark.asyncio
async def test_many_outlets_are_quoted_rather_than_one(monkeypatch: pytest.MonkeyPatch) -> None:
    stories = [
        story(f"{subject} raised in parliament vote", source, summary=LONG[:380])
        for subject in ("Pension age", "Speed limit", "School fees", "Postage price")
        for source in ("BBC News", "Reuters", "DW", "Al Jazeera")
    ]
    cog = digest_cog(monkeypatch, stories)
    (_spec, chosen), = await cog.gather(exclude=set(), per_topic=4, max_age_hours=24)
    assert len({s.source for s in chosen}) == 4


@pytest.mark.asyncio
async def test_a_preview_reads_the_feeds_once(monkeypatch: pytest.MonkeyPatch) -> None:
    cog = digest_cog(monkeypatch, [*OTHERS, *QUAKE])
    for key in ("environment", "economics"):
        interaction = MagicMock()
        interaction.response.defer, interaction.followup.send = AsyncMock(), AsyncMock()
        await NewsCog.news_preview.callback(cog, interaction, key)  # type: ignore[arg-type]
        text = interaction.followup.send.await_args_list[0].args[0]
        assert text.startswith(f"# {TOPICS_BY_KEY[key].heading}")
    news_cog.read_news.assert_awaited_once()  # type: ignore[attr-defined]


def test_the_report_names_what_does_not_work() -> None:
    feeds = [FeedCheck("BBC News", "https://feeds.bbci.co.uk/a", 5), FeedCheck("BBC News", "https://feeds.bbci.co.uk/b", 0, "HTTP 404")]
    feeds += [FeedCheck(f"Outlet {n}", f"https://outlet{n}.example/feed", 0, "no answer in time") for n in range(60)]
    report = sources_report(News(QUAKE, [], feeds, 12))
    assert report.startswith("**1 outlets answered**") and "Google News answered on 12 pages" in report
    assert "- BBC News: HTTP 404 <https://feeds.bbci.co.uk/b>" in report and report.endswith("- and more")
    assert len(report) <= DISCORD_LIMIT


# ---------------------------------------------------------------------------
# On time
# ---------------------------------------------------------------------------


def test_when_the_next_digest_is_due() -> None:
    at = lambda *clock: datetime(2026, 12, 31, *clock, tzinfo=timezone.utc)  # noqa: E731
    midnight = datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert next_posting(at(23, 40), 0) == midnight
    assert next_posting(at(0, 0, 30), 0) == at(0, 0)  # in the due minute it is due now
    assert next_posting(at(0, 1), 0) == midnight
    assert next_posting(at(5, 0), 6) == at(6, 0)


@pytest.mark.asyncio
async def test_it_is_prepared_ahead_and_posted_on_the_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    cog = digest_cog(monkeypatch, QUAKE)
    cog.bot.get_channel.return_value = channel = MagicMock(send=AsyncMock())
    clock = [datetime(2026, 12, 31, 23, 20, tzinfo=timezone.utc)]
    monkeypatch.setattr(news_cog, "datetime", MagicMock(now=lambda _tz: clock[0]))
    waited: list[datetime] = []
    out_early: list[int] = []

    async def sleep_until(when: datetime) -> None:
        waited.append(when)
        out_early.append(channel.send.await_count)

    monkeypatch.setattr(discord.utils, "sleep_until", sleep_until)
    tick = NewsCog.news_loop.coro
    await tick(cog)
    assert not waited
    clock[0] += timedelta(minutes=16)
    await tick(cog)
    await tick(cog)
    assert waited == [datetime(2027, 1, 1, tzinfo=timezone.utc)] and out_early == [0]
    assert "Friday, 1 January 2027" in posted_by(channel)[0]


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------


def model(monkeypatch: pytest.MonkeyPatch, *answers: Any) -> AsyncMock:
    create = AsyncMock(side_effect=[
        answer if isinstance(answer, Exception)
        else SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])
        for answer in answers
    ])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(search_and_ai, "get_ai_client", AsyncMock(return_value=client))
    monkeypatch.setattr(search_and_ai.asyncio, "sleep", AsyncMock())
    return create


def busy(seconds: str) -> RateLimitError:
    request = httpx.Request("POST", "https://api.groq.com")
    return RateLimitError("slow down", response=httpx.Response(429, headers={"retry-after": seconds}, request=request), body=None)


LISTED = {"politics": [("e1", 9, "Vote"), ("e2", 1, "House fire")], "society": [("e3", 2, "March")]}
SOON = 4102444800.0  # 2100


@pytest.mark.asyncio
async def test_only_events_that_were_offered_can_be_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = json.dumps({"politics": ["e1", "e9", 7], "society": ["e2", "e1", "e3", "e3"], "weather": ["e2"]})
    model(monkeypatch, answer)
    chosen = await search_and_ai.choose_news_events(Config(token="x"), LISTED, want=5, deadline=SOON)
    assert chosen == {"politics": ["e1"], "society": ["e2", "e3"]}


@pytest.mark.asyncio
async def test_at_the_limit_it_waits_and_asks_again(monkeypatch: pytest.MonkeyPatch) -> None:
    model(monkeypatch, "no json", busy("12"), json.dumps({"politics": ["e1"]}))
    assert await search_and_ai.choose_news_events(Config(token="x"), LISTED, want=5, deadline=SOON) == {"politics": ["e1"]}
    search_and_ai.asyncio.sleep.assert_awaited_once_with(13.0)  # type: ignore[attr-defined]


@pytest.mark.asyncio
@pytest.mark.parametrize(("answers", "deadline"), [
    ([busy("12")], 0.0),  # too late to wait
    ([busy("3000")], SOON),  # that is the limit of the day
    ([RuntimeError("down")], SOON),
    (["no json", "still no json"], SOON),
    (["{}"], SOON),
])
async def test_without_the_model_coverage_decides(monkeypatch: pytest.MonkeyPatch, answers: list[Any], deadline: float) -> None:
    model(monkeypatch, *answers)
    assert await search_and_ai.choose_news_events(Config(token="x"), LISTED, want=5, deadline=deadline) is None


def test_links_of_unknown_outlets_keep_a_readable_name() -> None:
    assert source_name("https://www.dw.com/en/a-1") == "DW"
