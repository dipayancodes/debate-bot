"""The image cards: they draw with any data, and each purpose has its own."""

from __future__ import annotations

import io
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from PIL import Image, ImageChops, ImageDraw, ImageFont, features

from bot import EXTENSIONS, DebateBot
from config import Config
from database import Database
from utils import cards
from utils.cards import lettering
from utils.cards.canvas import IVORY, NAVY, Canvas
from utils.cards.scripts import as_drawn
from utils.cards.wording import ago, count, hours, ordinal
from utils.progression import PROGRESSION_RANKS

NOW = datetime(2026, 12, 30, 16, tzinfo=timezone.utc)
LADDER = [(name, needed) for name, needed, _ in PROGRESSION_RANKS]

# What people really put into a display name
AWKWARD_NAMES = [
    "Rosalind", "i", "A display name that is as long as Discord allows", "𝓡𝓸𝓼𝓪𝓵𝓲𝓷𝓭", "ꜰᴀʀʜᴀɴ ✦ 🔥",
    "Дмитрий", "محمد", "李小龍", "मीरा", "Z̸̡͠a̷̢l̶̨g̵̢o̷", "👩‍💻🇮🇳", "🜲", "   ", "",
]


def _picture(kind: str = "PNG", size: tuple[int, int] = (128, 128)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (212, 175, 55)).save(out, format=kind)
    return out.getvalue()


def _size(png: bytes) -> tuple[int, int]:
    assert png.startswith(b"\x89PNG")
    with Image.open(io.BytesIO(png)) as image:
        image.load()
        return image.size


def _entry(place: int, name: str = "Omar", **more: Any) -> cards.Entry:
    return cards.Entry(place=place, name=name, username="omar", avatar=None, value="1,204", unit="points", **more)


def _all_cards(name: str, avatar: bytes | None) -> dict[str, bytes]:
    who = dict(name=name, username="someone", avatar=avatar)
    side = cards.Side(name, "someone", avatar, "Orator", 1204, 1100, 14976, 3, 1, 0)
    contestant = cards.Contestant(1, name, "someone", avatar, 2, 0, 2.0)
    match = cards.Match(7, 1, name, "Omar", 1, 2, 1)
    return {
        "profile": cards.render_profile_card(
            **who, rank_name="Orator", place=3, members=412, messages=23268, voice_seconds=136000,
            wins=7, losses=2, draws=1, debates=12),
        "rank": cards.render_rank_card(**who, points=24213, place=3, members=412, rank_index=2, ladder=LADDER),
        "user info": cards.render_user_info_card(
            **who, user_id=123456789012345678, joined_at=NOW, created_at=NOW - timedelta(days=900), join_place=3,
            members=412, roles=[(name or "x", (200, 40, 40)), ("Judge", None)], now=NOW),
        "stats": cards.render_stats_card(
            **who, wins=7, losses=2, draws=1, streak=3, best_streak=4, argued_for=6, argued_against=4,
            days=[(date(2026, 12, 1) + timedelta(days=i), i * 3) for i in range(30)]),
        "history": cards.render_history_card(
            **who, wins=1, losses=0, draws=0, debates=[cards.PastDebate(name or "t", "win", "for", [name], NOW.timestamp())]),
        "achievements": cards.render_achievements_card(
            **who, badges=[cards.Badge("First Victory", "Win your first debate", "gavels", NOW.timestamp()),
                           cards.Badge("Champion", "Win a server tournament", "crest")]),
        "leaderboard": cards.render_leaderboard_card(
            title="Points, all time", entries=[_entry(i, name) for i in range(1, 11)], you=_entry(40, name, you=True),
            page=0, pages=5, total=48, empty="Nobody yet."),
        "head to head": cards.render_head_to_head_card(left=side, right=side, left_wins=3, right_wins=1, drawn=1),
        "season": cards.render_season_card(
            name="Season 1", started_at=NOW.timestamp() - 86400, ends_at=NOW.timestamp() + 89 * 86400,
            leaders=[_entry(1, name)], now=NOW.timestamp()),
        "standings": cards.render_standings_card(title=name or "Open", subtitle="Swiss", contestants=[contestant]),
        "bracket": cards.render_bracket_card(title=name or "Open", subtitle="Swiss", matches=[match]),
        "server info": cards.render_server_info_card(
            name=name or "Debate", owner=name or "x", created_at=NOW, members=412, text_channels=77, voice_channels=24,
            roles=136, boosts=2, boost_level=1),
    }


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", AWKWARD_NAMES)
def test_every_card_draws_with_every_kind_of_name(name: str) -> None:
    for purpose, png in _all_cards(name, None).items():
        width, height = _size(png)
        # Discord shows a picture at most 550 wide and 350 high. A card that is
        # much taller than that would be shrunk until nobody can read it.
        assert width == 1100 and height <= 740, purpose


def test_each_purpose_has_its_own_design() -> None:
    drawn = _all_cards("Rosalind", _picture())
    assert len(drawn) == 12
    assert len(set(drawn.values())) == 12
    renderers = {cards.render_profile_card, cards.render_rank_card, cards.render_user_info_card, cards.render_stats_card}
    assert len(renderers) == 4


@pytest.mark.parametrize("picture", [
    None, b"", b"not a picture", _picture("GIF"), _picture("WEBP"), _picture(size=(3, 700)), _picture(size=(1, 1)),
])
def test_an_odd_avatar_never_costs_a_card(picture: bytes | None) -> None:
    for png in _all_cards("Omar", picture).values():
        _size(png)


def test_cards_for_members_who_have_nothing_yet() -> None:
    who = dict(name="newbie", username="newbie", avatar=None)
    empty = [
        cards.render_profile_card(**who, rank_name="Newcomer", place=None, members=0, messages=0, voice_seconds=0,
                                  wins=0, losses=0, draws=0, debates=0),
        cards.render_rank_card(**who, points=0, place=None, members=0, rank_index=0, ladder=LADDER),
        cards.render_user_info_card(**who, user_id=1, joined_at=None, created_at=NOW, join_place=None, members=0, roles=[]),
        cards.render_stats_card(**who, wins=0, losses=0, draws=0, streak=0, best_streak=0, argued_for=0,
                                argued_against=0, days=[(date(2026, 12, 1), 0)]),
        cards.render_stats_card(**who, wins=0, losses=1, draws=0, streak=0, best_streak=0, argued_for=0,
                                argued_against=1, days=[]),
        cards.render_history_card(**who, wins=0, losses=0, draws=0, debates=[]),
        cards.render_achievements_card(**who, badges=[]),
        cards.render_leaderboard_card(title="Points", entries=[], you=None, page=0, pages=1, total=0, empty="Nobody yet."),
        cards.render_leaderboard_card(title="Points", entries=[_entry(1)], you=None, page=0, pages=1, total=1, empty=""),
        cards.render_season_card(name="Season 1", started_at=1.0, ends_at=1.0, leaders=[], now=2.0),
        cards.render_standings_card(title="Open", subtitle="", contestants=[]),
        cards.render_bracket_card(title="Open", subtitle="", matches=[]),
    ]
    for png in empty:
        _size(png)


def test_the_highest_rank_and_very_large_numbers() -> None:
    who = dict(name="Omar", username="omar", avatar=None)
    _size(cards.render_rank_card(**who, points=9_999_999, place=1, members=99_999, rank_index=7, ladder=LADDER))
    _size(cards.render_profile_card(**who, rank_name="Grandmaster", place=12_345, members=99_999, messages=12_345_678,
                                    voice_seconds=10**9, wins=1234, losses=1234, draws=1234, debates=3702))


def test_a_rank_held_above_the_points_starts_at_nothing() -> None:
    """Ranks never go down, so a member can hold more than their points say."""
    _size(cards.render_rank_card(name="Omar", username="omar", avatar=None, points=150, place=9, members=40,
                                 rank_index=3, ladder=LADDER))


@pytest.mark.parametrize("entries", [1, 2, 3, 4, 6, 7, 8, 16, 17, 40])
def test_standings_of_any_size(entries: int) -> None:
    people = [cards.Contestant(i + 1, f"player {i}", "p", None, 3, 0, 3.5, out=i > 3) for i in range(entries)]
    _size(cards.render_standings_card(title="Winter Open", subtitle="Swiss, round 2", contestants=people))


def test_a_bracket_connects_each_winner_to_their_next_match() -> None:
    matches = [
        cards.Match(1, 1, "a", "b", 1, 2, 1), cards.Match(2, 1, "c", "d", 3, 4, 4),
        cards.Match(3, 2, "a", "d", 1, 4, None), cards.Match(4, 2, "e", "Former member", 5, None, None),
    ]
    joined = cards.render_bracket_card(title="Open", subtitle="", matches=matches)
    apart = cards.render_bracket_card(title="Open", subtitle="", matches=[
        *matches[:2], cards.Match(3, 2, "a", "d", 8, 9, None), matches[3],
    ])
    assert joined != apart


def _ivory_share(share: float) -> float:
    """How much of an empty shield is ivory after filling it to this level."""
    canvas = Canvas(300, 300, NAVY)
    canvas.shield_level(20, 20, 260, share)
    return sum(canvas.navy.point(lambda value: 0 if value else 1).tobytes())


def test_the_shield_fills_by_area() -> None:
    """Half way there means half of the shield, although it is pointed at the bottom."""
    full = _ivory_share(1.0)
    assert _ivory_share(0.0) == 0
    for share in (0.1, 0.25, 0.5, 0.75, 0.9):
        assert _ivory_share(share) / full == pytest.approx(share, abs=0.03)


def test_text_swaps_colour_where_the_ground_changes() -> None:
    canvas = Canvas(400, 100, NAVY)
    canvas.field([(200, 0), (400, 0), (400, 100), (200, 100)], IVORY)
    canvas.text(200, 75, "HHHHHH", 70, face="display", align="center")
    left, right = canvas.image.crop((100, 0, 396, 200)), canvas.image.crop((404, 0, 700, 200))
    assert IVORY in {color for _, color in left.getcolors(9999)}
    assert NAVY in {color for _, color in right.getcolors(9999)}


# ---------------------------------------------------------------------------
# Lettering
# ---------------------------------------------------------------------------


def test_the_fonts_ship_with_the_bot_together_with_their_licences() -> None:
    files = {path.name for path in lettering.FONT_DIR.iterdir()}
    for font in ("Piazzolla-ExtraBold.ttf", "AtkinsonHyperlegibleNext-Medium.ttf", "AtkinsonHyperlegibleNext-Bold.ttf",
                 "NotoEmoji-Bold.ttf", "NotoSansSymbols-Bold.ttf", "DejaVuSans-Bold.ttf"):
        assert font in files
        assert len(lettering._characters(str(lettering.FONT_DIR / font))) > 100
    assert sum(name.endswith((".txt",)) for name in files) >= 5


@pytest.mark.parametrize("name,expected", [
    ("𝓡𝓸𝓼𝓪𝓵𝓲𝓷𝓭", "Rosalind"), ("ꜰᴀʀʜᴀɴ", "FARHAN"), ("Ｗｉｄｅ", "Wide"), ("  two   spaces ", "two spaces"),
    ("Z̸̡͠a̷̢l̶̨g̵̢o̷", "Zalgo"), ("José", "José"), ("🔥Ali🔥", "🔥Ali🔥"), ("", "fallback"), ("\u200b", "fallback"),
])
def test_styled_names_become_readable(name: str, expected: str) -> None:
    assert lettering.readable(name, "fallback") == expected


def test_a_character_that_no_font_has_leaves_no_box_behind() -> None:
    assert lettering._runs("a\U000F1234b", lettering.DISPLAY) == lettering._runs("ab", lettering.DISPLAY)


@pytest.mark.parametrize("face", [lettering.DISPLAY, lettering.TEXT, lettering.BOLD])
def test_a_line_always_fits_where_it_is_put(face: str) -> None:
    for text in ("short", "a name that is much longer than the space there is for it", "W" * 80):
        shown, size = lettering.fit(text, face, 60, 300, smallest=30)
        assert lettering.width_of(shown, face, size) <= 300
        assert 30 <= size <= 60
    lines = lettering.wrap("Change another person's mind about something important", face, 24, 180, 2)
    assert len(lines) == 2 and all(lettering.width_of(line, face, 24) <= 180 for line in lines)


@pytest.mark.parametrize("name,drawn", [
    ("Rosalind", "Rosalind"), ("José ✦", "José ✦"),
    ("שלום", "םולש"), ("Omar עומר", "Omar רמוע"), ("עומר 99", "99 רמוע"), ("(עומר)", "(רמוע)"),
    ("عمر", "\uFEAE\uFEE4\uFECB"),                      # start, middle, end, from right to left
    ("سلام", "\uFEE1\uFEFC\uFEB3"),                     # lam and alif become one sign
    ("علي", "\uFEF2\uFEE0\uFECB"), ("دار", "\uFEAD\uFE8D\uFEA9"),  # letters that join to nothing after them
    ("किरण", "िकरण"), ("स्थिति", "िस्थित"),              # a vowel written before its consonants
])
def test_scripts_are_joined_and_ordered_without_help_from_pillow(name: str, drawn: str) -> None:
    """On Windows Pillow cannot do this, and such names came out backwards and in pieces."""
    assert as_drawn(name) == drawn


@pytest.mark.skipif(not features.check("raqm"), reason="needs the engine to compare with")
@pytest.mark.parametrize("name", ["محمد علي", "فاطمة الزهراء", "خالد بن الوليد", "أحمد", "لا إله", "יוסף כהן", "عمر Omar 99"])
def test_the_result_looks_like_that_of_the_real_engine(name: str) -> None:
    def ink(text: str, engine: int) -> Image.Image:
        image = Image.new("L", (700, 90), 0)
        font = ImageFont.truetype(str(lettering.FONT_DIR / "DejaVuSans-Bold.ttf"), 44, layout_engine=engine)
        ImageDraw.Draw(image).text((20, 60), text, font=font, fill=255, anchor="ls")
        return image

    def amount(image: Image.Image) -> int:
        return sum(level * pixels for level, pixels in enumerate(image.histogram()))

    wanted = ink(name, ImageFont.Layout.RAQM)
    ours = ImageChops.difference(wanted, ink(as_drawn(name), ImageFont.Layout.BASIC))
    untouched = ImageChops.difference(wanted, ink(name, ImageFont.Layout.BASIC))
    assert amount(ours) < 0.2 * amount(wanted) < amount(untouched)


def test_every_card_draws_without_the_shaping_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lettering, "_SHAPED", False)
    lettering._runs.cache_clear()
    try:
        for name in ("محمد", "मीरा शर्मा", "עומר"):
            for png in _all_cards(name, None).values():
                _size(png)
    finally:
        lettering._runs.cache_clear()


def test_a_font_from_the_settings_is_tried_for_missing_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lettering, "_FALLBACKS", list(lettering._FALLBACKS))
    before = len(lettering._FALLBACKS)
    lettering.add_fallback_font("")
    lettering.add_fallback_font("/no/such/font.ttf")
    assert len(lettering._FALLBACKS) == before
    known = str(lettering.FONT_DIR / "Piazzolla-ExtraBold.ttf")
    lettering.add_fallback_font(known)
    lettering.add_fallback_font(known)
    assert [path for path, _ in lettering._FALLBACKS].count(known) == 1
    lettering._chain.cache_clear()
    lettering._runs.cache_clear()


# ---------------------------------------------------------------------------
# Wording
# ---------------------------------------------------------------------------


def test_numbers_places_and_times_read_naturally() -> None:
    assert [count(n) for n in (0, 999, 1204, 1_000_000, 1_250_000)] == ["0", "999", "1,204", "1M", "1.2M"]
    assert [ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22, 101, 111, 1012)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "101st", "111th", "1,012th"]
    assert [hours(s) for s in (0, 59, 3540, 3600, 5000, 36000, 136000)] == [
        "0 min", "0 min", "59 min", "1 h", "1.4 h", "10 h", "37 h"]
    assert [ago(NOW - timedelta(days=d), NOW) for d in (0, 1, 23, 200, 1200)] == [
        "today", "yesterday", "23 days ago", "6 months ago", "3 years ago"]


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------


def _card(render: Any = None) -> cards.Card:
    return cards.Card(render or (lambda **_: _picture()), {}, "rank.png", "Omar, Orator", ["1,204 points", "3rd of 48"])


@pytest.mark.asyncio
async def test_a_card_is_sent_as_a_picture_that_is_also_described() -> None:
    payload = await _card().payload()
    assert payload["file"].filename == "rank.png"
    assert payload["file"].description == "Omar, Orator\n1,204 points\n3rd of 48"
    replaced = await _card().edit_payload()
    assert len(replaced["attachments"]) == 1 and replaced["embed"] is None


@pytest.mark.asyncio
async def test_the_description_stays_within_the_limit_of_discord() -> None:
    card = _card()
    card.lines = ["x" * 400] * 9
    assert len((await card.payload())["file"].description) == 1024


@pytest.mark.asyncio
async def test_a_card_that_cannot_be_drawn_is_sent_as_text() -> None:
    def broken(**_: Any) -> bytes:
        raise ValueError("no")

    payload = await _card(broken).payload()
    assert payload["embed"].title == "Omar, Orator"
    assert "1,204 points" in payload["embed"].description
    replaced = await _card(broken).edit_payload()
    assert replaced["attachments"] == [] and replaced["embed"].title == "Omar, Orator"


class _Asset:
    def __init__(self, key: str, fails: bool = False) -> None:
        self.url, self.fails, self.reads = key, fails, 0

    def replace(self, *, size: int, format: str) -> "_Asset":
        self.asked_for = (size, format)
        return self

    async def read(self) -> bytes:
        self.reads += 1
        if self.fails:
            raise ConnectionError("down")
        return b"picture of " + self.url.encode()


@pytest.mark.asyncio
async def test_avatars_are_fetched_once_and_may_fail() -> None:
    good, bad = _Asset(f"good-{time.time()}"), _Asset(f"bad-{time.time()}", fails=True)
    people = [SimpleNamespace(id=1, display_avatar=good), None, SimpleNamespace(id=2, display_avatar=bad)]
    first = await cards.avatars_of(people)  # type: ignore[arg-type]
    await cards.avatars_of(people)  # type: ignore[arg-type]
    assert first[0] == b"picture of " + good.url.encode() and first[1] is None and first[2] is None
    assert good.reads == 1 and bad.reads == 2, "a failure is tried again, a picture is remembered"
    assert good.asked_for[1] == "png", "an animated avatar would be sent as a large GIF"


@pytest.mark.asyncio
async def test_buttons_are_taken_away_when_they_stop_working() -> None:
    class Message:
        view: Any = "still there"

        async def edit(self, *, view: Any) -> None:
            self.view = view

    view = cards.CardView()
    await view.on_timeout()  # nothing was sent: nothing to clean up
    view.message = Message()  # type: ignore[assignment]
    await view.on_timeout()
    assert view.message.view is None  # type: ignore[union-attr]


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def bot(tmp_path: Path):
    config = Config(token="dummy", db_path=tmp_path / "cards.db")
    db = Database(config.db_path)
    await db.connect()
    made = DebateBot(config=config, db=db)
    try:
        for extension in EXTENSIONS:
            await made.load_extension(extension)
        yield made
    finally:
        await made.close()


@pytest.mark.asyncio
async def test_the_commands_are_there(bot: DebateBot) -> None:
    names = {command.name for command in bot.tree.get_commands()}
    assert {"profile", "rank", "leaderboard", "achievements", "history", "stats", "season", "userinfo", "serverinfo"} <= names
