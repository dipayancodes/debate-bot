"""Automated tests for config, SQLite database, ELO math, cogs, and persistent buttons."""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest
import pytest_asyncio

from bot import EXTENSIONS, DebateBot
from cogs.channels import ChannelLockButton
from cogs.debate import DebateActionButton
from cogs.moderation import ModActionButton
from cogs.polls import PollActionButton
from cogs.roles import SelfRoleHubButton
from cogs.utility import AckButton
from config import Config, load_config
from database import Database, compute_elo_delta
from utils.channel_catalog import CHANNEL_BLUEPRINT
from utils.role_catalog import (
    CATEGORY_ORDER,
    ROLE_CATALOG,
    SELF_ASSIGN_CATEGORIES,
    roles_by_category,
)


@pytest_asyncio.fixture
async def db(tmp_path: Path):
    database = Database(tmp_path / "test.db")
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


def test_load_config_valid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TOKEN", raising=False)
    monkeypatch.delenv("GUILD_ID", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("TOKEN=abc.def.ghi\nGUILD_ID=123456789\n", encoding="utf-8")

    cfg = load_config(env_file)
    assert cfg.token == "abc.def.ghi"
    assert cfg.guild_id == 123456789


def test_load_config_missing_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TOKEN", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("GUILD_ID=123\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="Missing Discord bot token"):
        load_config(env_file)


def test_elo_delta_symmetry() -> None:
    win_delta = compute_elo_delta(1000, 1000, 1.0)
    loss_delta = compute_elo_delta(1000, 1000, 0.0)
    draw_delta = compute_elo_delta(1000, 1000, 0.5)
    assert win_delta == 16
    assert loss_delta == -16
    assert draw_delta == 0


@pytest.mark.asyncio
async def test_debate_full_lifecycle_and_elo(db: Database) -> None:
    guild_id = 100
    debate = await db.create_debate(
        guild_id=guild_id,
        channel_id=200,
        topic="AI should be open source",
        creator_id=1,
        mode="1v1",
        round_minutes=5,
        max_rounds=2,
    )
    did = debate["id"]

    # Cannot start without both sides
    ok, _, _ = await db.start_debate(did)
    assert not ok

    # Join FOR and check 1v1 capacity
    ok, _ = await db.join_debate(did, user_id=10, side="for")
    assert ok
    ok, msg = await db.join_debate(did, user_id=11, side="for")
    assert not ok and "full" in msg.lower()

    # Join AGAINST and leave/rejoin
    ok, _ = await db.join_debate(did, user_id=20, side="against")
    assert ok
    ok, _ = await db.leave_debate(did, user_id=20)
    assert ok
    ok, _ = await db.join_debate(did, user_id=20, side="against")
    assert ok

    # Start debate
    ok, _, started = await db.start_debate(did)
    assert ok and started is not None
    assert started["status"] == "active"
    assert started["current_round"] == 1

    # Advance round 1 -> 2 -> voting
    outcome, updated = await db.advance_round(did, voting_minutes=3)
    assert outcome == "next_round"
    assert updated is not None and updated["current_round"] == 2

    outcome, voting_debate = await db.advance_round(did, voting_minutes=3)
    assert outcome == "voting"
    assert voting_debate is not None and voting_debate["status"] == "voting"

    # Debaters cannot vote in their own match
    ok, msg = await db.cast_debate_vote(did, user_id=10, side="for")
    assert not ok and "cannot vote" in msg.lower()

    # Spectators vote and switch vote
    ok, _ = await db.cast_debate_vote(did, user_id=30, side="against")
    assert ok
    ok, _ = await db.cast_debate_vote(did, user_id=30, side="for")
    assert ok
    ok, _ = await db.cast_debate_vote(did, user_id=31, side="for")
    assert ok

    # Finish debate and check ELO & leaderboard
    finished, counts, deltas = await db.finish_debate(did)
    assert finished is not None
    assert finished["winner_side"] == "for"
    assert counts == {"for": 2, "against": 0}
    assert deltas[10] == 16
    assert deltas[20] == -16

    records = {row["user_id"]: row for row in await db.list_debate_records(guild_id)}
    assert (records[10]["wins"], records[10]["losses"]) == (1, 0)
    assert (records[20]["wins"], records[20]["losses"]) == (0, 1)
    assert (await db.get_user_stats(guild_id, 10))["elo"] == 1016


@pytest.mark.asyncio
async def test_polls_single_and_multi_select(db: Database) -> None:
    poll = await db.create_poll(
        guild_id=1,
        channel_id=2,
        question="Best format?",
        creator_id=99,
        options=["1v1", "2v2", "Open"],
        multi_select=False,
        duration_minutes=5,
    )
    pid = poll["id"]

    # Single-select replaces prior vote
    await db.toggle_poll_vote(pid, user_id=50, option_index=0)
    await db.toggle_poll_vote(pid, user_id=50, option_index=1)
    counts, voters = await db.get_poll_results(pid, 3)
    assert counts == [0, 1, 0]
    assert voters == 1

    # Toggle off same option
    await db.toggle_poll_vote(pid, user_id=50, option_index=1)
    counts, voters = await db.get_poll_results(pid, 3)
    assert counts == [0, 0, 0]
    assert voters == 0

    # Multi-select allows multiple options
    multi = await db.create_poll(
        guild_id=1,
        channel_id=2,
        question="Topics?",
        creator_id=99,
        options=["AI", "Law"],
        multi_select=True,
    )
    await db.toggle_poll_vote(multi["id"], user_id=50, option_index=0)
    await db.toggle_poll_vote(multi["id"], user_id=50, option_index=1)
    m_counts, m_voters = await db.get_poll_results(multi["id"], 2)
    assert m_counts == [1, 1]
    assert m_voters == 1

    # Due poll lookup
    due = await db.get_due_polls(now=time.time() + 600)
    assert any(p["id"] == pid for p in due)
    closed = await db.close_poll(pid)
    assert closed is not None and closed["closed"] is True


@pytest.mark.asyncio
async def test_warnings_and_guild_settings(db: Database) -> None:
    total = await db.add_warning(1, 42, 99, "Off-topic spam")
    assert total == 1
    warns = await db.get_warnings(1, 42)
    assert len(warns) == 1
    assert warns[0]["reason"] == "Off-topic spam"
    cleared = await db.clear_warnings(1, 42)
    assert cleared == 1

    updated = await db.update_guild_settings(1, default_round_minutes=7, voting_minutes=4)
    assert updated["default_round_minutes"] == 7
    assert updated["voting_minutes"] == 4


@pytest.mark.asyncio
async def test_bot_loads_all_cogs_and_slash_commands(tmp_path: Path) -> None:
    cfg = Config(token="dummy", guild_id=None, db_path=tmp_path / "bot.db", log_level="INFO")
    db = Database(cfg.db_path)
    await db.connect()
    bot = DebateBot(config=cfg, db=db)

    try:
        for ext in EXTENSIONS:
            await bot.load_extension(ext)

        command_names = {cmd.name for cmd in bot.tree.get_commands()}
        assert {
            "debate",
            "poll",
            "roles",
            "channels",
            "mod",
            "automod",
            "help",
            "ping",
            "serverinfo",
            "userinfo",
            "announce",
            "sync",
        } <= command_names

        # Check persistent DynamicItem regex templates
        assert re.fullmatch(DebateActionButton.__discord_ui_compiled_template__, "debate:join_for:12")  # type: ignore[attr-defined]
        assert re.fullmatch(DebateActionButton.__discord_ui_compiled_template__, "debate:close_vote:9")  # type: ignore[attr-defined]
        assert re.fullmatch(PollActionButton.__discord_ui_compiled_template__, "poll:opt_2:7")  # type: ignore[attr-defined]
        assert re.fullmatch(ModActionButton.__discord_ui_compiled_template__, "mod:clear_warns:555")  # type: ignore[attr-defined]
        assert re.fullmatch(SelfRoleHubButton.__discord_ui_compiled_template__, "rolehub:topics")  # type: ignore[attr-defined]
        assert re.fullmatch(ChannelLockButton.__discord_ui_compiled_template__, "chanlock:unlock:12345")  # type: ignore[attr-defined]
        assert re.fullmatch(AckButton.__discord_ui_compiled_template__, "util:ack:3")  # type: ignore[attr-defined]
    finally:
        await bot.close()


def test_role_catalog_completeness_and_hierarchy() -> None:
    assert len(ROLE_CATALOG) == 100
    names = [r.name for r in ROLE_CATALOG]
    assert len(names) == len(set(names)), "Duplicate role names found in ROLE_CATALOG"
    assert set(CATEGORY_ORDER) == {r.category for r in ROLE_CATALOG}

    # Verify progression ranks are strictly ordered highest -> lowest
    ranks = [r.name for r in roles_by_category("Progression Ranks")]
    assert ranks == [
        "Grandmaster",
        "Veteran",
        "Strategist",
        "Rhetorician",
        "Orator",
        "Advocate",
        "Debater",
        "Newcomer",
    ]

    # Verify self-assign categories fit comfortably in Discord button rows (<= 20 per board)
    for cat_name, _ in SELF_ASSIGN_CATEGORIES.values():
        cat_roles = roles_by_category(cat_name)
        assert 1 <= len(cat_roles) <= 20
        assert all(r.self_assign for r in cat_roles)


def test_channel_blueprint_counts_and_limits() -> None:
    assert len(CHANNEL_BLUEPRINT) == 15
    total_channels = sum(len(c.channels) for c in CHANNEL_BLUEPRINT)
    assert total_channels == 179

    by_name = {c.name: c for c in CHANNEL_BLUEPRINT}
    assert by_name["STAFF"].policy == "staff_hidden"

    solo_duo = {ch.name: ch for ch in by_name["SOLO AND DUO ROOMS"].channels}
    assert solo_duo["Solo 1"].user_limit == 1
    assert solo_duo["Solo 10"].user_limit == 1
    assert solo_duo["Duo 1"].user_limit == 2
    assert solo_duo["Duo 10"].user_limit == 2

    trio_quartet = {ch.name: ch for ch in by_name["TRIO AND QUARTET ROOMS"].channels}
    assert trio_quartet["Trio 1"].user_limit == 3
    assert trio_quartet["Quartet 10"].user_limit == 4

    squad_sextet = {ch.name: ch for ch in by_name["SQUAD AND SEXTET ROOMS"].channels}
    assert squad_sextet["Squad 1"].user_limit == 5
    assert squad_sextet["Sextet 10"].user_limit == 6

    daily = {ch.name: ch for ch in by_name["DAILY DISCUSSION"].channels}
    assert daily["controversial-topics"].kind == "forum"
    assert daily["controversial-topics"].policy == "restricted_debate"


@pytest.mark.asyncio
async def test_role_toggle_button_preserves_view_after_clear_items() -> None:
    from unittest.mock import AsyncMock, MagicMock

    import discord
    from cogs.roles import SelfRolePickerView

    role = MagicMock(spec=discord.Role)
    role.id = 111
    role.name = "Politics"
    role.position = 5
    role.is_default.return_value = False
    role.managed = False

    bot_top = MagicMock(spec=discord.Role)
    bot_top.position = 50

    guild = MagicMock(spec=discord.Guild)
    guild.roles = [role]
    guild.me = MagicMock()
    guild.me.top_role = bot_top
    guild.get_role.return_value = role

    member = MagicMock(spec=discord.Member)
    member.roles = []
    member.add_roles = AsyncMock()
    member.remove_roles = AsyncMock()

    view = SelfRolePickerView(guild, member, "Topic Interest Roles", "📚")
    politics_btn = next(
        item for item in view.children if getattr(item, "spec", None) and item.spec.name == "Politics"
    )

    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = guild
    interaction.user = member
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.edit_original_response = AsyncMock()

    await politics_btn.callback(interaction)

    interaction.response.defer.assert_awaited_once()
    member.add_roles.assert_awaited_once()
    interaction.edit_original_response.assert_awaited_once()


@pytest.mark.asyncio
async def test_mod_clear_warns_button_handles_ephemeral_messages(db: Database) -> None:
    from unittest.mock import AsyncMock, MagicMock

    import discord
    from cogs.moderation import ModActionButton

    await db.add_warning(guild_id=10, user_id=20, moderator_id=1, reason="Test warn")

    btn = ModActionButton(action="clear_warns", target_id=20, label="Clear Warnings")
    bot = MagicMock()
    bot.db = db

    member = MagicMock(spec=discord.Member)
    member.guild_permissions = discord.Permissions(moderate_members=True)

    guild = MagicMock(spec=discord.Guild)
    guild.id = 10

    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = guild
    interaction.user = member
    interaction.client = bot
    interaction.message = MagicMock()
    interaction.message.edit = AsyncMock()
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()

    await btn.callback(interaction)

    # The button lives on an ephemeral followup, so it must answer the component
    # interaction with edit_message rather than editing the Message object,
    # which Discord rejects for ephemeral messages.
    interaction.response.edit_message.assert_awaited_once()
    interaction.message.edit.assert_not_awaited()

    # Clearing deactivates the warning cycle but keeps the permanent record,
    # which /mod history and the escalation ladder both rely on.
    assert await db.get_warnings(10, 20, active_only=True) == []
    remaining = await db.get_warnings(10, 20)
    assert len(remaining) == 1
    assert remaining[0]["active"] == 0


@pytest.mark.asyncio
async def test_mod_warn_defers_before_sending_dm(db: Database) -> None:
    from unittest.mock import AsyncMock, MagicMock

    import discord
    from cogs.moderation import ModerationCog

    bot = MagicMock()
    bot.db = db
    bot.config = Config(token="dummy")
    cog = ModerationCog(bot)

    guild = MagicMock(spec=discord.Guild)
    guild.id = 10
    guild.name = "Debate Guild"
    guild.get_channel.return_value = None

    target = MagicMock(spec=discord.Member)
    target.id = 42
    target.mention = "<@42>"
    target.send = AsyncMock()

    moderator = MagicMock(spec=discord.Member)
    moderator.id = 99
    moderator.mention = "<@99>"

    interaction = MagicMock(spec=discord.Interaction)
    interaction.guild = guild
    interaction.channel_id = 55
    interaction.user = moderator
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()

    await cog.mod_warn.callback(cog, interaction, target, "Keep it civil")

    interaction.response.defer.assert_awaited_once()
    target.send.assert_awaited_once()
    interaction.followup.send.assert_awaited_once()
