"""Configuration-driven progression rank definitions and role resolution."""

from __future__ import annotations

from typing import Any

import discord


PROGRESSION_RANKS: tuple[tuple[str, int, str], ...] = (
    ("Newcomer", 0, "newcomer_role_id"),
    ("Debater", 10_000, "debater_role_id"),
    ("Advocate", 20_000, "advocate_role_id"),
    ("Orator", 30_000, "orator_role_id"),
    ("Rhetorician", 40_000, "rhetorician_role_id"),
    ("Strategist", 50_000, "strategist_role_id"),
    ("Veteran", 60_000, "veteran_role_id"),
    ("Grandmaster", 70_000, "grandmaster_role_id"),
)


def apply_threshold_overrides(thresholds: tuple[int, ...]) -> None:
    """Rebuild the rank ladder from configured thresholds (called once at startup).

    Rank names and role-config attributes are fixed; only the message counts are
    configurable, so the tuple length must match.
    """
    global PROGRESSION_RANKS
    if not thresholds or len(thresholds) != len(PROGRESSION_RANKS):
        return
    PROGRESSION_RANKS = tuple(
        (name, int(threshold), attr)
        for (name, _old, attr), threshold in zip(PROGRESSION_RANKS, thresholds)
    )


def rank_index_for_count(message_count: int) -> int:
    index = 0
    for pos, (_, threshold, _) in enumerate(PROGRESSION_RANKS):
        if message_count >= threshold:
            index = pos
        else:
            break
    return index


def rank_progress(message_count: int) -> tuple[str, int, int | None, float]:
    index = rank_index_for_count(message_count)
    name, threshold, _ = PROGRESSION_RANKS[index]
    if index == len(PROGRESSION_RANKS) - 1:
        return name, message_count - threshold, None, 1.0
    next_threshold = PROGRESSION_RANKS[index + 1][1]
    in_tier = max(0, message_count - threshold)
    span = next_threshold - threshold
    return name, in_tier, next_threshold - threshold, min(1.0, in_tier / span)


def progression_roles(guild: discord.Guild, config: Any) -> list[discord.Role]:
    roles: list[discord.Role] = []
    seen: set[int] = set()
    for name, _threshold, attr in PROGRESSION_RANKS:
        role_id = getattr(config, attr, None)
        role = guild.get_role(role_id) if role_id else None
        role = role or discord.utils.get(guild.roles, name=name)
        if role is not None and role.id not in seen:
            roles.append(role)
            seen.add(role.id)
    return roles


def progression_role(guild: discord.Guild, config: Any, index: int) -> discord.Role | None:
    name, _threshold, attr = PROGRESSION_RANKS[index]
    role_id = getattr(config, attr, None)
    role = guild.get_role(role_id) if role_id else None
    return role or discord.utils.get(guild.roles, name=name)
