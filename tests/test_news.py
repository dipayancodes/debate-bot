"""Tests for the daily news digest: parsing, selection, and rendering."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from cogs.news import DISCORD_LIMIT, TOPIC_BUDGET, build_header, render_topic_message
from utils.news_feeds import (
    TOPICS,
    TOPICS_BY_KEY,
    NewsStory,
    dedupe_stories,
    filter_fresh,
    matches_topic,
    parse_feed,
    topic_weight,
)

NOW = datetime.now(timezone.utc)


def _rfc(when: datetime) -> str:
    return when.strftime("%a, %d %b %Y %H:%M:%S GMT")


def _story(title: str, url: str, *, hours: int = 2, text: str = "Body text here.",
           source: str = "BBC News") -> NewsStory:
    story = NewsStory(title=title, url=url, source=source,
                      published_at=NOW - timedelta(hours=hours))
    story.rewritten = text
    return story


# ---------------------------------------------------------------------------
# Feed parsing
# ---------------------------------------------------------------------------

def test_bbc_feed_keeps_its_summary() -> None:
    """BBC descriptions are real summaries and are worth keeping."""
    xml = f"""<?xml version="1.0"?><rss version="2.0"><channel>
    <item><title>Council votes on housing plan</title>
    <link>https://www.bbc.co.uk/news/articles/abc</link>
    <description>Members backed the proposal after a long debate.</description>
    <pubDate>{_rfc(NOW - timedelta(hours=1))}</pubDate></item>
    </channel></rss>"""
    stories = parse_feed(xml, default_source="BBC News")
    assert len(stories) == 1
    assert stories[0].summary.startswith("Members backed")
    assert stories[0].source == "BBC News"


def test_google_news_suffix_is_stripped_and_junk_description_dropped() -> None:
    """Google News appends ' - Publisher' and fills description with HTML links."""
    xml = f"""<?xml version="1.0"?><rss version="2.0"><channel>
    <item><title>Council votes on housing plan - CNN</title>
    <link>https://news.google.com/rss/articles/xyz</link>
    <description>&lt;ol&gt;&lt;li&gt;&lt;a href="h"&gt;Other headline&lt;/a&gt;&lt;/li&gt;&lt;/ol&gt;</description>
    <source url="https://cnn.com">CNN</source>
    <pubDate>{_rfc(NOW - timedelta(hours=1))}</pubDate></item>
    </channel></rss>"""
    stories = parse_feed(xml, strip_suffix=True)
    assert stories[0].title == "Council votes on housing plan"
    assert stories[0].summary == ""
    assert stories[0].source == "CNN"


def test_malformed_feed_returns_nothing_rather_than_raising() -> None:
    """A dead or garbled feed must cost us one source, not the whole run."""
    assert parse_feed("<not xml") == []
    assert parse_feed("") == []


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------

def test_stale_stories_are_dropped() -> None:
    fresh = _story("Fresh", "https://a/1", hours=3)
    stale = _story("Stale", "https://a/2", hours=50)
    kept = filter_fresh([fresh, stale], max_age_hours=24)
    assert [s.title for s in kept] == ["Fresh"]


def test_undated_stories_are_dropped_by_default() -> None:
    """A feed with no pubDate would otherwise resurface the same page daily."""
    undated = NewsStory(title="Evergreen", url="https://a/3", source="X")
    assert filter_fresh([undated], max_age_hours=24) == []
    assert len(filter_fresh([undated], max_age_hours=24, allow_undated=True)) == 1


def test_fresh_stories_come_back_newest_first() -> None:
    old = _story("Older", "https://a/1", hours=20)
    new = _story("Newer", "https://a/2", hours=1)
    assert [s.title for s in filter_fresh([old, new])] == ["Newer", "Older"]


def test_the_same_story_from_two_outlets_becomes_one_with_both_links() -> None:
    bbc = _story("Congress overturns veto on Epstein files law", "https://bbc/1")
    cnn = _story("Congress overturns veto on Epstein files law", "https://cnn/1",
                 source="CNN")
    merged = dedupe_stories([[bbc], [cnn]])
    assert len(merged) == 1
    assert "https://cnn/1" in merged[0].extra_urls


def test_identical_urls_are_never_posted_twice() -> None:
    a = _story("One", "https://a/1")
    b = _story("Different headline entirely about other things", "https://a/1")
    assert len(dedupe_stories([[a], [b]])) == 1


def test_broad_section_is_filtered_down_to_the_narrow_topic() -> None:
    """The AI topic draws on BBC technology, which is mostly not about AI."""
    ai = TOPICS_BY_KEY["ai"]
    assert matches_topic(_story("OpenAI releases a new model", "u"), ai)
    assert matches_topic(_story("Machine learning used in medicine", "u"), ai)
    assert not matches_topic(_story("Smartphone sales rise in Europe", "u"), ai)


def test_no_topic_accepts_an_unrelated_story() -> None:
    """This asserted the opposite before: that a topic with no gate takes
    anything. That was the defect which filed house fires under politics."""
    unrelated = _story("Anything at all", "u")
    for spec in TOPICS:
        assert not matches_topic(unrelated, spec), spec.key


def test_busiest_freshest_topic_leads_the_digest() -> None:
    busy = [_story(f"S{i}", f"https://a/{i}", hours=1) for i in range(4)]
    quiet = [_story("Only one", "https://b/1", hours=10)]
    assert topic_weight(busy) > topic_weight(quiet)
    assert topic_weight([]) == (0, 0, 0.0)


def test_the_most_covered_story_decides_which_topic_leads() -> None:
    """A story eight newsrooms ran outranks four nobody else picked up."""
    big = _story("Covered everywhere", "https://a/1", hours=3)
    big.extra_urls = ["https://b/1", "https://c/1", "https://d/1"]
    many_small = [_story(f"S{i}", f"https://e/{i}", hours=1) for i in range(4)]
    assert topic_weight([big]) > topic_weight(many_small)


def test_recency_breaks_a_tie_on_story_count() -> None:
    recent = [_story("A", "https://a/1", hours=1), _story("B", "https://a/2", hours=2)]
    older = [_story("C", "https://b/1", hours=9), _story("D", "https://b/2", hours=10)]
    assert topic_weight(recent) > topic_weight(older)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def test_topic_message_fits_discord_and_carries_every_part() -> None:
    spec = TOPICS_BY_KEY["politics"]
    stories = [_story(f"Headline number {i}", f"https://bbc/{i}") for i in range(3)]
    text, used = render_topic_message(spec, stories)
    assert len(text) <= DISCORD_LIMIT
    assert text.startswith("# POLITICS AND GOVERNMENT")
    assert text.count("## ") == 3
    assert len(used) == 3


def test_links_are_angle_bracketed_so_no_preview_card_can_appear() -> None:
    """Belt and braces with suppress_embeds: either alone kills the preview."""
    story = _story("A headline", "https://bbc/1")
    story.extra_urls = ["https://cnn/1"]
    text, _ = render_topic_message(TOPICS_BY_KEY["politics"], [story])
    assert "<https://bbc/1>" in text
    assert "<https://cnn/1>" in text
    assert "https://bbc/1>" in text and " https://bbc/1 " not in text


def test_stories_beyond_the_budget_are_left_for_tomorrow() -> None:
    """A trimmed story must not be recorded as posted, or it is lost."""
    spec = TOPICS_BY_KEY["politics"]
    stories = [_story(f"Headline {i}", f"https://bbc/{i}", text="word " * 120)
               for i in range(8)]
    text, used = render_topic_message(spec, stories)
    assert len(text) <= DISCORD_LIMIT
    assert 0 < len(used) < 8
    for story in used:
        assert story.title in text


def test_one_oversized_story_is_trimmed_rather_than_dropping_the_topic() -> None:
    spec = TOPICS_BY_KEY["politics"]
    giant = _story("A headline", "https://bbc/1", text="sentence here. " * 400)
    text, used = render_topic_message(spec, [giant])
    assert len(used) == 1
    assert len(text) <= DISCORD_LIMIT
    assert text.startswith("# POLITICS AND GOVERNMENT")


def test_a_story_with_no_text_is_skipped_not_posted_empty() -> None:
    spec = TOPICS_BY_KEY["politics"]
    empty = NewsStory(title="No body", url="https://bbc/1", source="BBC",
                      published_at=NOW)
    good = _story("Has body", "https://bbc/2")
    text, used = render_topic_message(spec, [empty, good])
    assert [s.title for s in used] == ["Has body"]
    assert "No body" not in text


def test_a_topic_with_nothing_renderable_produces_no_message() -> None:
    text, used = render_topic_message(TOPICS_BY_KEY["history"], [])
    assert text == "" and used == []


def test_rewritten_text_is_preferred_over_the_raw_summary() -> None:
    story = NewsStory(title="T", url="https://bbc/1", source="BBC",
                      summary="Raw feed summary.", published_at=NOW)
    assert story.best_text == "Raw feed summary."
    story.rewritten = "Plain English version."
    assert story.best_text == "Plain English version."


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------

def test_header_opens_with_prose_not_a_markdown_heading() -> None:
    """Push notifications render markdown raw, so a leading # shows literally."""
    header = build_header("<@&123>", NOW, topic_count=12, story_count=38)
    after_ping = header.split("\n", 1)[1].strip()
    assert not after_ping.startswith("#")
    assert not after_ping.startswith("*")
    assert "<@&123>" in header
    assert len(header) <= DISCORD_LIMIT


def test_header_states_the_date_and_the_counts() -> None:
    when = datetime(2026, 12, 19, 0, 0, tzinfo=timezone.utc)
    header = build_header("<@&1>", when, topic_count=12, story_count=38)
    assert "19 December 2026" in header
    assert "Saturday" in header
    assert "38 stories" in header and "12 topics" in header


def test_the_opening_line_varies_between_days() -> None:
    openers = {
        build_header("<@&1>", NOW, topic_count=1, story_count=1, seed=s).split("\n")[2]
        for s in range(12)
    }
    assert len(openers) > 1, "the digest would read identically every morning"


def test_header_renders_without_a_role_configured() -> None:
    header = build_header("", NOW, topic_count=1, story_count=1)
    assert "stories across" in header


# ---------------------------------------------------------------------------
# Topic table
# ---------------------------------------------------------------------------

def test_every_debate_forum_has_a_topic() -> None:
    assert len(TOPICS) == 15
    assert len({s.key for s in TOPICS}) == 15


def test_topics_without_a_section_feed_are_marked_wide_only() -> None:
    """These have no BBC section, so they must be allowed to search wider.

    Society is deliberately not among them: it now takes BBC's general UK
    feed, which is where the crime and local news that was polluting politics
    actually belongs.
    """
    for key in ("philosophy", "religion", "history"):
        assert TOPICS_BY_KEY[key].wide_only, key
        assert TOPICS_BY_KEY[key].query, f"{key} needs search terms"


def test_every_topic_has_a_query_to_fall_back_on() -> None:
    for spec in TOPICS:
        assert spec.query, f"{spec.key} has no fallback query"
        assert spec.heading.isupper()


def test_every_topic_has_classification_terms() -> None:
    """A topic with no include terms can never be reached by the classifier."""
    for spec in TOPICS:
        assert spec.include, f"{spec.key} has no include terms"


def test_society_takes_the_general_uk_feed() -> None:
    """General UK news is crime and local incidents; it belongs here."""
    assert "uk" in TOPICS_BY_KEY["society"].bbc_sections
    assert "uk" not in TOPICS_BY_KEY["politics"].bbc_sections


@pytest.mark.parametrize("spec", TOPICS, ids=lambda s: s.key)
def test_each_topic_renders_a_valid_message(spec) -> None:
    stories = [_story(f"Story {i}", f"https://bbc/{spec.key}/{i}") for i in range(3)]
    text, used = render_topic_message(spec, stories)
    assert text.startswith(f"# {spec.heading}")
    assert len(text) <= TOPIC_BUDGET
    assert len(used) == 3


# --------------------------------------------------------------------------
# Long explanations across two messages
#
# Bodies are full explanations rather than one-line summaries, so a topic's
# stories do not always fit one 2,000-character message. Continuing into a
# second message keeps coverage without shortening the explanations.
# --------------------------------------------------------------------------

from cogs.news import render_topic_messages  # noqa: E402

LONG_BODY = (
    "The United States Congress has voted to make the government's files public, "
    "going against the president, who had tried to stop the law. In the American "
    "system a president can refuse to approve a law, which is called a veto, but "
    "Congress can cancel that refusal if a large enough majority votes to do so. "
    "That is what happened this week. The law is now in force, so the documents "
    "must be released within a set period."
)


def test_three_full_explanations_fit_one_message() -> None:
    """The normal case: fuller bodies still fit without continuing."""
    spec = TOPICS_BY_KEY["politics"]
    stories = [_story(f"A reasonably long headline number {i}", f"https://bbc/{i}",
                      text=LONG_BODY) for i in range(3)]
    messages = render_topic_messages(spec, stories)
    assert len(messages) == 1
    assert len(messages[0][1]) == 3
    assert len(messages[0][0]) <= DISCORD_LIMIT


def test_a_topic_continues_rather_than_dropping_stories() -> None:
    spec = TOPICS_BY_KEY["politics"]
    stories = [_story(f"Headline number {i}", f"https://bbc/{i}",
                      text=LONG_BODY * 2) for i in range(4)]
    messages = render_topic_messages(spec, stories)
    assert len(messages) > 1, "long stories should continue, not vanish"
    for text, _used in messages:
        assert len(text) <= DISCORD_LIMIT


def test_continuation_messages_are_labelled() -> None:
    spec = TOPICS_BY_KEY["politics"]
    stories = [_story(f"Headline {i}", f"https://bbc/{i}", text=LONG_BODY * 2)
               for i in range(4)]
    messages = render_topic_messages(spec, stories)
    assert messages[0][0].startswith(f"# {spec.heading}\n")
    assert "(continued)" not in messages[0][0]
    for text, _ in messages[1:]:
        assert text.startswith(f"# {spec.heading} (continued)")


def test_no_story_appears_in_two_messages() -> None:
    spec = TOPICS_BY_KEY["politics"]
    stories = [_story(f"Headline {i}", f"https://bbc/{i}", text=LONG_BODY * 2)
               for i in range(4)]
    messages = render_topic_messages(spec, stories)
    urls = [s.url for _, used in messages for s in used]
    assert len(urls) == len(set(urls))


def test_continuation_is_capped_so_one_topic_cannot_flood_the_channel() -> None:
    spec = TOPICS_BY_KEY["politics"]
    stories = [_story(f"Headline {i}", f"https://bbc/{i}", text=LONG_BODY * 2)
               for i in range(30)]
    messages = render_topic_messages(spec, stories)
    assert len(messages) <= 2


def test_only_rendered_stories_are_returned_for_recording() -> None:
    """Stories pushed past the cap must stay eligible for tomorrow."""
    spec = TOPICS_BY_KEY["politics"]
    stories = [_story(f"Headline {i}", f"https://bbc/{i}", text=LONG_BODY * 2)
               for i in range(30)]
    messages = render_topic_messages(spec, stories)
    recorded = {s.url for _, used in messages for s in used}
    assert len(recorded) < len(stories)


def test_single_message_wrapper_still_returns_the_first() -> None:
    spec = TOPICS_BY_KEY["politics"]
    stories = [_story(f"Headline {i}", f"https://bbc/{i}", text=LONG_BODY)
               for i in range(3)]
    text, used = render_topic_message(spec, stories)
    first_text, first_used = render_topic_messages(spec, stories)[0]
    assert text == first_text and used == first_used


# --------------------------------------------------------------------------
# Classification
#
# Stories were previously filed by which feed carried them, so BBC's general
# UK feed put house fires and road accidents under "Politics and Government".
# Each story is now scored against all fifteen topics and filed where it
# scores highest.
# --------------------------------------------------------------------------

from utils.news_feeds import (  # noqa: E402
    MIN_TOPIC_SCORE,
    classify_story,
    distribute,
    score_topic,
)


def _classify(title: str, summary: str = "") -> str:
    story = NewsStory(title=title, url=f"https://bbc/{abs(hash(title))}",
                      source="BBC News", summary=summary, published_at=NOW)
    return classify_story(story)[0]


# The four stories that were actually misfiled in production.
@pytest.mark.parametrize("title,summary", [
    ("Three teens arrested after shopping centre disorder",
     "Three teenagers were arrested after causing disorder at the Bluewater "
     "shopping centre. Kent Police said a large number of officers attended."),
    ("Three dead in overnight house fire in Londonderry",
     "A house fire killed three adults at the scene. Police said two others "
     "were taken to hospital because they inhaled smoke."),
    ("Glasgow carnival ride accident 'was like watching a car crash'",
     "A 44-year-old woman was seriously injured on a ride and remains in "
     "hospital with life-threatening injuries."),
    ("Man, 87, dies and wife critical after pair hit by van",
     "An 87-year-old man died and his wife was left in critical condition "
     "after a van hit them while crossing a road."),
])
def test_crime_and_accidents_are_not_politics(title: str, summary: str) -> None:
    """Regression: these four were posted under Politics and Government."""
    assert _classify(title, summary) == "society"


@pytest.mark.parametrize("title,summary,expected", [
    ("Congress overturns president's veto on files law",
     "Lawmakers voted to override the veto.", "politics"),
    ("Prime minister announces cabinet reshuffle",
     "Downing Street confirmed new ministers.", "politics"),
    ("Supreme Court rules against government on asylum policy",
     "Judges delivered their verdict.", "law"),
    ("Former executive sentenced to six years for fraud",
     "The jury convicted him last month.", "law"),
    ("Inflation falls to lowest level in three years",
     "The central bank welcomed the figures.", "economics"),
    ("Ethicists question use of embryo screening",
     "A bioethics panel raised moral concerns.", "philosophy"),
    ("Pope calls for peace in Christmas address",
     "The pontiff spoke at the Vatican.", "religion"),
    ("Astronomers find water on distant exoplanet",
     "Researchers used a space telescope.", "science"),
    ("OpenAI releases new reasoning model",
     "The AI system outperforms earlier chatbots.", "ai"),
    ("Carbon emissions fall for third year running",
     "Climate scientists welcomed the drop.", "environment"),
    ("New vaccine cuts infection rates in trial",
     "Hospital patients saw fewer symptoms.", "health"),
    ("Archaeologists uncover Roman villa under car park",
     "The excavation revealed ancient mosaics.", "history"),
    ("Universities warn over tuition fee freeze",
     "Students and teachers protested.", "education"),
    ("UN Security Council votes on peacekeeping mandate",
     "Diplomats negotiated the treaty text.", "international"),
    ("Liverpool beat Arsenal in Premier League thriller",
     "Two goals in the final ten minutes.", "sports"),
    ("Netflix drama sweeps the awards season",
     "The series won four BAFTA nominations.", "entertainment"),
])
def test_stories_are_filed_where_they_belong(title: str, summary: str,
                                             expected: str) -> None:
    assert _classify(title, summary) == expected


def test_every_topic_can_be_reached_by_classification() -> None:
    """A topic no story can ever reach would silently never be posted."""
    reachable = {
        _classify(" ".join(spec.include[:4]), " ".join(spec.include[4:8]))
        for spec in TOPICS
    }
    missing = {spec.key for spec in TOPICS} - reachable
    assert not missing, f"unreachable topics: {sorted(missing)}"


def test_an_excluded_term_vetoes_the_topic_outright() -> None:
    """Veto rather than subtract: political words in an accident report must
    not be able to out-vote the fact that it is an accident."""
    politics = TOPICS_BY_KEY["politics"]
    story = NewsStory(
        title="Man dies in crash near parliament",
        url="https://bbc/1", source="BBC",
        summary="The government minister said the election campaign would continue.",
        published_at=NOW,
    )
    assert score_topic(story, politics) == 0
    assert classify_story(story)[0] != "politics"


def test_an_unclassifiable_story_is_dropped_not_dumped_somewhere() -> None:
    assert _classify("Local shop changes its opening hours") == ""


def test_a_single_passing_word_is_not_enough() -> None:
    """One mention in a summary must not file a story under that topic."""
    story = NewsStory(title="Bakery opens on the high street", url="https://bbc/1",
                      source="BBC", summary="The owner mentioned the economy.",
                      published_at=NOW)
    assert score_topic(story, TOPICS_BY_KEY["economics"]) < MIN_TOPIC_SCORE


def test_headline_hits_outweigh_summary_hits() -> None:
    in_title = NewsStory(title="Election results announced", url="https://bbc/1",
                         source="BBC", summary="", published_at=NOW)
    in_summary = NewsStory(title="A quiet day in the village", url="https://bbc/2",
                           source="BBC", summary="Someone mentioned the election.",
                           published_at=NOW)
    politics = TOPICS_BY_KEY["politics"]
    assert score_topic(in_title, politics) > score_topic(in_summary, politics)


def test_short_terms_match_whole_words_only() -> None:
    """'ai' must not match inside 'said', 'mp' must not match inside 'camp'."""
    story = NewsStory(title="He said the camp was quiet", url="https://bbc/1",
                      source="BBC", summary="", published_at=NOW)
    assert score_topic(story, TOPICS_BY_KEY["ai"]) == 0
    assert score_topic(story, TOPICS_BY_KEY["politics"]) == 0


def test_distribute_sorts_a_mixed_pool_into_topics() -> None:
    pool = [
        NewsStory(title="Election results announced", url="https://bbc/1",
                  source="BBC", published_at=NOW),
        NewsStory(title="Man arrested after shopping centre disorder",
                  url="https://bbc/2", source="BBC", published_at=NOW),
        NewsStory(title="Liverpool beat Arsenal in Premier League match",
                  url="https://bbc/3", source="BBC", published_at=NOW),
        NewsStory(title="Nothing much happened here today", url="https://bbc/4",
                  source="BBC", published_at=NOW),
    ]
    buckets = distribute(pool)
    assert buckets["politics"][0].url == "https://bbc/1"
    assert buckets["society"][0].url == "https://bbc/2"
    assert buckets["sports"][0].url == "https://bbc/3"
    assert not any("https://bbc/4" in s.url for v in buckets.values() for s in v)


def test_no_story_lands_in_two_topics() -> None:
    pool = [
        NewsStory(title="Election results announced", url="https://bbc/1",
                  source="BBC", published_at=NOW),
        NewsStory(title="Supreme Court delivers verdict on appeal",
                  url="https://bbc/2", source="BBC", published_at=NOW),
    ]
    buckets = distribute(pool)
    urls = [s.url for stories in buckets.values() for s in stories]
    assert len(urls) == len(set(urls))


def test_tracking_parameters_are_stripped_from_links() -> None:
    """BBC's feed appends at_medium/at_campaign to every URL."""
    from utils.web_search import _normalise_url
    dirty = "https://www.bbc.co.uk/news/articles/abc?at_medium=RSS&at_campaign=rss"
    assert _normalise_url(dirty) == "https://www.bbc.co.uk/news/articles/abc"


def test_plurals_match_their_singular_term() -> None:
    """Listing every word form by hand is what breaks first."""
    assert _classify("Ethicists question embryo screening",
                     "A bioethics panel raised moral concerns.") == "philosophy"
    assert _classify("Archaeologists uncover Roman villa",
                     "The excavation revealed ancient mosaics.") == "history"
    assert _classify("Universities warn over tuition fees",
                     "Students and teachers protested.") == "education"


# --------------------------------------------------------------------------
# Trust and prominence
#
# Sourcing from one broadcaster gave a national digest and a single point of
# failure. The pool is now drawn worldwide and filtered against an allowlist,
# which is the only guard that actually works: there is no finite list of
# unreliable sites, so anything built on exclusion leaks.
# --------------------------------------------------------------------------

from utils.news_feeds import filter_trusted, rank_stories  # noqa: E402
from utils.news_sources import (  # noqa: E402
    TRUSTED_REGIONS,
    TRUSTED_SOURCES,
    is_trusted,
    region_counts,
    source_name,
    source_region,
    source_tier,
)


def _sourced(title: str, url: str, publisher: str, *, hours: int = 2) -> NewsStory:
    story = NewsStory(title=title, url=url, source="", publisher_url=publisher,
                      published_at=NOW - timedelta(hours=hours))
    story.rewritten = "Body."
    return story


@pytest.mark.parametrize("url", [
    "https://www.bbc.co.uk/news/articles/abc",
    "https://edition.cnn.com/2026/12/19/story",
    "https://www.thehindu.com/news/national/story",
    "https://www3.nhk.or.jp/nhkworld/en/news/story",
    "https://www.dw.com/en/story/a-123",
    "https://apnews.com/article/story",
    "https://www.reuters.com/world/story",
    "https://www.aljazeera.com/news/2026/story",
    "https://www.abc.net.au/news/story",
    "https://www.cbc.ca/news/story",
])
def test_vetted_outlets_are_allowed(url: str) -> None:
    assert is_trusted(url)
    assert source_name(url)


@pytest.mark.parametrize("url", [
    "https://totally-fake-news-daily.example/story",
    "https://somerandomblog.wordpress.com/post",
    "https://news.google.com/rss/articles/xyz",
    "https://content-farm.biz/article/1",
    "https://bbc-news-live.example/fake",
])
def test_untrusted_and_lookalike_domains_are_blocked(url: str) -> None:
    """A fabricated story on an invented domain must never reach the digest."""
    assert not is_trusted(url)


def test_a_lookalike_domain_does_not_inherit_trust() -> None:
    """Subdomain matching must not let 'bbc.co.uk.evil.example' through."""
    assert is_trusted("https://news.bbc.co.uk/story")
    assert not is_trusted("https://bbc.co.uk.evil.example/story")


def test_filter_trusted_drops_unvetted_stories_and_names_the_publisher() -> None:
    pool = [
        _sourced("Real story", "https://news.google.com/rss/a1", "https://www.reuters.com"),
        _sourced("Fake story", "https://news.google.com/rss/a2", "https://fake.example"),
    ]
    kept = filter_trusted(pool)
    assert len(kept) == 1
    assert kept[0].source == "Reuters"


def test_a_google_news_link_is_judged_by_its_publisher_not_the_redirect() -> None:
    """Every Google News link is news.google.com until fetched, so the
    allowlist has to read the feed's <source url> instead."""
    story = _sourced("Story", "https://news.google.com/rss/articles/x",
                     "https://www.thehindu.com")
    assert story.trust_url == "https://www.thehindu.com"
    assert filter_trusted([story])


def test_feed_parsing_captures_the_publisher_url() -> None:
    xml = f"""<?xml version="1.0"?><rss version="2.0"><channel>
    <item><title>Story - Reuters</title>
    <link>https://news.google.com/rss/articles/abc</link>
    <source url="https://www.reuters.com">Reuters</source>
    <pubDate>{_rfc(NOW - timedelta(hours=1))}</pubDate></item>
    </channel></rss>"""
    story = parse_feed(xml, strip_suffix=True)[0]
    assert story.publisher_url == "https://www.reuters.com"
    assert is_trusted(story.trust_url)


def test_outlet_count_measures_how_widely_a_story_was_covered() -> None:
    story = _story("Big story", "https://bbc/1")
    assert story.outlet_count == 1
    story.extra_urls = ["https://cnn/1", "https://reuters/1"]
    assert story.outlet_count == 3


def test_widely_covered_stories_rank_above_recent_ones() -> None:
    """Coverage beats recency: that is what makes a story major."""
    widely = _story("Covered everywhere", "https://a/1", hours=8)
    widely.extra_urls = ["https://b/1", "https://c/1"]
    recent = _story("Just filed, nobody else has it", "https://d/1", hours=1)
    assert rank_stories([recent, widely])[0].title == "Covered everywhere"


def test_the_more_authoritative_outlet_is_cited_first() -> None:
    """Wire services outrank papers that ran the same wire copy."""
    paper = _sourced("UN votes on mandate", "https://news.google.com/a1",
                     "https://www.ndtv.com")
    wire = _sourced("UN votes on mandate", "https://news.google.com/a2",
                    "https://www.reuters.com")
    merged = filter_trusted(dedupe_stories([[paper], [wire]]))
    assert len(merged) == 1
    assert merged[0].source == "Reuters"
    assert merged[0].outlet_count == 2


def test_the_allowlist_spans_more_than_the_anglosphere() -> None:
    """Pulling from one national broadcaster is what made this UK-heavy."""
    for region in ("india", "asia", "africa", "mideast", "europe",
                   "americas", "oceania"):
        assert region in TRUSTED_REGIONS, region
    assert len(set(TRUSTED_SOURCES)) >= 80


def test_region_counts_can_detect_a_one_country_digest() -> None:
    urls = ["https://www.bbc.co.uk/a", "https://www.thehindu.com/b",
            "https://www.aljazeera.com/c", "https://apnews.com/d"]
    counts = region_counts(urls)
    assert counts["uk"] == 1 and counts["india"] == 1
    assert counts["mideast"] == 1 and counts["global"] == 1


def test_wire_services_are_the_top_tier() -> None:
    assert source_tier("https://www.reuters.com/x") == 1
    assert source_tier("https://apnews.com/x") == 1
    assert source_tier("https://fake.example/x") > 3


def test_region_is_reported_for_display() -> None:
    assert source_region("https://www.thehindu.com/x") == "india"
    assert source_region("https://www.abc.net.au/x") == "oceania"
    assert source_region("https://unknown.example/x") == "unknown"


# --------------------------------------------------------------------------
# Scheduling and configuration
#
# The digest silently never ran for four days because NEWS_CHANNEL_ID was
# absent from .env: the loop returned on its first line every tick, which is
# indistinguishable from a working bot with nothing to say.
# --------------------------------------------------------------------------

from unittest.mock import MagicMock  # noqa: E402

import discord  # noqa: E402

from cogs.news import NewsCog  # noqa: E402
from config import Config  # noqa: E402


def _cog(**overrides):
    bot = MagicMock()
    channel = overrides.pop("_channel", "default")
    bot.config = Config(token="dummy", **overrides)
    if channel == "default":
        channel = MagicMock(spec=discord.TextChannel) if overrides.get(
            "news_channel_id") else None
    bot.get_channel.return_value = channel
    cog = NewsCog.__new__(NewsCog)
    cog.bot = bot
    cog._running = False
    cog._last_run_date = ""
    return cog


def test_missing_channel_id_is_reported_loudly(caplog) -> None:
    """The exact production failure: no NEWS_* keys at all."""
    with caplog.at_level("WARNING"):
        _cog()._report_schedule()
    assert caplog.records
    message = caplog.records[0].getMessage()
    assert "will NOT run" in message
    assert "NEWS_CHANNEL_ID" in message


def test_an_invisible_channel_is_distinguished_from_an_unset_one(caplog) -> None:
    with caplog.at_level("WARNING"):
        _cog(news_channel_id=999, news_role_id=1, _channel=None)._report_schedule()
    message = caplog.records[0].getMessage()
    assert "not visible" in message
    assert "NEWS_CHANNEL_ID is not set" not in message


def test_a_missing_role_is_flagged_even_though_posting_would_work(caplog) -> None:
    with caplog.at_level("WARNING"):
        _cog(news_channel_id=123)._report_schedule()
    assert "NEWS_ROLE_ID" in caplog.records[0].getMessage()


def test_a_configured_digest_announces_its_next_run(caplog) -> None:
    with caplog.at_level("INFO"):
        _cog(news_channel_id=123, news_role_id=456,
             news_hour_utc=0)._report_schedule()
    message = caplog.records[-1].getMessage()
    assert "armed" in message
    assert "00:00 UTC" in message
    assert "next run in" in message


def test_disabled_is_reported_rather_than_silent(caplog) -> None:
    with caplog.at_level("WARNING"):
        _cog(news_enabled=False, news_channel_id=1,
             news_role_id=2)._report_schedule()
    assert "NEWS_ENABLED" in caplog.records[0].getMessage()


# --------------------------------------------------------------------------
# Category picker
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_autocomplete_offers_every_category() -> None:
    """The topic parameter was free text, so the names were undiscoverable."""
    choices = await NewsCog.topic_autocomplete(_cog(), MagicMock(), "")
    assert len(choices) == len(TOPICS) == 15
    assert {c.value for c in choices} == {spec.key for spec in TOPICS}


@pytest.mark.asyncio
async def test_autocomplete_filters_as_you_type() -> None:
    cog = _cog()
    assert [c.value for c in
            await NewsCog.topic_autocomplete(cog, MagicMock(), "sci")] == ["science"]
    assert [c.value for c in
            await NewsCog.topic_autocomplete(cog, MagicMock(), "relig")] == ["religion"]


@pytest.mark.asyncio
async def test_autocomplete_matches_the_display_heading_too() -> None:
    """Someone typing "artificial" should find the ai category."""
    choices = await NewsCog.topic_autocomplete(_cog(), MagicMock(), "artificial")
    assert [c.value for c in choices] == ["ai"]


@pytest.mark.asyncio
async def test_autocomplete_never_exceeds_discords_limit() -> None:
    choices = await NewsCog.topic_autocomplete(_cog(), MagicMock(), "")
    assert len(choices) <= 25


# --------------------------------------------------------------------------
# Per-category sourcing
# --------------------------------------------------------------------------

def test_every_category_has_a_source_of_its_own() -> None:
    """A category with neither a curated section nor a query is unreachable."""
    for spec in TOPICS:
        assert spec.google_topics or spec.query, spec.key


def test_categories_without_a_curated_section_still_have_a_search() -> None:
    for key in ("law", "philosophy", "religion", "history", "education"):
        spec = TOPICS_BY_KEY[key]
        assert not spec.google_topics
        assert len(spec.query) > 20, f"{key} needs a real search query"


def test_queries_are_search_expressions_not_keyword_soup() -> None:
    """Bare term lists match loosely; OR expressions target the category."""
    for spec in TOPICS:
        assert " OR " in spec.query, f"{spec.key}: {spec.query!r}"


def test_the_pool_draws_on_several_editions_and_sections() -> None:
    from utils.news_feeds import POOL_REGIONS
    sections = {t for spec in TOPICS for t in spec.google_topics}
    assert len(POOL_REGIONS) >= 3, "one edition gives a one-country digest"
    assert len(sections) >= 6, "narrow categories starve on a general feed alone"


def test_business_and_sport_map_to_their_own_curated_sections() -> None:
    assert "BUSINESS" in TOPICS_BY_KEY["economics"].google_topics
    assert "SPORTS" in TOPICS_BY_KEY["sports"].google_topics
    assert "HEALTH" in TOPICS_BY_KEY["health"].google_topics
    assert "WORLD" in TOPICS_BY_KEY["international"].google_topics
