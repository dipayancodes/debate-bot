"""Tests for plain-text Topic of the Day/Week rendering and keyless search parsing."""

from __future__ import annotations

import pytest

from cogs.topics import render_topic_plaintext
from utils.web_search import (
    SearchResult,
    dedupe_results,
    parse_ddg_html,
    parse_news_rss,
)


def _topic(**overrides: object) -> dict:
    data = {
        "motion": "Should phones be banned in schools?",
        "background": "Several countries brought in classroom phone bans this year.",
        "args_for": ["Students focus better.", "Less policing of screens.", "Less corridor filming."],
        "args_against": ["Parents cannot reach children.", "Phones aid accessibility.", "Punishes the well behaved."],
        "key_terms": ["screen time", "attention span"],
        "sources": [
            {"source": "BBC News", "url": "https://bbc.co.uk/a", "published": "2026-12-18"},
            {"source": "The Guardian", "url": "https://theguardian.com/b", "published": "2026-12-17"},
        ],
        "is_live": True,
    }
    data.update(overrides)  # type: ignore[arg-type]
    return data


def test_daily_post_is_plain_text_with_every_section() -> None:
    out = render_topic_plaintext(_topic(), "Education", kind="daily", role_mention="<@&42>")
    assert out.startswith("<@&42>")
    assert "TOPIC OF THE DAY" in out
    assert "Should phones be banned in schools?" in out
    assert "Strongest arguments FOR" in out
    assert "Strongest arguments AGAINST" in out
    assert "Worth knowing:" in out
    assert "[BBC News](https://bbc.co.uk/a)" in out
    assert "Category: Education" in out
    # Plain text only -- nothing that implies an embed payload.
    assert "embed" not in out.lower()
    assert len(out) <= 2000


def test_weekly_post_has_no_role_ping_and_week_stamp() -> None:
    out = render_topic_plaintext(_topic(), "Society", kind="weekly")
    assert "TOPIC OF THE WEEK" in out
    assert out.lstrip().startswith("🗓️")
    assert "Week of" in out
    assert "<@&" not in out


def test_missing_sections_are_omitted_not_blank() -> None:
    out = render_topic_plaintext(
        _topic(background="", key_terms=[], sources=[], is_live=False),
        "Open Topics",
        kind="daily",
    )
    assert "Worth knowing" not in out
    assert "🔗 Sources" not in out
    assert "Background reference" in out
    assert "\n\n\n" not in out  # no empty gaps left behind
    assert "Strongest arguments FOR" in out


def test_long_content_is_trimmed_under_the_discord_limit() -> None:
    out = render_topic_plaintext(
        _topic(
            background="word " * 900,
            args_for=["A very long argument. " * 20] * 3,
            args_against=["Another long argument. " * 20] * 3,
            sources=[
                {"source": f"Outlet {i}", "url": f"https://example{i}.com/story", "published": "2026-12-18"}
                for i in range(8)
            ],
        ),
        "Science",
        kind="weekly",
    )
    assert len(out) <= 2000
    # The topic itself must survive trimming; it is the whole point of the post.
    assert "Should phones be banned in schools?" in out


def test_source_names_cannot_break_markdown_links() -> None:
    out = render_topic_plaintext(
        _topic(sources=[{"source": "Evil [name] here", "url": "https://x.com/a", "published": ""}]),
        "Media",
        kind="daily",
    )
    assert "[Evil (name) here](https://x.com/a)" in out


def test_sources_without_a_url_are_dropped() -> None:
    out = render_topic_plaintext(
        _topic(sources=[{"source": "No link", "url": ""}, {"source": "Good", "url": "https://ok.com/x"}]),
        "Media",
        kind="daily",
    )
    assert "No link" not in out
    assert "[Good](https://ok.com/x)" in out


# --------------------------------------------------------------------------
# Keyless search parsing
# --------------------------------------------------------------------------

NEWS_RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Headline one</title><link>https://news.google.com/rss/articles/AAA?oc=5</link>
<pubDate>Thu, 18 Dec 2026 09:14:00 GMT</pubDate><description>&lt;a&gt;x&lt;/a&gt;</description>
<source url="https://bbc.co.uk">BBC News</source></item>
<item><title>Headline two</title><link>https://news.google.com/rss/articles/BBB?oc=5</link>
<pubDate>Wed, 17 Dec 2026 18:02:00 GMT</pubDate><description>y</description>
<source url="https://theguardian.com">The Guardian</source></item>
<item><title>No link</title><link></link></item>
</channel></rss>"""

DDG_HTML = """<html><body>
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fpage&amp;rut=z">Example &amp;amp; Co</a>
<a class="result__snippet" href="#">A <b>bold</b> snippet.</a></div>
</body></html>"""


def test_news_rss_parsing() -> None:
    results = parse_news_rss(NEWS_RSS)
    assert len(results) == 2  # the item with an empty <link> is skipped
    assert results[0].source == "BBC News"
    assert results[0].published == "2026-12-18"
    assert results[0].origin == "news"


def test_news_results_dedupe_by_publisher_not_host() -> None:
    """All Google News links share news.google.com; dedupe must use the publisher."""
    results = parse_news_rss(NEWS_RSS)
    assert {r.outlet_key for r in results} == {"bbc news", "the guardian"}
    merged = dedupe_results((results,), limit=5)
    assert len(merged) == 2


def test_ddg_parsing_unwraps_redirects_and_entities() -> None:
    results = parse_ddg_html(DDG_HTML)
    assert len(results) == 1
    assert results[0].url == "https://example.org/page"
    assert results[0].title == "Example & Co"
    assert "<b>" not in results[0].snippet


def test_tracking_parameters_are_stripped() -> None:
    html = (
        '<a class="result__a" href="https://example.com/x?utm_source=ddg&amp;gclid=1&amp;id=7">T</a>'
    )
    result = parse_ddg_html(html)[0]
    assert "utm_source" not in result.url and "gclid" not in result.url
    assert "id=7" in result.url


def test_dedupe_keeps_one_article_per_outlet() -> None:
    a = [SearchResult("A1", "https://site-a.com/1", origin="web")]
    b = [
        SearchResult("A2", "https://site-a.com/2", origin="web"),
        SearchResult("B1", "https://site-b.com/1", origin="web"),
    ]
    merged = dedupe_results((a, b), limit=10)
    assert [r.title for r in merged] == ["A1", "B1"]


@pytest.mark.parametrize("payload", ["", "not xml at all", "<rss><channel>"])
def test_malformed_feeds_return_no_results(payload: str) -> None:
    assert parse_news_rss(payload) == []
