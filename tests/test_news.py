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


def test_topics_without_a_must_match_accept_everything() -> None:
    assert matches_topic(_story("Anything at all", "u"), TOPICS_BY_KEY["politics"])


def test_busiest_freshest_topic_leads_the_digest() -> None:
    busy = [_story(f"S{i}", f"https://a/{i}", hours=1) for i in range(4)]
    quiet = [_story("Only one", "https://b/1", hours=10)]
    assert topic_weight(busy) > topic_weight(quiet)
    assert topic_weight([]) == (0, 0.0)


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
    """These have no BBC section, so they must be allowed to search wider."""
    for key in ("philosophy", "religion", "history", "society"):
        assert TOPICS_BY_KEY[key].wide_only, key
        assert TOPICS_BY_KEY[key].query, f"{key} needs search terms"


def test_every_topic_has_a_query_to_fall_back_on() -> None:
    for spec in TOPICS:
        assert spec.query, f"{spec.key} has no fallback query"
        assert spec.heading.isupper()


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
