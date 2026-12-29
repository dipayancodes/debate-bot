"""Build the /fetch export: one JSON document describing the whole server.

This works from Discord's raw REST data rather than discord.py's objects. The
library keeps only the fields and permission bits it already knows and drops
the rest without a word, which an export that promises everything cannot do.
"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timezone
from typing import Any

import discord

log = logging.getLogger("debate_bot.server_dump")

# discord.py's primary name for these three is an older one than Discord's own.
# Both spellings work in discord.py code.
_OFFICIAL_PERMISSION_NAMES = {
    "read_messages": "view_channel",
    "external_emojis": "use_external_emojis",
    "external_stickers": "use_external_stickers",
}
PERMISSION_NAMES: dict[int, str] = {
    discord.Permissions(**{name: True}).value.bit_length() - 1:
        _OFFICIAL_PERMISSION_NAMES.get(name, name)
    for name, _ in discord.Permissions.none()
}
ADMINISTRATOR = discord.Permissions(administrator=True).value

CHANNEL_FLAG_NAMES = {
    1: "pinned",
    4: "require_tag",
    15: "hide_media_download_options",
    21: "spoiler_channel",
}
SYSTEM_MESSAGE_NAMES = {
    0: "join_messages",
    1: "boost_messages",
    2: "setup_tips",
    3: "join_message_replies",
    4: "role_subscription_messages",
    5: "role_subscription_message_replies",
}

HOW_TO_READ = {
    "role_permissions": (
        "A role's 'permissions' list is what that role can do across the whole server. "
        "Anything not in the list is off for that role."
    ),
    "channel_permissions": (
        "'permission_overwrites' is what is set on that channel itself: 'allow' is the green "
        "tick, 'deny' is the red cross. A permission in neither list is the grey slash, so the "
        "role's server-wide setting applies. An empty list means nothing is set on the channel. "
        "A member without a name has left the server."
    ),
    "administrator": (
        "A role with 'administrator' can do everything everywhere, whatever a channel denies."
    ),
    "channel_types": "'news' is an announcement channel and 'stage_voice' is a stage.",
    "threads": (
        "Open threads and forum posts. They have no permissions of their own and follow their "
        "parent channel. Archived ones are not listed."
    ),
    "hidden_from_bot": (
        "Discord does not tell a bot the name or permissions of a channel the bot cannot view. "
        "Those channels are listed with their id and no name."
    ),
    "not_included": (
        "Members, messages, archived threads, invites, webhooks, bans and AutoMod rules."
    ),
}

# Raw field -> name in the file, for settings copied across unchanged. A setting
# is written only when Discord sent it, so each kind of channel shows its own.
_CHANNEL_SETTINGS = {
    "topic": "topic",
    "nsfw": "nsfw",
    "rate_limit_per_user": "slowmode_seconds",
    "default_thread_rate_limit_per_user": "default_thread_slowmode_seconds",
    "default_auto_archive_duration": "default_auto_archive_minutes",
    "bitrate": "bitrate",
    "user_limit": "user_limit",
    "rtc_region": "voice_region",
}
_CHANNEL_CHOICES: dict[str, tuple[str, Any]] = {
    "video_quality_mode": ("video_quality", discord.VideoQualityMode),
    "default_sort_order": ("default_sort_order", discord.ForumOrderType),
    "default_forum_layout": ("default_layout", discord.ForumLayoutType),
}
# Handled by name in _channel_entry, or activity rather than a setting.
_CHANNEL_HANDLED = {
    "id", "name", "type", "position", "parent_id", "permission_overwrites", "flags",
    "available_tags", "default_reaction_emoji", "guild_id", "last_message_id",
    "last_pin_timestamp", *_CHANNEL_SETTINGS, *_CHANNEL_CHOICES,
}
_ROLE_HANDLED = {
    "id", "name", "position", "color", "colors", "hoist", "mentionable", "managed", "icon",
    "unicode_emoji", "permissions", "tags", "flags",
}


# --- Small conversions ------------------------------------------------------

def _bit_names(value: int | str, names: dict[int, str], unknown: str) -> list[str]:
    bits = int(value)
    return [
        names.get(bit, f"{unknown}_{bit}")
        for bit in range(bits.bit_length())
        if bits >> bit & 1
    ]


def permission_names(value: int | str) -> list[str]:
    """Every permission set in a bit field, including any newer than the library."""
    return _bit_names(value, PERMISSION_NAMES, "unknown_permission_bit")


def _choice(options: Any, value: Any) -> Any:
    """The name of a numbered option, or the bare number if it is a new one."""
    return next((option.name for option in options if option.value == value), value)


def _channel_type(value: int) -> str:
    name = _choice(discord.ChannelType, value)
    return name if isinstance(name, str) else f"unknown_type_{value}"


def _colour(value: int | None) -> str | None:
    return f"#{value:06x}" if value else None


def _created_at(snowflake: str) -> str:
    return discord.utils.snowflake_time(int(snowflake)).isoformat(timespec="seconds")


def _image(folder: str, owner_id: str, image_hash: str | None) -> str | None:
    if not image_hash:
        return None
    extension = "gif" if image_hash.startswith("a_") else "png"
    return f"https://cdn.discordapp.com/{folder}/{owner_id}/{image_hash}.{extension}"


def _emoji(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if not payload or not (payload.get("emoji_id") or payload.get("emoji_name")):
        return None
    return {"id": payload.get("emoji_id"), "name": payload.get("emoji_name")}


def _leftovers(payload: dict[str, Any], handled: set[str]) -> dict[str, Any]:
    """Fields Discord sent that nothing here knows about, kept as they came."""
    return {
        key: value for key, value in payload.items()
        if key not in handled and value not in (None, "", [], {})
    }


# --- One entry per thing ----------------------------------------------------

def _role_entry(
    role: dict[str, Any],
    guild_id: str,
    member_counts: dict[str, int] | None,
    server_member_count: int | None,
) -> dict[str, Any]:
    colours = role.get("colors") or {}
    is_everyone = role["id"] == guild_id
    entry: dict[str, Any] = {
        "id": role["id"],
        "name": role["name"],
        "position": role["position"],
        "color": _colour(colours.get("primary_color", role.get("color"))),
        "hoisted": role["hoist"],
        "mentionable": role["mentionable"],
        "managed_by_integration": role["managed"],
        "is_everyone": is_everyone,
        "member_count": None if member_counts is None else member_counts.get(role["id"], 0),
        "created_at": _created_at(role["id"]),
    }
    if is_everyone:
        entry["member_count"] = server_member_count  # Discord leaves it out of the counts.
    for key in ("secondary", "tertiary"):
        if colours.get(f"{key}_color") is not None:
            entry[f"{key}_color"] = f"#{colours[f'{key}_color']:06x}"
    if role.get("icon"):
        entry["icon_url"] = _image("role-icons", role["id"], role["icon"])
    if role.get("unicode_emoji"):
        entry["emoji"] = role["unicode_emoji"]
    # Discord marks a true tag by sending the key with a null value.
    tags = {key: True if value is None else value for key, value in (role.get("tags") or {}).items()}
    if tags:
        entry["tags"] = tags
    if int(role.get("flags") or 0) & 1:
        entry["offered_in_onboarding"] = True
    entry["administrator"] = bool(int(role["permissions"]) & ADMINISTRATOR)
    entry["permissions"] = permission_names(role["permissions"])
    entry["permissions_value"] = role["permissions"]
    if other := _leftovers(role, _ROLE_HANDLED):
        entry["other"] = other
    return entry


def _overwrite_entries(
    channel: dict[str, Any],
    role_order: dict[str, tuple[int, str]],
    member_name: Callable[[str], str | None],
) -> list[dict[str, Any]]:
    entries = []
    for overwrite in channel.get("permission_overwrites") or []:
        target_id, is_role = overwrite["id"], int(overwrite["type"]) == 0
        name = role_order[target_id][1] if is_role and target_id in role_order else None
        entries.append({
            "type": "role" if is_role else "member",
            "id": target_id,
            "name": name if is_role else member_name(target_id),
            "allow": permission_names(overwrite["allow"]),
            "deny": permission_names(overwrite["deny"]),
            "allow_value": overwrite["allow"],
            "deny_value": overwrite["deny"],
        })
    # Roles in the server's own order from the top, then individual members.
    last = len(role_order)
    entries.sort(key=lambda e: (e["type"] != "role", role_order.get(e["id"], (last, ""))[0]))
    return entries


def _overwrite_key(channel: dict[str, Any]) -> set[tuple[str, int, int, int]]:
    return {
        (o["id"], int(o["type"]), int(o["allow"]), int(o["deny"]))
        for o in channel.get("permission_overwrites") or []
    }


def _channel_entry(
    channel: dict[str, Any],
    categories: dict[str, dict[str, Any]],
    role_order: dict[str, tuple[int, str]],
    member_name: Callable[[str], str | None],
) -> dict[str, Any]:
    entry: dict[str, Any] = {"id": channel["id"], "name": channel["name"]}
    is_category = channel["type"] == discord.ChannelType.category.value
    category = categories.get(channel.get("parent_id") or "")
    if not is_category:
        entry["type"] = _channel_type(channel["type"])
        entry["category_id"] = channel.get("parent_id")
        entry["category_name"] = category["name"] if category else None
    entry["position"] = channel.get("position")
    entry["created_at"] = _created_at(channel["id"])

    if not is_category:
        for field, label in _CHANNEL_SETTINGS.items():
            if field in channel:
                entry[label] = channel[field]
        for field, (label, options) in _CHANNEL_CHOICES.items():
            if channel.get(field) is not None:
                entry[label] = _choice(options, channel[field])
        if "available_tags" in channel:
            entry["tags"] = [
                {
                    "id": tag["id"],
                    "name": tag["name"],
                    "moderators_only": tag.get("moderated", False),
                    "emoji": _emoji(tag),
                }
                for tag in channel["available_tags"]
            ]
            entry["default_reaction"] = _emoji(channel.get("default_reaction_emoji"))
    if flags := _bit_names(channel.get("flags") or 0, CHANNEL_FLAG_NAMES, "unknown_flag_bit"):
        entry["flags"] = flags
    if other := _leftovers(channel, _CHANNEL_HANDLED):
        entry["other"] = other

    if category:
        entry["permissions_synced_with_category"] = _overwrite_key(channel) == _overwrite_key(category)
    entry["permission_overwrites"] = _overwrite_entries(channel, role_order, member_name)
    return entry


def _hidden_entry(
    channel: discord.abc.GuildChannel, categories: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """A channel the bot cannot view: Discord gives only these few fields."""
    entry: dict[str, Any] = {"id": str(channel.id), "name": None, "hidden_from_bot": True}
    if channel.type is not discord.ChannelType.category:
        parent = str(channel.category_id) if channel.category_id else None
        entry["type"] = str(channel.type)
        entry["category_id"] = parent
        entry["category_name"] = categories[parent]["name"] if parent in categories else None
    entry["position"] = channel.position
    entry["created_at"] = _created_at(entry["id"])
    entry["permission_overwrites"] = None  # Unknown, unlike [] which means none are set.
    return entry


def _thread_entry(thread: dict[str, Any], channels: dict[str, dict[str, Any]]) -> dict[str, Any]:
    parent = channels.get(thread.get("parent_id") or "", {})
    details = thread.get("thread_metadata") or {}
    tag_names = {tag["id"]: tag["name"] for tag in parent.get("available_tags") or []}
    return {
        "id": thread["id"],
        "name": thread["name"],
        "type": _channel_type(thread["type"]),
        "parent_id": thread.get("parent_id"),
        "parent_name": parent.get("name"),
        "owner_id": thread.get("owner_id"),
        "created_at": _created_at(thread["id"]),
        "locked": details.get("locked", False),
        "auto_archive_minutes": details.get("auto_archive_duration"),
        "slowmode_seconds": thread.get("rate_limit_per_user", 0),
        "message_count": thread.get("message_count"),
        "tags": [tag_names.get(tag_id, tag_id) for tag_id in thread.get("applied_tags") or []],
        "flags": _bit_names(thread.get("flags") or 0, CHANNEL_FLAG_NAMES, "unknown_flag_bit"),
    }


def _server_entry(
    guild: dict[str, Any], member_count: int | None, channel_names: dict[str, str]
) -> dict[str, Any]:
    def channel(field: str) -> dict[str, Any] | None:
        channel_id = guild.get(field)
        return {"id": channel_id, "name": channel_names.get(channel_id)} if channel_id else None

    guild_id = guild["id"]
    return {
        "id": guild_id,
        "name": guild["name"],
        "owner_id": guild["owner_id"],
        "member_count": member_count,
        "description": guild.get("description"),
        "created_at": _created_at(guild_id),
        "icon_url": _image("icons", guild_id, guild.get("icon")),
        "banner_url": _image("banners", guild_id, guild.get("banner")),
        "invite_background_url": _image("splashes", guild_id, guild.get("splash")),
        "discovery_image_url": _image("discovery-splashes", guild_id, guild.get("discovery_splash")),
        "vanity_url_code": guild.get("vanity_url_code"),
        "boost_level": guild.get("premium_tier"),
        "boost_count": guild.get("premium_subscription_count"),
        "locale": guild.get("preferred_locale"),
        "features": sorted(guild.get("features") or []),
        "verification_level": _choice(discord.VerificationLevel, guild.get("verification_level")),
        "default_notifications": _choice(
            discord.NotificationLevel, guild.get("default_message_notifications")
        ),
        "content_filter": _choice(discord.ContentFilter, guild.get("explicit_content_filter")),
        "age_restriction": _choice(discord.NSFWLevel, guild.get("nsfw_level")),
        "moderators_need_2fa": bool(guild.get("mfa_level")),
        "afk_channel": channel("afk_channel_id"),
        "afk_timeout_seconds": guild.get("afk_timeout"),
        "system_channel": channel("system_channel_id"),
        "system_messages_turned_off": _bit_names(
            guild.get("system_channel_flags") or 0, SYSTEM_MESSAGE_NAMES, "unknown_flag_bit"
        ),
        "rules_channel": channel("rules_channel_id"),
        "community_updates_channel": channel("public_updates_channel_id"),
        "safety_alerts_channel": channel("safety_alerts_channel_id"),
        "widget_enabled": guild.get("widget_enabled"),
        "widget_channel": channel("widget_channel_id"),
        "max_members": guild.get("max_members"),
        "max_video_channel_users": guild.get("max_video_channel_users"),
        "max_stage_video_channel_users": guild.get("max_stage_video_channel_users"),
    }


# --- The whole document -----------------------------------------------------

def build_server_dump(
    *,
    guild: dict[str, Any],
    channels: list[dict[str, Any]],
    threads: list[dict[str, Any]] | None = None,
    role_member_counts: dict[str, int] | None = None,
    hidden: Iterable[discord.abc.GuildChannel] = (),
    member_count: int | None = None,
    member_name: Callable[[str], str | None] = lambda _member_id: None,
    assets: dict[str, list[dict[str, Any]]] | None = None,
    fetched_by: dict[str, str] | None = None,
    missing: Iterable[str] = (),
) -> dict[str, Any]:
    """Turn raw Discord payloads into the export. Pure, so it can be tested."""
    # Highest role first, as in Server Settings. Ties break on the older role.
    roles = sorted(
        guild["roles"], key=lambda r: (r["id"] == guild["id"], -r["position"], int(r["id"]))
    )
    role_order = {role["id"]: (index, role["name"]) for index, role in enumerate(roles)}
    by_id = {channel["id"]: channel for channel in channels}
    category_type = discord.ChannelType.category.value
    categories = {c["id"]: c for c in channels if c["type"] == category_type}

    category_entries = [
        _channel_entry(c, categories, role_order, member_name) for c in categories.values()
    ]
    channel_entries = [
        _channel_entry(c, categories, role_order, member_name)
        for c in channels if c["type"] != category_type
    ]
    hidden = list(hidden)
    for channel in hidden:
        is_category = channel.type is discord.ChannelType.category
        (category_entries if is_category else channel_entries).append(
            _hidden_entry(channel, categories)
        )

    # The order Discord's sidebar uses: channels outside any category first, then
    # category by category with voice and stage channels below the rest.
    category_entries.sort(key=lambda c: (c["position"] or 0, int(c["id"])))
    category_order = {entry["id"]: index for index, entry in enumerate(category_entries)}
    channel_entries.sort(key=lambda c: (
        category_order.get(c["category_id"], -1),
        c["type"] in ("voice", "stage_voice"),
        c["position"] or 0,
        int(c["id"]),
    ))
    thread_entries = sorted(
        (_thread_entry(thread, by_id) for thread in threads or []),
        key=lambda t: (t["parent_name"] or "", int(t["id"])),
    )

    assets = assets or {}
    missing = list(missing)
    if hidden:
        missing.insert(0, f"names and permissions of {len(hidden)} channel(s) the bot cannot view")
    return {
        "fetched_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fetched_by": fetched_by,
        "complete": not missing,
        "missing": missing,
        "server": _server_entry(guild, member_count, {c["id"]: c["name"] for c in channels}),
        "counts": {
            "categories": len(category_entries),
            "channels": len(channel_entries),
            "channels_by_type": dict(Counter(c["type"] for c in channel_entries).most_common()),
            "channels_hidden_from_bot": len(hidden),
            "threads": len(thread_entries),
            "roles": len(roles),
            **{name: len(items) for name, items in assets.items()},
        },
        "how_to_read": HOW_TO_READ,
        "all_permission_names": [PERMISSION_NAMES[bit] for bit in sorted(PERMISSION_NAMES)],
        "categories": category_entries,
        "channels": channel_entries,
        "threads": thread_entries,
        "roles": [
            _role_entry(role, guild["id"], role_member_counts, member_count) for role in roles
        ],
        **assets,
    }


def _assets(guild: discord.Guild) -> dict[str, list[dict[str, Any]]]:
    return {
        "emojis": [
            {
                "id": str(emoji.id),
                "name": emoji.name,
                "animated": emoji.animated,
                "available": emoji.available,
                "limited_to_role_ids": [str(role.id) for role in emoji.roles],
                "url": str(emoji.url),
            }
            for emoji in guild.emojis
        ],
        "stickers": [
            {
                "id": str(sticker.id),
                "name": sticker.name,
                "description": sticker.description,
                "emoji": sticker.emoji,
                "available": sticker.available,
                "url": sticker.url,
            }
            for sticker in guild.stickers
        ],
        "soundboard_sounds": [
            {
                "id": str(sound.id),
                "name": sound.name,
                "emoji": str(sound.emoji) if sound.emoji else None,
                "volume": sound.volume,
                "available": sound.available,
                "url": sound.url,
            }
            for sound in guild.soundboard_sounds
        ],
    }


async def collect_server_dump(
    client: discord.Client, guild: discord.Guild, fetched_by: discord.abc.User
) -> tuple[dict[str, Any], list[discord.abc.GuildChannel]]:
    """Read the server from Discord. Returns the export and any hidden channels.

    Since November 2026 Discord's channel list silently leaves out every channel
    the bot cannot view, so on its own it looks complete when it is not. The
    gateway still announces those channels by id, which is how they are caught.
    """
    http = client.http
    known = list(guild.channels)
    raw_guild = await http.get_guild(guild.id)
    raw_channels = await http.get_all_guild_channels(guild.id)
    returned = {int(channel["id"]) for channel in raw_channels}
    # Still in the cache afterwards, so not simply deleted while this was running.
    hidden = [c for c in known if c.id not in returned and guild.get_channel(c.id) is not None]

    missing: list[str] = []

    async def optional(request: Awaitable[Any], what: str) -> Any:
        try:
            return await request
        except discord.HTTPException as exc:
            log.warning("/fetch could not read the %s: %s", what, exc)
            missing.append(what)
            return None

    threads = await optional(http.get_active_threads(guild.id), "open threads and forum posts")
    counts = await optional(http.get_role_member_counts(guild.id), "number of members in each role")

    names: dict[str, str | None] = {}
    for channel in raw_channels:
        for overwrite in channel.get("permission_overwrites") or []:
            member_id = overwrite["id"]
            if int(overwrite["type"]) == 0 or member_id in names:
                continue
            member = guild.get_member(int(member_id))
            if member is None:
                try:
                    member = await guild.fetch_member(int(member_id))
                except discord.NotFound:
                    pass  # Left the server. Discord keeps the setting, so it is listed by id.
                except discord.HTTPException as exc:
                    log.warning("/fetch could not look up member %s: %s", member_id, exc)
                    if "names of some members" not in missing:
                        missing.append("names of some members")
            names[member_id] = member.name if member else None

    dump = build_server_dump(
        guild=raw_guild,
        channels=raw_channels,
        threads=(threads or {}).get("threads"),
        role_member_counts=counts,
        hidden=hidden,
        member_count=guild.member_count,
        member_name=names.get,
        assets=_assets(guild),
        fetched_by={"id": str(fetched_by.id), "name": fetched_by.name},
        missing=missing,
    )
    return dump, hidden


def render_json(value: Any, depth: int = 0) -> str:
    """Indented JSON that keeps a list of plain values, like permissions, on one line."""
    inner, outer = "  " * (depth + 1), "  " * depth
    if isinstance(value, dict) and value:
        rows = (
            f"{inner}{json.dumps(key, ensure_ascii=False)}: {render_json(item, depth + 1)}"
            for key, item in value.items()
        )
        return "{\n" + ",\n".join(rows) + f"\n{outer}}}"
    if isinstance(value, list) and any(isinstance(item, (dict, list)) for item in value):
        rows = (f"{inner}{render_json(item, depth + 1)}" for item in value)
        return "[\n" + ",\n".join(rows) + f"\n{outer}]"
    return json.dumps(value, ensure_ascii=False)


def dump_filename(dump: dict[str, Any]) -> str:
    """For example debate_1576130292861894809_2026-12-30_0326.json (UTC)."""
    server = dump["server"]
    slug = re.sub(r"[^a-z0-9]+", "-", server["name"].lower()).strip("-") or "server"
    when = datetime.fromisoformat(dump["fetched_at_utc"])
    return f"{slug}_{server['id']}_{when:%Y-%m-%d_%H%M}.json"
