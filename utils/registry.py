"""Channels and messages the bot made or looks after itself, by a stable key.

The first invite tracker failed because its channel ID had to be copied into a
settings file and never got there. Anything the bot creates is recorded here
the moment it exists, so there is nothing to copy.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import discord

if TYPE_CHECKING:
    from database import Database

# Keys used outside the job that creates them.
LOGS_CATEGORY = "logs-category"
INVITE_LOGS = "invite-logs"
HOST_APPLICATIONS = "host-applications"
ENGLISH_HELP = "english-help"
# Not a channel: @everyone, for whom new voice chats are opened (cogs/voice_activities.py)
VOICE_ACTIVITIES = "voice-activities"


class ObjectRegistry:
    """An in-memory view of the ``server_objects`` table, so lookups are instant."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._ids: dict[int, dict[str, int]] = {}

    async def load(self) -> None:
        self._ids = {}
        for row in await self._db.get_server_objects():
            self._ids.setdefault(int(row["guild_id"]), {})[str(row["key"])] = int(row["object_id"])

    def id(self, guild_id: int, key: str) -> int | None:
        return self._ids.get(guild_id, {}).get(key)

    def channel(self, guild: discord.Guild, key: str) -> Any | None:
        object_id = self.id(guild.id, key)
        return guild.get_channel(object_id) if object_id else None

    async def set(self, guild_id: int, key: str, object_id: int) -> None:
        await self._db.set_server_object(guild_id, key, object_id)
        self._ids.setdefault(guild_id, {})[key] = object_id

    async def remove(self, guild_id: int, key: str) -> None:
        await self._db.delete_server_object(guild_id, key)
        self._ids.get(guild_id, {}).pop(key, None)


def registered_id(bot: Any, guild_id: int | None, key: str) -> int | None:
    """Look a key up on a bot that may not have a registry at all.

    Moderation and ranking ask this on every message, and must not depend on
    the registry having been set up.
    """
    registry = getattr(bot, "registry", None)
    if guild_id is None or not isinstance(registry, ObjectRegistry):
        return None
    return registry.id(guild_id, key)
