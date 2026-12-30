"""Tests for Phase 2: Tickets, Report/Support panels, DM-advertising context menu, and resolvers."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
import pytest_asyncio

from cogs.ai_moderation import AIModerationCog
from cogs.tickets import (
    CloseTicketConfirmView,
    TicketControlButton,
    TicketOpenButton,
    _staff_roles,
    _ticket_category,
    open_ticket_for_member,
)
from config import Config
from database import Database
from utils.resolvers import resolve_channel, resolve_role, slugify_ticket_username


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "tickets_test.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


def test_slugify_and_resolvers() -> None:
    assert slugify_ticket_username("John Doe!! 123", "report") == "john-doe-123-report"
    assert slugify_ticket_username("___", "support") == "user-support"
    assert len(slugify_ticket_username("a" * 150, "report")) <= 100

    cfg = Config(token="dummy", channel_name_prefix_strip=True)
    ch = MagicMock(spec=discord.TextChannel)
    ch.name = "💬┊general"
    ch.id = 555

    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.channels = [ch]
    guild.get_channel.return_value = ch

    assert resolve_channel(guild, "general", cfg) is ch

    mod_role = MagicMock(spec=discord.Role)
    mod_role.id = 77
    mod_role.name = "Head Moderator"
    mod_role.is_default.return_value = False
    guild.roles = [mod_role]
    guild.get_role.return_value = None
    assert resolve_role(guild, None, "Head Moderator") is mod_role


@pytest.mark.asyncio
async def test_ticket_open_prevents_duplicates_and_supports_prefill(db: Database) -> None:
    bot = MagicMock()
    bot.db = db
    bot.config = Config(token="dummy", report_category_id=1577947733132578878)

    category = MagicMock(spec=discord.CategoryChannel)
    category.id = 1577947733132578878

    admin_role = MagicMock(spec=discord.Role)
    admin_role.id = 10
    admin_role.name = "Administrator"
    admin_role.mention = "<@&10>"
    admin_role.is_default.return_value = False

    created_channel = MagicMock(spec=discord.TextChannel)
    created_channel.id = 9001
    created_channel.mention = "<#9001>"
    created_channel.send = AsyncMock()

    guild = MagicMock(spec=discord.Guild)
    guild.id = 1
    guild.default_role = MagicMock(spec=discord.Role)
    guild.me = MagicMock(spec=discord.Member)
    guild.roles = [admin_role]
    guild.get_role.return_value = None
    guild.get_channel.side_effect = lambda cid: (
        category if cid == 1577947733132578878 else (created_channel if cid == 9001 else None)
    )
    guild.create_text_channel = AsyncMock(return_value=created_channel)

    opener = MagicMock(spec=discord.Member)
    opener.id = 42
    opener.name = "Alice!"
    opener.mention = "<@42>"
    opener.__str__ = lambda self: "Alice#0001"

    reported = MagicMock(spec=discord.Member)
    reported.id = 88
    reported.mention = "<@88>"

    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = guild
    interaction.user = opener
    interaction.client = bot
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()

    # 1st click opens a report ticket pre-filled with reported user
    await open_ticket_for_member(interaction, ticket_type="report", reported_user=reported)
    guild.create_text_channel.assert_awaited_once()
    kwargs = guild.create_text_channel.call_args.kwargs
    assert kwargs["name"] == "alice-report"
    assert kwargs["category"] is category
    assert kwargs["overwrites"][guild.default_role].view_channel is False
    assert kwargs["overwrites"][opener].view_channel is True
    assert kwargs["overwrites"][admin_role].view_channel is True
    created_channel.send.assert_awaited_once()
    assert "<@88>" in created_channel.send.call_args.kwargs["embed"].description

    # 2nd click does NOT create a duplicate report ticket
    await open_ticket_for_member(interaction, ticket_type="report")
    assert guild.create_text_channel.await_count == 1
    assert "already have an open" in interaction.followup.send.call_args.args[0].lower()

    # Support ticket is tracked separately (1 per type)
    support_ch = MagicMock(spec=discord.TextChannel)
    support_ch.id = 9002
    support_ch.mention = "<#9002>"
    support_ch.send = AsyncMock()
    guild.create_text_channel.return_value = support_ch

    await open_ticket_for_member(interaction, ticket_type="support")
    assert guild.create_text_channel.await_count == 2
    assert guild.create_text_channel.call_args.kwargs["name"] == "alice-support"


def _category(category_id: int, name: str) -> MagicMock:
    category = MagicMock(spec=discord.CategoryChannel)
    category.id, category.name = category_id, name
    return category


@pytest.mark.parametrize(("settings", "expected"), [
    ({"report_category_id": 20}, 20),
    ({"report_category_id": 30}, 10),                            # that one is for muted members, found by its name
    ({"report_category_id": 40, "muted_category_id": 40}, 10),   # or by its ID
    ({"report_category_id": 999}, 10),                           # it no longer exists
    ({}, 10),
])
def test_a_ticket_never_opens_among_the_channels_of_muted_members(settings: dict[str, int], expected: int) -> None:
    categories = {i: _category(i, name) for i, name in ((10, "Support"), (20, "Reports"), (30, "🔇┊Muted"), (40, "Silenced"))}
    button = MagicMock(spec=discord.TextChannel)
    button.category = categories[10]
    guild = MagicMock(spec=discord.Guild)
    guild.categories = list(categories.values())
    guild.get_channel.side_effect = {**categories, 5: button}.get
    bot = MagicMock()
    bot.config = Config(token="dummy", channel_ids={"create-ticket": 5}, **settings)  # type: ignore[arg-type]
    category = _ticket_category(guild, bot)
    assert category is not None and category.id == expected


@pytest.mark.asyncio
async def test_automatic_moderation_never_acts_in_a_ticket(db: Database) -> None:
    """People paste there what somebody else wrote. It must not count against them."""
    bot = MagicMock()
    bot.db, bot.config = db, Config(token="dummy", moderation_enabled=True, ai_moderation_enabled=True)
    await db.create_ticket(guild_id=1, channel_id=9001, opener_id=42, ticket_type="report")
    cog = AIModerationCog.__new__(AIModerationCog)
    cog.bot, cog.queue, cog.context_store = bot, MagicMock(), MagicMock(ensure_seeded=AsyncMock())
    seeded = cog.context_store.ensure_seeded
    for channel_id, looked_at in ((9001, False), (9002, True)):
        message = MagicMock(spec=discord.Message)
        message.guild.id, message.content = 1, "He wrote: I will find you and hurt you"
        message.author = MagicMock(spec=discord.Member, bot=False, roles=[], guild_permissions=discord.Permissions.none())
        message.channel = MagicMock(spec=discord.TextChannel, id=channel_id, category=None)
        message.channel.name, message.channel.guild.id = "sam-report", 1
        seeded.reset_mock()
        seeded.side_effect = RuntimeError("far enough")
        with contextlib.suppress(RuntimeError):
            await cog._enqueue_message(message)
        assert seeded.called is looked_at


def test_ticket_dynamic_item_templates() -> None:
    assert re.fullmatch(TicketOpenButton.__discord_ui_compiled_template__, "ticket:open:report")  # type: ignore[attr-defined]
    assert re.fullmatch(TicketOpenButton.__discord_ui_compiled_template__, "ticket:open:support")  # type: ignore[attr-defined]
    assert re.fullmatch(TicketControlButton.__discord_ui_compiled_template__, "ticket:ctrl:claim:9001")  # type: ignore[attr-defined]
    assert re.fullmatch(TicketControlButton.__discord_ui_compiled_template__, "ticket:ctrl:close:9001")  # type: ignore[attr-defined]


def test_support_team_is_on_the_ticket_staff() -> None:
    """The guide says they answer tickets, and for a while they could not see one."""
    support = MagicMock(spec=discord.Role)
    support.id, support.name = 31, "Support Team"
    support.is_default.return_value = False
    guild = MagicMock(spec=discord.Guild)
    guild.roles, guild.get_role.side_effect = [support], {31: support}.get
    bot = MagicMock()
    bot.config = Config(token="dummy", role_ids={"support-team": 31})
    assert support in _staff_roles(guild, bot)


def _closing(channel_send: AsyncMock) -> tuple[MagicMock, MagicMock]:
    channel = MagicMock(spec=discord.TextChannel)
    channel.id, channel.name, channel.guild = 9001, "alice-report", MagicMock(spec=discord.Guild)
    channel.send, channel.delete = channel_send, AsyncMock()
    interaction = MagicMock(spec=discord.Interaction)
    interaction.user.id, interaction.channel, interaction.guild = 42, channel, channel.guild
    interaction.response = MagicMock()
    interaction.response.edit_message = AsyncMock()
    return interaction, channel


@pytest.mark.asyncio
async def test_a_ticket_still_closes_when_its_copy_cannot_be_saved(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cogs.tickets.asyncio.sleep", AsyncMock())
    interaction, channel = _closing(AsyncMock())
    channel.history.side_effect = RuntimeError("Discord is having a bad day")
    bot = MagicMock()
    bot.db = db
    view = CloseTicketConfirmView(bot, 9001, 42)
    await view.confirm_btn.callback(interaction)
    channel.delete.assert_awaited_once()


@pytest.mark.asyncio
async def test_no_copy_is_attempted_before_ticket_logs_exists(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cogs.tickets.asyncio.sleep", AsyncMock())
    interaction, channel = _closing(AsyncMock())
    bot = MagicMock()
    bot.db = db
    bot.log_hub.channel_id.return_value = None
    await CloseTicketConfirmView(bot, 9001, 42).confirm_btn.callback(interaction)
    channel.history.assert_not_called()
    channel.delete.assert_awaited_once()
