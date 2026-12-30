"""Persistent role-based mutes with one-edit role removal and restoration."""

from __future__ import annotations

import time
from typing import Any

import discord

from utils.resolvers import strip_channel_prefix


MUTE_DURATION_SECONDS = 24 * 60 * 60


class RoleMuteError(RuntimeError):
    """A role-based mute or unmute could not be completed."""

    def __init__(self, message: str, *, muted_assigned: bool = False) -> None:
        super().__init__(message)
        self.muted_assigned = muted_assigned


def get_muted_role(guild: discord.Guild, config: Any | None = None) -> discord.Role | None:
    role_id = getattr(config, "muted_role_id", None) if config is not None else None
    role = guild.get_role(role_id) if role_id else None
    return role or discord.utils.get(guild.roles, name="Muted")


def find_muted_category(guild: discord.Guild, config: Any | None = None) -> discord.CategoryChannel | None:
    """The category that holds the muted members' own channels."""
    category_id = getattr(config, "muted_category_id", None) if config is not None else None
    category = guild.get_channel(category_id) if category_id else None
    if isinstance(category, discord.CategoryChannel):
        return category
    return next((c for c in guild.categories if strip_channel_prefix(c.name) == "muted"), None)


async def apply_role_mute(
    db,
    guild: discord.Guild,
    member: discord.Member,
    *,
    reason: str,
    shown_reason: str = "",
    config: Any | None = None,
    issuer_id: int | None = None,
) -> bool:
    """Persist assignable roles, then replace the member's roles in one API edit.

    ``reason`` goes to the server's audit log. ``shown_reason`` is what the
    member reads in their own channel, so it must not name the moderator.
    """
    muted_role = get_muted_role(guild, config)
    if member.bot or member.id == guild.owner_id:
        raise RoleMuteError("Bots and the server owner cannot be muted.")
    if muted_role is None:
        raise RoleMuteError("The Muted role was not found; no mute was applied.")
    bot_member = guild.me
    if bot_member is None:
        raise RoleMuteError("I cannot access my server role hierarchy.")
    if muted_role >= bot_member.top_role:
        raise RoleMuteError("The Muted role must be below the bot's highest role.")
    if member.top_role >= bot_member.top_role:
        raise RoleMuteError("The member's highest role is at or above the bot's highest role.")

    active_snapshot = await db.get_muted_member_roles(guild.id, member.id)
    if muted_role in member.roles and active_snapshot is not None:
        return False

    saved_roles = [
        role.id
        for role in member.roles
        if not role.is_default()
        and role.id != muted_role.id
        and not role.managed
        and role < bot_member.top_role
    ]
    inserted = await db.save_muted_member_roles(
        guild.id,
        member.id,
        saved_roles,
        expires_at=time.time() + MUTE_DURATION_SECONDS,
        reason=reason,
        shown_reason=shown_reason,
        issuer_id=issuer_id,
    )
    if not inserted:
        # An active snapshot must never be replaced by a second mute attempt.
        if muted_role in member.roles:
            return False
        raise RoleMuteError("A previous role snapshot is still active; no new mute was applied.")

    kept_roles = [
        role
        for role in member.roles
        if role.is_default() or role.managed or role >= bot_member.top_role
    ]
    target_roles = list({role.id: role for role in (*kept_roles, muted_role)}.values())
    try:
        await member.edit(roles=target_roles, reason=reason[:500])
    except discord.HTTPException as exc:
        await db.clear_muted_member_roles(guild.id, member.id)
        raise RoleMuteError(f"Discord could not apply the Muted role: {exc}") from exc
    return True


async def reapply_role_mute(
    db,
    guild: discord.Guild,
    member: discord.Member,
    *,
    config: Any | None = None,
) -> bool:
    """Reapply an active mute after a member rejoins without changing its timer."""
    if await db.get_muted_member_roles(guild.id, member.id) is None:
        return False
    muted_role = get_muted_role(guild, config)
    if muted_role is None:
        raise RoleMuteError("The Muted role is missing; the saved mute remains active.")
    if guild.me is None or muted_role >= guild.me.top_role:
        raise RoleMuteError("The Muted role is above the bot; the saved mute remains active.")
    if muted_role in member.roles:
        return False
    if member.top_role >= guild.me.top_role:
        raise RoleMuteError("The member's highest role is at or above the bot's highest role.")
    kept_roles = [
        role for role in member.roles
        if role.is_default() or role.managed or role >= guild.me.top_role
    ]
    target_roles = list({role.id: role for role in (*kept_roles, muted_role)}.values())
    try:
        await member.edit(roles=target_roles, reason="Reapplying an active role mute after rejoin")
    except discord.HTTPException as exc:
        raise RoleMuteError(f"Could not reapply the Muted role: {exc}") from exc
    return True


async def restore_role_mute(
    db,
    guild: discord.Guild,
    member: discord.Member,
    *,
    reason: str,
    config: Any | None = None,
    earned_progression_role: discord.Role | None = None,
) -> tuple[bool, list[str]]:
    """Remove Muted and restore available saved roles in one member.edit call."""
    muted_role = get_muted_role(guild, config)
    if muted_role is None:
        raise RoleMuteError("The Muted role was not found.")
    if guild.me is None:
        raise RoleMuteError("I cannot access my member role hierarchy.")

    saved_ids = await db.get_muted_member_roles(guild.id, member.id)
    skipped: list[str] = []
    restored: list[discord.Role] = []
    role_ids = saved_ids if saved_ids is not None else [role.id for role in member.roles]
    for role_id in role_ids:
        role = guild.get_role(role_id)
        if role is None or role.is_default() or role.id == muted_role.id or role.managed:
            continue
        if role >= guild.me.top_role:
            skipped.append(role.name)
            continue
        restored.append(role)

    # Preserve managed/unmanageable roles currently on the member, while stripping Muted.
    kept_unmanageable = [
        role
        for role in member.roles
        if role.id != muted_role.id and (role.managed or role >= guild.me.top_role)
    ]
    available = {role.id: role for role in (*kept_unmanageable, *restored)}
    if earned_progression_role is not None and earned_progression_role < guild.me.top_role:
        available[earned_progression_role.id] = earned_progression_role
    try:
        await member.edit(roles=list(available.values()), reason=reason[:500])
    except discord.HTTPException as exc:
        raise RoleMuteError(f"Discord could not restore the member's roles: {exc}") from exc

    await db.clear_muted_member_roles(guild.id, member.id)
    await db.end_mute_strikes(guild.id, member.id)
    await db.clear_warnings(guild.id, member.id, active_only=True)
    await db.end_active_mutes(guild.id, member.id)
    return saved_ids is not None, skipped
