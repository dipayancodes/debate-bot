"""Role-based mute operations with persistent role restoration."""

from __future__ import annotations

import time

import discord

MUTED_ROLE_ID = 1576227359814721547
MUTE_DURATION_SECONDS = 24 * 60 * 60


class RoleMuteError(RuntimeError):
    """A role-based mute or unmute could not be completed."""

    def __init__(self, message: str, *, muted_assigned: bool = False) -> None:
        super().__init__(message)
        self.muted_assigned = muted_assigned


def get_muted_role(guild: discord.Guild) -> discord.Role | None:
    role = guild.get_role(MUTED_ROLE_ID)
    if role is not None:
        return role
    return discord.utils.get(guild.roles, name="Muted")


async def apply_role_mute(
    db,
    guild: discord.Guild,
    member: discord.Member,
    *,
    reason: str,
) -> bool:
    """Save the member's roles, assign Muted, then remove their other removable roles."""
    muted_role = get_muted_role(guild)
    if muted_role is None:
        raise RoleMuteError("The Muted role was not found.")
    if guild.me is None or muted_role >= guild.me.top_role:
        raise RoleMuteError("The Muted role must be below the bot's highest role.")

    if muted_role in member.roles and await db.get_muted_member_roles(guild.id, member.id) is not None:
        await db.set_muted_member_expiry(
            guild.id, member.id, time.time() + MUTE_DURATION_SECONDS
        )
        return False

    roles_to_remove = [
        role
        for role in member.roles
        if not role.is_default() and role.id != muted_role.id and not role.managed
    ]
    unmanageable = [role for role in roles_to_remove if role >= guild.me.top_role]
    if unmanageable:
        names = ", ".join(role.name for role in unmanageable[:5])
        raise RoleMuteError(
            f"I cannot remove these roles because they are at or above my highest role: {names}."
        )

    saved_role_ids = [
        role.id for role in member.roles if not role.is_default() and role.id != muted_role.id
    ]
    inserted_snapshot = await db.save_muted_member_roles(
        guild.id,
        member.id,
        saved_role_ids,
        expires_at=time.time() + MUTE_DURATION_SECONDS,
    )
    muted_assigned = muted_role in member.roles
    try:
        if not muted_assigned:
            await member.add_roles(muted_role, reason=reason)
            muted_assigned = True
        if roles_to_remove:
            await member.remove_roles(*roles_to_remove, reason=reason)
    except discord.HTTPException as exc:
        # Keep the snapshot if Muted was assigned so a later unmute can restore roles.
        if inserted_snapshot and not muted_assigned:
            await db.clear_muted_member_roles(guild.id, member.id)
        raise RoleMuteError(
            f"Discord could not update all of the member's roles: {exc}",
            muted_assigned=muted_assigned,
        ) from exc
    return True


async def restore_role_mute(
    db,
    guild: discord.Guild,
    member: discord.Member,
    *,
    reason: str,
) -> tuple[bool, list[str]]:
    """Remove Muted and restore saved roles that still exist and are assignable."""
    muted_role = get_muted_role(guild)
    if muted_role is None:
        raise RoleMuteError("The Muted role was not found.")
    if guild.me is None:
        raise RoleMuteError("I cannot access my member role hierarchy.")

    saved_ids = await db.get_muted_member_roles(guild.id, member.id)
    restorable: list[discord.Role] = []
    skipped: list[str] = []
    for role_id in saved_ids or []:
        role = guild.get_role(role_id)
        if role is None:
            continue
        if role.is_default() or role.id == muted_role.id or role.managed:
            continue
        if role >= guild.me.top_role:
            skipped.append(role.name)
            continue
        if role not in member.roles:
            restorable.append(role)

    try:
        if restorable:
            await member.add_roles(*restorable, reason=reason)
        if muted_role in member.roles:
            await member.remove_roles(muted_role, reason=reason)
    except discord.HTTPException as exc:
        raise RoleMuteError(f"Discord could not restore the member's roles: {exc}") from exc

    if not skipped:
        await db.clear_muted_member_roles(guild.id, member.id)
    await db.end_active_mutes(guild.id, member.id)
    await db.clear_warnings(guild.id, member.id, active_only=True)
    return saved_ids is not None, skipped
