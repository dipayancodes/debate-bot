"""Tests for invite tracking: attribution, persistence, and the join/leave notices."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio

from cogs.invites import VANITY_SENTINEL, InvitesCog, describe_source
from config import Config
from database import Database


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "invites.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


def _inv(code: str, uses: int, inviter_id: int | None = 7, channel_id: int | None = 50) -> dict:
    return {
        "code": code, "uses": uses,
        "inviter_id": inviter_id,
        "inviter_name": f"Inviter{inviter_id}" if inviter_id else None,
        "channel_id": channel_id, "max_uses": 0, "expires_at": None,
    }


def _cog(db: Database, snapshot: dict | None) -> tuple[InvitesCog, MagicMock, MagicMock]:
    bot = MagicMock()
    bot.db = db
    bot.config = Config(token="dummy", invite_log_channel_id=999)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.member_count = 33
    guild.features = []
    cog = InvitesCog(bot)
    cog._fetch_invites = AsyncMock(return_value=snapshot)  # type: ignore[method-assign]
    return cog, bot, guild


def _member(guild: MagicMock, *, is_bot: bool = False) -> MagicMock:
    member = MagicMock(spec=discord.Member)
    member.id = 505
    member.bot = is_bot
    member.guild = guild
    member.mention = "<@505>"
    member.nick = None
    member.display_name = "Newcomer"
    member.roles = []
    member.created_at = discord.utils.utcnow()
    member.joined_at = discord.utils.utcnow()
    member.__str__ = lambda self: "newcomer#0001"  # type: ignore[assignment]
    return member


# --------------------------------------------------------------------------
# Attribution
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_join_is_attributed_to_the_invite_whose_count_rose(db: Database) -> None:
    await db.replace_invite_cache(1, [_inv("aaa", 4), _inv("bbb", 9, inviter_id=8)])
    cog, _bot, guild = _cog(db, {"aaa": _inv("aaa", 4), "bbb": _inv("bbb", 10, inviter_id=8)})

    record = await cog.attribute_join(_member(guild))

    assert record["source"] == "invite"
    assert record["invite_code"] == "bbb"
    assert record["inviter_id"] == 8


@pytest.mark.asyncio
async def test_vanity_join_is_attributed_to_the_vanity_link(db: Database) -> None:
    await db.replace_invite_cache(1, [_inv("aaa", 4), _inv("debate", 20, inviter_id=None, channel_id=None)])
    cog, _bot, guild = _cog(
        db,
        {
            "aaa": _inv("aaa", 4),
            VANITY_SENTINEL: _inv("debate", 21, inviter_id=None, channel_id=None),
        },
    )

    record = await cog.attribute_join(_member(guild))

    assert record["source"] == "vanity"
    assert record["invite_code"] == "debate"
    assert record["inviter_id"] is None


@pytest.mark.asyncio
async def test_single_use_invite_that_vanished_is_still_attributed(db: Database) -> None:
    """A max-uses-1 invite is deleted on use, so it disappears from the snapshot."""
    await db.replace_invite_cache(1, [_inv("aaa", 4), _inv("oneshot", 0, inviter_id=12)])
    cog, _bot, guild = _cog(db, {"aaa": _inv("aaa", 4)})

    record = await cog.attribute_join(_member(guild))

    assert record["source"] == "invite"
    assert record["invite_code"] == "oneshot"
    assert record["inviter_id"] == 12


@pytest.mark.asyncio
async def test_no_counter_moved_is_reported_as_unknown_not_guessed(db: Database) -> None:
    await db.replace_invite_cache(1, [_inv("aaa", 4), _inv("bbb", 9)])
    cog, _bot, guild = _cog(db, {"aaa": _inv("aaa", 4), "bbb": _inv("bbb", 9)})

    record = await cog.attribute_join(_member(guild))

    assert record["source"] == "unknown"
    assert record["inviter_id"] is None


@pytest.mark.asyncio
async def test_missing_manage_guild_degrades_to_unknown(db: Database) -> None:
    cog, _bot, guild = _cog(db, None)  # _fetch_invites returns None
    record = await cog.attribute_join(_member(guild))
    assert record["source"] == "unknown"


@pytest.mark.asyncio
async def test_bot_joins_are_attributed_from_the_audit_log(db: Database) -> None:
    await db.replace_invite_cache(1, [_inv("aaa", 4)])
    cog, _bot, guild = _cog(db, {"aaa": _inv("aaa", 4)})
    cog._resolve_bot_adder = AsyncMock(  # type: ignore[method-assign]
        return_value={"inviter_id": 77, "inviter_name": "Owner#0001"}
    )

    record = await cog.attribute_join(_member(guild, is_bot=True))

    assert record["source"] == "bot_oauth"
    assert record["inviter_id"] == 77


@pytest.mark.asyncio
async def test_cache_is_refreshed_after_attribution(db: Database) -> None:
    """The new counts must be stored, or the next join double-counts."""
    await db.replace_invite_cache(1, [_inv("bbb", 9)])
    cog, _bot, guild = _cog(db, {"bbb": _inv("bbb", 10)})

    await cog.attribute_join(_member(guild))

    cache = await db.get_invite_cache(1)
    assert cache["bbb"]["uses"] == 10


# --------------------------------------------------------------------------
# Persistence across a leave
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_attribution_survives_the_member_leaving(db: Database) -> None:
    await db.record_member_invite(
        guild_id=1, user_id=505, source="invite", invite_code="bbb",
        inviter_id=8, inviter_name="Inviter8", invite_channel_id=50,
    )
    record = await db.mark_member_left(1, 505)

    assert record is not None and record["inviter_id"] == 8
    after = await db.get_member_invite(1, 505)
    assert after is not None and after["left_at"] is not None


@pytest.mark.asyncio
async def test_rejoin_increments_the_join_count(db: Database) -> None:
    await db.record_member_invite(guild_id=1, user_id=505, source="invite", invite_code="a", inviter_id=8)
    await db.mark_member_left(1, 505)
    second = await db.record_member_invite(
        guild_id=1, user_id=505, source="vanity", invite_code="debate"
    )
    assert second["join_count"] == 2
    assert second["left_at"] is None


@pytest.mark.asyncio
async def test_inviter_tally_counts_joined_and_departed(db: Database) -> None:
    for uid in (10, 11, 12):
        await db.record_member_invite(
            guild_id=1, user_id=uid, source="invite", invite_code="x", inviter_id=8
        )
    await db.mark_member_left(1, 12)

    tally = await db.count_invites_by(1, 8)
    assert tally == {"total": 3, "still_here": 2, "left": 1}


# --------------------------------------------------------------------------
# Message rendering
# --------------------------------------------------------------------------

def test_source_descriptions_cover_all_three_cases() -> None:
    assert "<@8>" in describe_source(
        {"source": "invite", "inviter_id": 8, "inviter_name": "Inviter8", "invite_code": "bbb"}
    )
    assert "vanity link" in describe_source({"source": "vanity", "invite_code": "debate"})
    unknown = describe_source({"source": "unknown"})
    assert "could not be determined" in unknown
    assert "no record" in describe_source(None)


@pytest.mark.asyncio
async def test_join_and_leave_notices_are_plain_text(db: Database) -> None:
    cog, _bot, guild = _cog(db, {"bbb": _inv("bbb", 10, inviter_id=8)})
    await db.replace_invite_cache(1, [_inv("bbb", 9, inviter_id=8)])
    member = _member(guild)

    record = await cog.attribute_join(member)
    join_text = cog.build_join_message(member, record)
    assert join_text.startswith("📥")
    assert "<@505>" in join_text and "<@8>" in join_text
    assert "discord.gg/bbb" in join_text
    assert "Members now:** 33" in join_text
    assert len(join_text) <= 2000

    leave_record = await db.mark_member_left(1, 505)
    leave_text = await cog.build_leave_message(member, leave_record)
    assert leave_text.startswith("📤")
    assert "Was invited by:" in leave_text
    assert "<@8>" in leave_text
    assert "That inviter's record:" in leave_text
    assert len(leave_text) <= 2000


@pytest.mark.asyncio
async def test_leave_notice_for_an_untracked_member_is_honest(db: Database) -> None:
    cog, _bot, guild = _cog(db, {})
    member = _member(guild)
    text = await cog.build_leave_message(member, None)
    assert "no record of how they joined" in text
    assert len(text) <= 2000


@pytest.mark.asyncio
async def test_notice_is_posted_without_embeds(db: Database) -> None:
    cog, bot, guild = _cog(db, {})
    channel = MagicMock(spec=discord.TextChannel)
    channel.send = AsyncMock()
    guild.get_channel.return_value = channel

    await cog._post(guild, "hello")

    kwargs = channel.send.await_args.kwargs
    assert kwargs["suppress_embeds"] is True
    assert "embed" not in kwargs and "embeds" not in kwargs
    assert kwargs["allowed_mentions"].everyone is False


# --------------------------------------------------------------------------
# Log-channel diagnosis
#
# _log_channel returns None for several distinct reasons. Collapsing them into
# one message made a configured-but-invisible channel report itself as an unset
# environment variable, so each cause is asserted separately here.
# --------------------------------------------------------------------------

def _diag_cog(
    channel_id: int | None,
    *,
    cached=None,
    thread=None,
    fetch_exc: Exception | None = None,
    fetched=None,
) -> tuple[InvitesCog, MagicMock]:
    bot = MagicMock()
    bot.config = Config(token="dummy", invite_log_channel_id=channel_id)
    bot.fetch_channel = AsyncMock(side_effect=fetch_exc, return_value=fetched)
    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.name = "Debate"
    guild.me = MagicMock()
    guild.get_channel.return_value = cached
    guild.get_thread.return_value = thread
    return InvitesCog(bot), guild


def _text_channel(view: bool = True, send: bool = True) -> MagicMock:
    channel = MagicMock(spec=discord.TextChannel)
    channel.mention = "<#1583735106722598992>"
    channel.permissions_for.return_value = MagicMock(view_channel=view, send_messages=send)
    return channel


@pytest.mark.asyncio
async def test_unset_env_var_says_so_and_mentions_restarting() -> None:
    cog, guild = _diag_cog(None)
    usable, message = await cog.describe_log_channel(guild)
    assert usable is False
    assert "INVITE_LOG_CHANNEL_ID" in message and "restart" in message


@pytest.mark.asyncio
async def test_working_channel_reports_usable() -> None:
    cog, guild = _diag_cog(1583735106722598992, cached=_text_channel())
    usable, message = await cog.describe_log_channel(guild)
    assert usable is True
    assert message == "<#1583735106722598992>"


@pytest.mark.asyncio
async def test_invisible_channel_is_not_blamed_on_the_env_var() -> None:
    """The regression: a 403 must not be reported as an unset variable."""
    cog, guild = _diag_cog(
        1583735106722598992,
        fetch_exc=discord.Forbidden(MagicMock(status=403), "no access"),
    )
    usable, message = await cog.describe_log_channel(guild)
    assert usable is False
    assert "cannot see it" in message
    assert "View Channel" in message
    assert "is not set" not in message


@pytest.mark.asyncio
async def test_nonexistent_channel_points_at_the_id() -> None:
    cog, guild = _diag_cog(
        999, fetch_exc=discord.NotFound(MagicMock(status=404), "nope")
    )
    usable, message = await cog.describe_log_channel(guild)
    assert usable is False
    assert "does not exist" in message


@pytest.mark.asyncio
async def test_missing_send_permission_is_distinguished_from_missing_channel() -> None:
    cog, guild = _diag_cog(1583735106722598992, cached=_text_channel(send=False))
    usable, message = await cog.describe_log_channel(guild)
    assert usable is False
    assert "Send Messages" in message


@pytest.mark.asyncio
async def test_thread_ids_resolve_via_get_thread() -> None:
    """guild.get_channel never returns threads, so a thread ID needs get_thread."""
    thread = MagicMock(spec=discord.Thread)
    thread.mention = "<#555>"
    thread.permissions_for.return_value = MagicMock(view_channel=True, send_messages=True)
    cog, guild = _diag_cog(555, cached=None, thread=thread)
    usable, message = await cog.describe_log_channel(guild)
    assert usable is True
    assert message == "<#555>"


@pytest.mark.asyncio
async def test_channel_in_another_guild_is_rejected() -> None:
    other = MagicMock(spec=discord.TextChannel)
    other.guild = MagicMock(id=99)
    other.guild.name = "Other Server"
    cog, guild = _diag_cog(1583735106722598992, fetched=other)
    usable, message = await cog.describe_log_channel(guild)
    assert usable is False
    assert "different server" in message


@pytest.mark.asyncio
async def test_unreachable_channel_logs_a_warning_rather_than_dropping_silently(
    caplog: pytest.LogCaptureFixture,
) -> None:
    cog, guild = _diag_cog(1583735106722598992)  # configured, nothing in cache
    with caplog.at_level("WARNING"):
        await cog._post(guild, "notice")
    assert any("unusable" in r.message or "unusable" in str(r.msg) for r in caplog.records)


@pytest.mark.asyncio
async def test_unconfigured_post_stays_quiet(caplog: pytest.LogCaptureFixture) -> None:
    cog, guild = _diag_cog(None)
    with caplog.at_level("WARNING"):
        await cog._post(guild, "notice")
    assert not caplog.records
