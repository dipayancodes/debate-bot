"""Every story of the daily news also opens a post in the debate forum of its topic."""

from __future__ import annotations

import asyncio
import io
import re
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import discord
import pytest
from PIL import Image

import cogs.news as news_cog
import utils.news_pictures as news_pictures
from cogs.news import DISCORD_LIMIT, NewsCog, _story_block, forum_post, news_tags
from config import Config, load_config
from utils.news_feeds import TOPICS, TOPICS_BY_KEY, NewsStory, parse_feed
from utils.news_pictures import as_jpeg, find_pictures, is_usable, picture_in_page

HEADLINE = "Mother of Henry Nowak's killer launches legal challenge ahead of deportation"
BODY = "Kiran Kaur is facing forced removal from the country. A judge had said she could not ask a higher court to review it."
PAGE = "https://www.bbc.co.uk/news/articles/cm2dd4wnnnpko"


def story(title: str = HEADLINE, url: str = PAGE, **more: Any) -> NewsStory:
    return NewsStory(title=title, url=url, source=more.pop("source", "BBC News"), summary=more.pop("summary", BODY), **more)


def photo(width: int = 1600, height: int = 900, kind: str = "JPEG", mode: str = "RGB", color: Any = (200, 30, 30)) -> bytes:
    saved = io.BytesIO()
    Image.new(mode, (width, height), color).save(saved, kind)
    return saved.getvalue()


# ---------------------------------------------------------------------------
# Which forum, and what the post says
# ---------------------------------------------------------------------------


def test_every_topic_has_its_forum_in_the_settings() -> None:
    settings = Path(".env.example").read_text(encoding="utf-8")
    names = re.findall(r'"([a-z-]+)": "(FORUM_[A-Z_]+)"', Path("config.py").read_text(encoding="utf-8"))
    ids = {name: re.search(rf"^{key}=(\d{{17,}})$", settings, re.M) for name, key in names}
    assert len(TOPICS) == 15 and len({spec.forum for spec in TOPICS}) == 15
    assert all(ids.get(spec.forum) for spec in TOPICS)
    assert TOPICS_BY_KEY["law"].forum == "law-and-justice"


def test_a_post_has_the_headline_as_title_and_the_same_text_and_links_as_the_news() -> None:
    told = story(extra_urls=["https://www.theguardian.com/uk/1"], rewritten="She will now have a hearing. " * 15)
    title, text = forum_post(told)
    assert title == HEADLINE
    assert text.endswith(f"\nSources: BBC News <{PAGE}> · The Guardian <https://www.theguardian.com/uk/1>")
    assert _story_block(told, told.best_text.strip()) == f"## {title}\n{text}\n\n"


def test_a_long_headline_is_cut_in_the_title_only() -> None:
    long = "Government announces a sweeping review of every single rule about deportation after a legal challenge in court"
    title, text = forum_post(story(long))
    assert len(title) <= 100 and title.endswith("…") and long.startswith(title[:-1])
    assert text.startswith(f"**{long}**\n{BODY}")
    assert len(forum_post(story("W" * 300))[0]) <= 100


def test_a_long_text_ends_with_a_whole_sentence_and_keeps_its_links() -> None:
    _title, text = forum_post(story("H " * 60, rewritten="The court will decide on Monday. " * 90))
    assert len(text) <= DISCORD_LIMIT
    assert text.endswith(f"on Monday.\nSource: BBC News <{PAGE}>")


def _forum(name: str = "law-and-justice", tags: tuple[str, ...] = (), required: bool = False) -> MagicMock:
    forum = MagicMock(spec=discord.ForumChannel)
    forum.name, forum.create_thread = name, AsyncMock()
    forum.available_tags = [discord.ForumTag(name=tag) for tag in tags]
    forum.flags = SimpleNamespace(require_tag=required)
    return forum


@pytest.mark.parametrize(("tags", "required", "used"), [
    ((), False, []), (("Law", "News"), False, ["News"]), (("Law", "News"), True, ["News"]),
    (("Law", "Crime"), False, []), (("Law", "Crime"), True, ["Law"]),
])
def test_a_tag_is_used_when_it_fits_or_is_required(tags: tuple[str, ...], required: bool, used: list[str]) -> None:
    assert [tag.name for tag in news_tags(_forum(tags=tags, required=required))] == used


# ---------------------------------------------------------------------------
# Finding a picture
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("head", "found"), [
    ('<meta property="og:image" content="https://cdn.example.org/a.jpg?w=1&amp;h=2">', "https://cdn.example.org/a.jpg?w=1&h=2"),
    ("<meta content='/img/a.jpg' property='og:image' data-x>", "https://www.bbc.co.uk/img/a.jpg"),
    ('<META NAME="twitter:image" CONTENT="https://cdn.example.org/t.jpg"/>', "https://cdn.example.org/t.jpg"),
    ('<meta name="twitter:image" content="https://a.org/t.jpg"><meta property="og:image" content="https://a.org/o.jpg">', "https://a.org/o.jpg"),
    # The site's logo stands in for a picture: the next one named is used, if there is one
    ('<meta property="og:image" content="https://a.org/og-default.png"><meta name="twitter:image" content="https://a.org/t.jpg">', "https://a.org/t.jpg"),
    ('<meta property="og:image" content="https://a.org/site-logo.png">', ""),
    ('<meta property="og:title" content="https://a.org/a.jpg"><meta property="og:image" content="">', ""),
    ("<p>no picture</p>", ""),
])
def test_the_picture_an_article_names(head: str, found: str) -> None:
    assert picture_in_page(f"<html><head>{head}</head>", PAGE) == found


@pytest.mark.parametrize(("address", "usable"), [
    ("https://ichef.bbci.co.uk/news/1024/branded_news/ab12/live/cd.jpg", True),
    ("https://a.org/analogous-defaults-and-logorrhea.jpg", True),
    ("https://a.org/new-logo-files/minister.jpg", True),
    ("https://a.org/logo.svg", False), ("https://a.org/share-placeholder-v2.png", False), ("https://a.org/icon.svg", False),
    ("http://169.254.169.254/latest/meta-data", False), ("https://[::1]/a.jpg", False), ("http://localhost/a.jpg", False),
    ("https://nas.local/a.jpg", False), ("ftp://a.org/a.jpg", False), ("data:image/png;base64,AAAA", False),
    ("https://[broken/a.jpg", False), ("", False),
])
def test_what_counts_as_the_address_of_a_picture(address: str, usable: bool) -> None:
    assert is_usable(address) is usable


def test_a_feed_can_name_a_picture_too() -> None:
    feed = """<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/"><channel>
      <item><title>Court hears the appeal of a mother</title><link>https://a.org/1</link>
        <media:thumbnail width="240" url="https://a.org/small.jpg"/>
        <media:group><media:content medium="image" width="1200" url="https://a.org/big.jpg"/>
        <media:content type="video/mp4" width="1920" url="https://a.org/film.mp4"/></media:group></item>
      <item><title>Judges go on strike over their pay</title><link>https://a.org/2</link>
        <enclosure type="audio/mpeg" url="https://a.org/talk.mp3"/><source url="https://a.org/feed.jpg">A</source></item>
      <item><title>New law about bicycles is passed</title><link>https://a.org/3</link>
        <media:content url="https://a.org/bike.JPG?x=1"/></item>
      <item><title>Prison for a former mayor</title><link>https://a.org/4</link>
        <media:thumbnail url="https://a.org/mayor"/></item></channel></rss>"""
    assert [found.picture for found in parse_feed(feed)] == [
        "https://a.org/big.jpg", "", "https://a.org/bike.JPG?x=1", "https://a.org/mayor",
    ]


def test_a_picture_is_saved_again_in_a_format_every_phone_shows() -> None:
    wide = Image.open(io.BytesIO(as_jpeg(photo(3000, 1500, "PNG")) or b""))
    assert (wide.format, wide.mode, wide.size) == ("JPEG", "RGB", (1280, 640))
    small = Image.open(io.BytesIO(as_jpeg(photo(240, 135, "WEBP")) or b""))
    assert (small.format, small.size) == ("JPEG", (240, 135))
    see_through = Image.open(io.BytesIO(as_jpeg(photo(400, 300, "PNG", "RGBA", (0, 0, 0, 0))) or b""))
    assert min(see_through.getpixel((200, 150))) > 250      # white, not black


@pytest.mark.parametrize("data", [
    b"", b"<html>Not found</html>", photo()[:4000], photo(1, 1), photo(199, 150), photo(300, 100), photo(2000, 200), photo(300, 1200),
], ids=["nothing", "a web page", "cut off", "a pixel", "narrow", "low", "a banner", "a column"])
def test_what_is_not_fit_to_post(data: bytes) -> None:
    assert as_jpeg(data) is None


def test_a_gigantic_picture_is_not_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(news_pictures, "MOST_PIXELS", 1000 * 1000)
    assert as_jpeg(photo(1100, 1000)) is None and as_jpeg(photo(1000, 1000)) is not None


class Web:
    """The addresses that exist, and what is asked for."""

    def __init__(self, pages: dict[str, Any]) -> None:
        self.pages, self.asked = pages, []

    async def __aenter__(self) -> Web:
        return self

    async def __aexit__(self, *_: Any) -> None:
        return None

    def get(self, address: str, **_options: Any) -> Any:
        self.asked.append(address)
        page = self.pages.get(address, 404)
        code, page = page if isinstance(page, tuple) else (page if isinstance(page, int) else 200, page)
        web = self

        class Answer:
            status = code
            url = address

            async def __aenter__(self) -> Any:
                if page is TimeoutError:
                    raise asyncio.TimeoutError
                if page == "hangs":
                    await asyncio.sleep(20)
                self.content = self
                return self

            async def __aexit__(self, *_: Any) -> None:
                return None

            async def iter_chunked(self, size: int) -> Any:
                data = page if isinstance(page, bytes) else str(page).encode()
                for start in range(0, len(data), size):
                    web.read = start + size
                    yield data[start:start + size]

        return Answer()


def names(address: str) -> str:
    return f'<head><meta property="og:image" content="{address}"></head>'


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Any:
    def build(pages: dict[str, Any]) -> Web:
        found = Web(pages)
        monkeypatch.setattr(news_pictures, "news_session", lambda: found)
        return found
    return build


SECOND = "https://www.theguardian.com/uk/1"


@pytest.mark.asyncio
async def test_the_picture_comes_from_the_article_that_is_linked_first(web: Any) -> None:
    seen = web({PAGE: names("https://cdn.a.org/1.jpg"), "https://cdn.a.org/1.jpg": photo()})
    found, = await find_pictures([story(extra_urls=[SECOND], picture="https://cdn.a.org/feed.jpg")])
    assert found is not None and found.outlet == "BBC News" and found.data.startswith(b"\xff\xd8")
    assert seen.asked == [PAGE, "https://cdn.a.org/1.jpg"]


@pytest.mark.asyncio
@pytest.mark.parametrize("page", [
    (403, names("https://cdn.a.org/blocked.jpg")), TimeoutError, "<p>no picture</p>",
    names("https://cdn.a.org/gone.jpg"), names("https://cdn.a.org/tiny.jpg"),
], ids=["refused", "too slow", "none named", "gone", "too small"])
async def test_the_feed_and_then_the_next_outlet_help_out(web: Any, page: Any) -> None:
    pages = {PAGE: page, "https://cdn.a.org/tiny.jpg": photo(10, 10), "https://cdn.a.org/blocked.jpg": photo(), SECOND: names("https://cdn.a.org/2.jpg"),
             "https://cdn.a.org/2.jpg": photo(), "https://cdn.a.org/feed.jpg": photo(480, 270)}
    web(pages)
    from_feed, = await find_pictures([story(extra_urls=[SECOND], picture="https://cdn.a.org/feed.jpg")])
    assert from_feed is not None and from_feed.outlet == "BBC News" and Image.open(io.BytesIO(from_feed.data)).size == (480, 270)
    web(pages)
    from_the_next, = await find_pictures([story(extra_urls=[SECOND])])
    assert from_the_next is not None and from_the_next.outlet == "The Guardian"


@pytest.mark.asyncio
async def test_a_picture_the_site_shows_everywhere_is_not_used_twice(web: Any) -> None:
    other = "https://www.bbc.co.uk/news/articles/2"
    web({PAGE: names("https://cdn.a.org/site.jpg"), other: names("https://cdn.a.org/site.jpg"), "https://cdn.a.org/site.jpg": photo()})
    found = await find_pictures([story(), story("Another story", other)])
    assert [picture is not None for picture in found] == [True, False]


@pytest.mark.asyncio
async def test_a_page_that_never_answers_holds_nothing_up(web: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(news_pictures, "SECONDS_PER_STORY", 0.05)
    web({PAGE: "hangs", SECOND: names("https://cdn.a.org/2.jpg"), "https://cdn.a.org/2.jpg": photo()})
    began = time.monotonic()
    found = await find_pictures([story(), story("Another story", SECOND)])
    assert [picture is not None for picture in found] == [False, True] and time.monotonic() - began < 10


@pytest.mark.asyncio
async def test_only_the_top_of_a_page_is_read(web: Any) -> None:
    seen = web({PAGE: names("https://cdn.a.org/1.jpg") + "x" * 3_000_000, "https://cdn.a.org/1.jpg": 404})
    assert await find_pictures([story()]) == [None]
    assert seen.read < 700_000


# ---------------------------------------------------------------------------
# After the digest
# ---------------------------------------------------------------------------


class Server:
    """A server with a news channel and some of the forums, noting what is posted in which order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, topics: dict[str, list[NewsStory]],
                 forums: tuple[str, ...] = ("law-and-justice", "sports"), **settings: Any) -> None:
        self.log: list[tuple[str, str]] = []
        self.forums = {name: _forum(f"⚖️┊{name}") for name in forums}
        for name, forum in self.forums.items():
            forum.create_thread.side_effect = lambda _name=name, **sent: self.log.append((_name, sent["name"]))
        self.channel = MagicMock(send=AsyncMock(side_effect=self._send))
        self.channel.guild = SimpleNamespace(channels=list(self.forums.values()), get_channel=lambda _id: None)
        self.cog = NewsCog.__new__(NewsCog)
        self.cog.bot = MagicMock()
        self.cog.bot.config = Config(token="x", guild_id=1, news_channel_id=2, news_role_id=3, **settings)
        self.cog.bot.get_channel.return_value = self.channel
        self.cog.bot.db.get_recent_news, self.cog.bot.db.record_posted_news = AsyncMock(return_value={}), AsyncMock()
        self.cog._running, self.cog._last_run_date, self.cog._news = False, "", None
        self.cog.gather = AsyncMock(return_value=[(TOPICS_BY_KEY[key], stories) for key, stories in topics.items()])
        self.pictures = AsyncMock(side_effect=lambda stories: [news_pictures.Picture(photo(300, 200), s.source) for s in stories])
        monkeypatch.setattr(news_cog, "find_pictures", self.pictures)
        monkeypatch.setattr(news_cog.asyncio, "sleep", AsyncMock())

    def _send(self, text: str, **_: Any) -> Any:
        self.log.append(("news", text))
        return MagicMock()

    async def run(self) -> dict[str, int]:
        return await self.cog.run_digest(announce=False)

    def posts(self, forum: str) -> list[dict[str, Any]]:
        return [call.kwargs for call in self.forums[forum].create_thread.await_args_list]


LAW = [story(HEADLINE, carried_by=5), story("Judges go on strike over pay", "https://a.org/2")]
SPORTS = [story("Swimmer breaks a world record", "https://a.org/3", source="Sky News", summary="She swam it in 49 seconds.")]


@pytest.mark.asyncio
async def test_each_story_opens_a_post_in_the_forum_of_its_topic(monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(monkeypatch, {"law": LAW, "sports": SPORTS})
    assert await server.run() == {"topics": 2, "stories": 3, "posts": 3}

    where = [place for place, _text in server.log]
    assert where[:3] == ["news"] * 3 and "news" not in where[3:]        # the news channel first
    # The newest post is on top of a forum, so the biggest story comes last.
    assert [text for place, text in server.log if place == "law-and-justice"] == ["Judges go on strike over pay", HEADLINE]
    assert [post["name"] for post in server.posts("sports")] == ["Swimmer breaks a world record"]

    post = server.posts("law-and-justice")[1]
    assert post["content"] == f"{BODY}\nSource: BBC News <{PAGE}>"
    assert post["suppress_embeds"] is True and post["silent"] is True and post["reason"]
    assert post["allowed_mentions"].to_dict() == discord.AllowedMentions.none().to_dict()
    assert post["auto_archive_duration"] == 1440
    assert post["file"].filename == "picture.jpg" and post["file"].description == "Picture: BBC News"
    assert all("file" not in call.kwargs and "files" not in call.kwargs for call in server.channel.send.await_args_list)


@pytest.mark.asyncio
async def test_only_what_was_posted_in_the_news_gets_a_post(monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(monkeypatch, {"law": LAW, "sports": SPORTS})

    async def send(text: str, **_: Any) -> Any:
        if "SPORTS" in text:
            raise discord.HTTPException(MagicMock(status=500), "x")
        return MagicMock()

    server.channel.send.side_effect = send
    assert (await server.run())["posts"] == 2 and server.posts("sports") == []


@pytest.mark.asyncio
async def test_a_topic_without_a_forum_costs_the_others_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(monkeypatch, {"law": LAW, "sports": SPORTS}, forums=("sports",))
    assert (await server.run()) == {"topics": 2, "stories": 3, "posts": 1}
    assert len(server.pictures.await_args.args[0]) == 1


@pytest.mark.asyncio
async def test_a_refused_picture_does_not_cost_the_post(monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(monkeypatch, {"sports": SPORTS})
    refused = discord.HTTPException(MagicMock(status=413), "Request entity too large")
    server.forums["sports"].create_thread.side_effect = [refused, None]
    assert (await server.run())["posts"] == 1
    first, second = server.posts("sports")
    assert "file" in first and "file" not in second and second["name"] == first["name"]

    server.forums["sports"].create_thread = AsyncMock(side_effect=refused)
    assert (await server.run())["posts"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("lost", [aiohttp.ClientOSError("reset"), asyncio.TimeoutError(), ConnectionResetError()])
async def test_a_lost_connection_costs_one_post_and_not_the_rest(monkeypatch: pytest.MonkeyPatch, lost: Exception) -> None:
    server = Server(monkeypatch, {"law": LAW, "sports": SPORTS})
    server.forums["sports"].create_thread.side_effect = lost        # the first one of the three
    assert (await server.run())["posts"] == 2 and len(server.posts("law-and-justice")) == 2


@pytest.mark.asyncio
async def test_trouble_with_the_pictures_does_not_cost_the_posts(monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(monkeypatch, {"sports": SPORTS})
    server.pictures.side_effect = RuntimeError("no network")
    assert (await server.run())["posts"] == 1 and "file" not in server.posts("sports")[0]


@pytest.mark.asyncio
async def test_the_posts_and_their_pictures_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    server = Server(monkeypatch, {"sports": SPORTS}, news_forum_pictures=False)
    assert (await server.run())["posts"] == 1 and "file" not in server.posts("sports")[0]
    server.pictures.assert_not_awaited()

    server = Server(monkeypatch, {"sports": SPORTS}, news_forum_posts=False)
    assert (await server.run()) == {"topics": 1, "stories": 1, "posts": 0} and server.posts("sports") == []


def test_the_switches_are_read_from_the_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NEWS_FORUM_POSTS", "NEWS_FORUM_PICTURES"):
        monkeypatch.delenv(name, raising=False)
    settings = tmp_path / ".env"
    settings.write_text("TOKEN=abc.def.ghi\n", encoding="utf-8")
    assert load_config(settings).news_forum_posts is load_config(settings).news_forum_pictures is True
    monkeypatch.setenv("NEWS_FORUM_POSTS", "false")
    assert (load_config(settings).news_forum_posts, load_config(settings).news_forum_pictures) == (False, True)
    monkeypatch.setenv("NEWS_FORUM_PICTURES", "false")
    assert load_config(settings).news_forum_pictures is False


@pytest.mark.asyncio
@pytest.mark.parametrize(("posts", "words"), [(3, "across **2** topics, and opened **3** posts in the debate forums."), (0, "across **2** topics.")])
async def test_whoever_runs_the_news_is_told_about_the_posts(posts: int, words: str) -> None:
    cog = NewsCog.__new__(NewsCog)
    cog.run_digest = AsyncMock(return_value={"topics": 2, "stories": 3, "posts": posts})
    interaction = MagicMock()
    interaction.response.defer = interaction.followup.send = AsyncMock()
    await NewsCog.news_run.callback(cog, interaction)
    assert interaction.followup.send.await_args.args[0].endswith(words)
    interaction.followup.send = AsyncMock(side_effect=discord.HTTPException(MagicMock(status=401), "expired"))
    await NewsCog.news_run.callback(cog, interaction)       # took longer than Discord waits for
