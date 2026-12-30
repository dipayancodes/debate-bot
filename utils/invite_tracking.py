"""Working out which invite somebody used, from how often each one was used.

Discord never says which invite a member joined with. It only publishes a use
count for each invite, so the answer comes from comparing the counts from
before and after the join. That comparison is certain when one invite's count
went up, and genuinely ambiguous when two went up at the same moment. An
ambiguous join is reported as unsure, with the possibilities, never as a guess.

No Discord calls are made here, so every case can be tested directly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

VANITY_CODE = "__vanity__"


@dataclass(frozen=True, slots=True)
class Attribution:
    """``source`` is "invite", "vanity", "unsure" or "unknown"."""

    source: str
    invite: dict[str, Any] | None = None
    candidates: tuple[dict[str, Any], ...] = ()


def used_invites(
    before: dict[str, dict[str, Any]],
    after: dict[str, dict[str, Any]],
    *,
    now: float,
) -> dict[str, tuple[dict[str, Any], int]]:
    """Invites whose count went up, with how many times each was used."""
    used: dict[str, tuple[dict[str, Any], int]] = {}
    for code, entry in after.items():
        previous = before.get(code)
        gained = int(entry["uses"]) - (int(previous["uses"]) if previous else 0)
        if gained > 0:
            used[code] = (entry, gained)
    for code, entry in before.items():
        if code in after or code == VANITY_CODE:
            continue
        # Discord removes an invite the moment its last use is spent, so one
        # that disappeared with uses left to give was probably just used. One
        # that ran out of time, or had no limit, was removed for that reason.
        limit = int(entry.get("max_uses") or 0)
        expired = entry.get("expires_at") is not None and float(entry["expires_at"]) <= now
        if limit and limit - int(entry["uses"]) == 1 and not expired:
            used[code] = (entry, 1)
    return used


def attribute(joiners: int, used: dict[str, tuple[dict[str, Any], int]]) -> Attribution:
    """Decide how a group of people who joined together got in."""
    if not used:
        return Attribution("unknown")
    if len(used) > 1:
        return Attribution("unsure", candidates=tuple(entry for entry, _ in used.values()))
    entry, times = next(iter(used.values()))
    if times < joiners:
        # Fewer uses than people: some of them came in another way, and
        # nothing says which.
        return Attribution("unsure", candidates=(entry,))
    if entry["code"] == VANITY_CODE:
        return Attribution("vanity", invite=entry)
    return Attribution("invite", invite=entry)


def combine(
    first: dict[str, tuple[dict[str, Any], int]], second: dict[str, tuple[dict[str, Any], int]]
) -> dict[str, tuple[dict[str, Any], int]]:
    """Add two sets of uses together."""
    result = dict(first)
    for code, (entry, times) in second.items():
        result[code] = (entry, times + (result[code][1] if code in result else 0))
    return result


def left_over(
    joiners: int, used: dict[str, tuple[dict[str, Any], int]], available: int
) -> tuple[dict[str, tuple[dict[str, Any], int]], int]:
    """Uses that belong to somebody whose join has not reached the bot yet.

    Discord can count a use a moment before it announces the member, so two
    uses with one new member means another is on the way. Returns the invites
    that person may have used, and how many people are still expected.
    """
    remaining = available - joiners
    if remaining <= 0:
        return {}, 0
    if len(used) == 1:
        code, (entry, _times) = next(iter(used.items()))
        return {code: (entry, remaining)}, remaining
    return dict(used), remaining


def describe_source(row: dict[str, Any] | None) -> str:
    """How a recorded member got in, in one line of plain English."""
    if row is None:
        return "not known (they joined before tracking started)"
    source = row.get("source")
    who = f"<@{row['inviter_id']}>" if row.get("inviter_id") else None
    if source == "invite":
        return f"{who or 'an invite without an owner'} with `{row.get('invite_code')}`"
    if source == "vanity":
        return "nobody: they used the server's own link"
    if source == "bot":
        return f"added by {who}" if who else "added to the server by an admin"
    if source == "unsure":
        options = [
            (f"<@{item['inviter_id']}>" if item.get("inviter_id") else "unknown") + f" (`{item['code']}`)"
            for item in json.loads(row.get("candidates_json") or "[]")
        ]
        if len(options) == 1:
            return f"not sure: maybe {options[0]}, but more people joined than used it"
        return f"not sure: people joined at the same moment, so it is one of {', '.join(options)}"
    return "not known: no invite's count went up when they joined"
