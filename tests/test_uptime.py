"""Tests for /uptime, which tells administrators when the bot last restarted."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest
from discord import app_commands

from cogs.utility import HELP_SECTIONS, UtilityCog, running_for
from utils.command_replies import is_staff_command

MINUTE, HOUR, DAY = 60, 3600, 86400


@pytest.mark.parametrize(("seconds", "words"), [
    (-3, "0 seconds"),      # the clock of the host was set back
    (0.4, "0 seconds"),
    (1, "1 second"),
    (59.9, "59 seconds"),
    (MINUTE, "1 minute"),
    (12 * MINUTE + 5, "12 minutes 5 seconds"),
    (HOUR - 1, "59 minutes 59 seconds"),
    (2 * HOUR + 14 * MINUTE + 9, "2 hours 14 minutes"),
    (DAY + 5 * MINUTE, "1 day 5 minutes"),
    (3 * DAY + 4 * HOUR + 59 * MINUTE, "3 days 4 hours"),
    (400 * DAY, "400 days"),
])
def test_the_time_is_told_in_words(seconds: float, words: str) -> None:
    assert running_for(seconds) == words


def test_uptime_is_for_administrators_only() -> None:
    command = UtilityCog.uptime_cmd
    assert command.default_permissions == discord.Permissions(administrator=True)   # hidden from the others
    assert command.guild_only
    assert is_staff_command(command)        # so its answer is not moved to #bot-commands
    everything_else = discord.Permissions.all()
    everything_else.administrator = False
    with pytest.raises(app_commands.MissingPermissions):
        command.checks[0](SimpleNamespace(permissions=everything_else))
    assert command.checks[0](SimpleNamespace(permissions=discord.Permissions(administrator=True)))
    assert any(line.startswith("/uptime") for line, _about in HELP_SECTIONS["utility"][3])


@pytest.mark.asyncio
async def test_uptime_privately_tells_how_long_and_since_when() -> None:
    started = time.time() - (2 * HOUR + 14 * MINUTE + 30)
    cog = UtilityCog(SimpleNamespace(started_at=started))  # type: ignore[arg-type]
    interaction = MagicMock()
    interaction.response.send_message = AsyncMock()
    await UtilityCog.uptime_cmd.callback(cog, interaction)  # type: ignore[arg-type]
    (text,), sent = interaction.response.send_message.await_args
    assert "**2 hours 14 minutes**" in text and f"<t:{int(started)}:F>" in text
    assert sent["ephemeral"] is True
