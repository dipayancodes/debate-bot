"""Tests for the log channels: what is sent, what is hidden, what is held back."""

from __future__ import annotations

import asyncio
import logging
import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

import utils.log_hub as log_hub
from cogs.server_logs import LOG_READERS, ServerLogsCog, plain, readable
from utils.log_hub import MAX_WAITING, ErrorReporter, LogHub, hide_secrets
from utils.registry import LOGS_CATEGORY, ObjectRegistry

GUILD = 1
A = discord.AuditLogAction


def _bot(**keys: int) -> Any:
    registry = ObjectRegistry(MagicMock())
    registry._ids = {GUILD: {key.replace("_", "-"): value for key, value in keys.items()}}
    target = SimpleNamespace(send=AsyncMock())
    guild = SimpleNamespace(id=GUILD, owner_id=50, me=SimpleNamespace(id=99))
    bot = SimpleNamespace(
        registry=registry, target=target, guild=guild, user=SimpleNamespace(id=99),
        get_partial_messageable=lambda *_a, **_k: target, get_guild=lambda _id: guild,
        config=SimpleNamespace(
            guild_id=GUILD, role_ids={key: 10 + i for i, key in enumerate(LOG_READERS)}, report_category_id=77,
            create_room_hub_channel_id=None, ban_log_channel_id=5,
        ),
    )
    bot.log_hub = LogHub(bot)
    return bot


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(log_hub, "BATCH_SECONDS", 0)


def _sent(bot: Any) -> list[dict[str, Any]]:
    return [call.kwargs for call in bot.target.send.call_args_list]


# -- the hub --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nothing_is_posted_until_the_logs_exist() -> None:
    bot = _bot()
    assert not bot.log_hub.push(bot.guild, "voice-logs", discord.Embed(description="x"))
    assert not bot.log_hub.push(bot.guild, 5, discord.Embed(description="x"))  # not even an older channel
    await bot.log_hub.flush()
    assert _sent(bot) == []


@pytest.mark.asyncio
async def test_a_busy_moment_becomes_few_messages_within_discords_limits() -> None:
    bot = _bot(logs_category=2, voice_logs=3)
    for number in range(120):
        bot.log_hub.line(bot.guild, "voice-logs", f"{number} " + "x" * 180)
    for _ in range(25):
        bot.log_hub.push(bot.guild, "voice-logs", discord.Embed(description="y" * 900))
    await bot.log_hub.flush()
    messages = _sent(bot)
    assert len(messages) <= 12
    text = ""
    for message in messages:
        assert len(message["embeds"]) <= 10 and sum(map(len, message["embeds"])) <= 6000
        assert all(len(embed.description or "") <= 4096 for embed in message["embeds"])
        text += "\n".join(embed.description or "" for embed in message["embeds"])
    assert all(f"> {number} " in text for number in range(120))  # none lost, none out of a limit


@pytest.mark.asyncio
async def test_a_flood_keeps_the_newest_and_says_how_many_are_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    bot = _bot(logs_category=2, voice_logs=3)
    for number in range(MAX_WAITING + 7):
        bot.log_hub.push(bot.guild, "voice-logs", discord.Embed(description=str(number)))
    await bot.log_hub.flush()
    first = _sent(bot)[0]["embeds"]
    assert first[0].description == "7" and "7 older entries were skipped" in str(first[-1].footer.text)


@pytest.mark.asyncio
async def test_a_log_channel_that_fails_does_not_raise() -> None:
    bot = _bot(logs_category=2, voice_logs=3)
    bot.target.send.side_effect = discord.HTTPException(SimpleNamespace(status=400, reason="x"), "x")
    bot.log_hub.line(bot.guild, "voice-logs", "hello")
    await bot.log_hub.flush()
    bot.log_hub.line(bot.guild, "voice-logs", "again")
    await bot.log_hub.flush()
    assert bot.target.send.await_count == 2


# -- errors -----------------------------------------------------------------------


def test_secrets_never_reach_a_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "not-a-real-key-123456")
    text = hide_secrets(
        "failed with not-a-real-key-123456 at https://discord.com/api/webhooks/1/abc and gsk_" + "a" * 30
    )
    assert text == "failed with [hidden] at [hidden] and [hidden]"
    assert hide_secrets("the topic is skipped-because-it-was-old") == "the topic is skipped-because-it-was-old"


def _record(message: str, *, name: str = "debate_bot.x", broken: bool = False) -> logging.LogRecord:
    info = None
    if broken:
        try:
            raise ValueError("boom")
        except ValueError:
            info = sys.exc_info()
    return logging.LogRecord(name, logging.ERROR, "file.py", 10, message, (), info)


@pytest.mark.asyncio
async def test_a_repeating_error_is_reported_once_with_a_count(monkeypatch: pytest.MonkeyPatch) -> None:
    bot = _bot(logs_category=2, bot_errors=3)
    reporter = ErrorReporter(bot.log_hub)
    for _ in range(5):
        reporter.emit(_record("it broke", broken=True))
    await asyncio.sleep(0)
    await bot.log_hub.flush()
    assert len(_sent(bot)) == 1 and "ValueError: boom" in _sent(bot)[0]["embeds"][0].description
    monkeypatch.setattr(ErrorReporter, "REPEAT_SECONDS", 0)
    reporter.emit(_record("it broke", broken=True))
    await asyncio.sleep(0)
    await bot.log_hub.flush()
    assert "happened 4 more time(s)" in _sent(bot)[1]["embeds"][0].footer.text


@pytest.mark.asyncio
async def test_harmless_and_circular_reports_are_ignored() -> None:
    bot = _bot(logs_category=2, bot_errors=3)
    reporter = ErrorReporter(bot.log_hub)
    reporter.emit(_record("Attempting a reconnect in %.2fs", name="discord.client"))
    reporter.emit(_record("could not send", name="debate_bot.log_hub"))
    await asyncio.sleep(0)
    await bot.log_hub.flush()
    assert _sent(bot) == []


# -- what may be copied into a log ---------------------------------------------------


def _channel(bot: Any, blind: set[int] = frozenset(), category_id: int | None = 1) -> Any:
    guild = SimpleNamespace(id=GUILD, get_role=lambda role_id: SimpleNamespace(id=role_id) if role_id else None)
    channel = MagicMock(spec=discord.TextChannel)
    channel.guild, channel.category_id = guild, category_id
    channel.permissions_for = lambda role: discord.Permissions(view_channel=role.id not in blind)
    return channel


def test_a_channel_one_reader_cannot_open_is_never_copied() -> None:
    bot = _bot(logs_category=2)
    cog = ServerLogsCog(bot)
    assert cog._readers_can_see(_channel(bot))
    assert not cog._readers_can_see(_channel(bot, blind={13}))
    assert not cog._readers_can_see(_channel(bot, category_id=77))  # tickets
    assert not cog._readers_can_see(_channel(bot, category_id=2))   # the logs themselves
    assert not cog._readers_can_see(None)
    for private, expected in ((True, False), (False, True)):
        thread = MagicMock(spec=discord.Thread)
        thread.is_private.return_value, thread.parent = private, _channel(bot)
        assert cog._readers_can_see(thread) is expected


def test_without_known_reader_roles_nothing_is_copied() -> None:
    bot = _bot(logs_category=2)
    bot.config.role_ids = {}
    assert not ServerLogsCog(bot)._readers_can_see(_channel(bot))


def test_text_is_shown_as_written() -> None:
    assert plain("**hi** `x`", 100) == "\\*\\*hi\\*\\* \\`x\\`"
    assert len(plain("a" * 50, 10)) == 10
    assert readable(None) == "nothing" and readable(True) == "yes"
    assert readable(discord.Permissions(view_channel=True)) == "view channel"


# -- audit entries ---------------------------------------------------------------------


def _entry(action: Any, user: int | None, *, reason: str | None = None, **after: Any) -> Any:
    guild = SimpleNamespace(id=GUILD, owner_id=50)
    return SimpleNamespace(
        action=action, user_id=user, user=SimpleNamespace(name="someone"), target=SimpleNamespace(id=9, name="room"),
        before=SimpleNamespace(**{}), after=SimpleNamespace(**after), extra=None, reason=reason, guild=guild, id=1,
    )


class _Diff(SimpleNamespace):
    def __iter__(self) -> Any:
        return iter(self.__dict__.items())


def _listen(bot: Any) -> tuple[ServerLogsCog, list[tuple[Any, str]], list[str]]:
    cog = ServerLogsCog(bot)
    lines: list[tuple[Any, str]] = []
    alerts: list[str] = []
    cog.hub = SimpleNamespace(  # type: ignore[assignment]
        is_active=lambda _g: True, is_quiet=bot.log_hub.is_quiet,
        line=lambda _g, where, text: lines.append((where, text)),
        push=lambda _g, where, embed, **kw: alerts.append((kw.get("content") or "no ping") + " " + embed.description),
    )
    return cog, lines, alerts


@pytest.mark.asyncio
async def test_deleting_many_channels_raises_one_alarm() -> None:
    cog, lines, alerts = _listen(_bot(logs_category=2))
    for _ in range(8):
        entry = _entry(A.channel_delete, 60)
        entry.before, entry.after = _Diff(name="room"), _Diff()
        await cog.on_audit_log_entry_create(entry)
    assert len(alerts) == 1 and alerts[0].startswith("<@50> ") and "3 channels deleted" in alerts[0]
    assert len(lines) == 8


@pytest.mark.asyncio
async def test_the_bots_own_routine_is_quiet_but_an_unexplained_change_is_not() -> None:
    bot = _bot(logs_category=2)
    cog, lines, alerts = _listen(bot)

    async def by_the_bot(reason: str | None) -> None:
        entry = _entry(A.channel_delete, 99, reason=reason)
        entry.before, entry.after = _Diff(name="room"), _Diff()
        await cog.on_audit_log_entry_create(entry)

    for _ in range(5):
        await by_the_bot("Personal room empty")
    assert lines == [] and alerts == []
    with bot.log_hub.quiet(GUILD):
        await by_the_bot(None)
    assert lines == []
    for _ in range(3):
        await by_the_bot(None)  # what a stolen token would look like
    assert len(lines) == 3 and len(alerts) == 1


@pytest.mark.asyncio
async def test_giving_administrator_alarms_but_does_not_ping_the_owner_about_themselves() -> None:
    cog, _lines, alerts = _listen(_bot(logs_category=2))
    role = SimpleNamespace(name="Boss", permissions=discord.Permissions(administrator=True))
    for user in (60, 50):
        entry = _entry(A.member_role_update, user)
        entry.before, entry.after = _Diff(roles=[]), _Diff(roles=[role])
        await cog.on_audit_log_entry_create(entry)
    assert alerts[0].startswith("<@50> ") and alerts[1].startswith("no ping ")


@pytest.mark.asyncio
async def test_a_member_who_changes_twice_quickly_is_logged_once_per_change() -> None:
    """``after`` is the live member, so it changes while the code is waiting."""
    cog, lines, _alerts = _listen(_bot(logs_category=2))

    def member(**values: Any) -> Any:
        base = dict(id=7, name="sam", nick=None, display_name="sam", timed_out_until=None, premium_since=None,
                    guild_avatar=None, guild=SimpleNamespace(id=GUILD))
        return SimpleNamespace(**{**base, **values})

    live = member(nick="Sammy")
    first = asyncio.create_task(cog.on_member_update(member(), live))
    await asyncio.sleep(0)
    live.nick, live.premium_since = "Samuel", discord.utils.utcnow()
    second = asyncio.create_task(cog.on_member_update(member(nick="Sammy"), live))
    await asyncio.gather(first, second)
    text = [line for _, line in lines]
    assert sum("started boosting" in line for line in text) == 1
    assert any("**sam** → **Sammy**" in line for line in text) and any("**Sammy** → **Samuel**" in line for line in text)
    assert len(text) == 3


@pytest.mark.asyncio
async def test_a_boost_already_visible_in_the_first_of_two_updates_is_logged_once() -> None:
    """Both updates can arrive before either is handled, and share ``after``."""
    cog, lines, _alerts = _listen(_bot(logs_category=2))
    base = dict(id=7, name="sam", nick=None, display_name="sam", timed_out_until=None, premium_since=None,
                guild_avatar=None, guild=SimpleNamespace(id=GUILD))
    live = SimpleNamespace(**{**base, "premium_since": discord.utils.utcnow()})
    for _ in range(2):
        await cog.on_member_update(SimpleNamespace(**base), live)
    assert [line for _, line in lines if "boosting" in line] == [lines[0][1]]
    live.premium_since = None
    await cog.on_member_update(SimpleNamespace(**{**base, "premium_since": discord.utils.utcnow()}), live)
    assert "stopped boosting" in lines[-1][1]


def test_the_logs_category_key_is_what_switches_logging_on() -> None:
    bot = _bot(logs_category=2)
    assert bot.log_hub.is_active(bot.guild) and LOGS_CATEGORY == "logs-category"
