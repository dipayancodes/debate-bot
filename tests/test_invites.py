"""Tests for working out who invited whom.

A wrong answer is worse than none here: staff act on it. So the cases that
matter most are the ones where the honest answer is "not sure".
"""

from __future__ import annotations

import json
from typing import Any

from utils.invite_tracking import VANITY_CODE, attribute, combine, describe_source, left_over, used_invites

NOW = 1_000_000.0


def _invite(code: str, uses: int, inviter: int | None = 7, max_uses: int = 0, expires_at: float | None = None) -> dict[str, Any]:
    return {
        "code": code, "uses": uses, "max_uses": max_uses, "inviter_id": inviter, "inviter_name": "x",
        "channel_id": 1, "expires_at": expires_at,
    }


def _by_code(*rows: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["code"]: row for row in rows}


def _used(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, tuple[dict[str, Any], int]]:
    return used_invites(_by_code(*before), _by_code(*after), now=NOW)


def test_one_invite_went_up() -> None:
    used = _used([_invite("a", 3), _invite("b", 1)], [_invite("a", 4), _invite("b", 1)])
    result = attribute(1, used)
    assert result.source == "invite" and result.invite and result.invite["code"] == "a"


def test_two_people_with_the_same_invite_are_both_certain() -> None:
    assert attribute(2, _used([_invite("a", 3)], [_invite("a", 5)])).source == "invite"


def test_two_invites_at_the_same_moment_is_not_a_guess() -> None:
    result = attribute(2, _used([_invite("a", 3), _invite("b", 1)], [_invite("a", 4), _invite("b", 2)]))
    assert result.source == "unsure" and {item["code"] for item in result.candidates} == {"a", "b"}


def test_more_people_than_uses_is_unsure() -> None:
    assert attribute(2, _used([_invite("a", 3)], [_invite("a", 4)])).source == "unsure"


def test_no_count_moved() -> None:
    assert attribute(1, _used([_invite("a", 3)], [_invite("a", 3)])).source == "unknown"


def test_a_one_use_invite_disappears_when_used() -> None:
    result = attribute(1, _used([_invite("once", 0, max_uses=1)], []))
    assert result.source == "invite" and result.invite and result.invite["code"] == "once"


def test_an_invite_that_vanished_for_another_reason_is_not_blamed() -> None:
    assert _used([_invite("no-limit", 4)], []) == {}
    assert _used([_invite("plenty-left", 1, max_uses=10)], []) == {}
    assert _used([_invite("ran-out-of-time", 0, max_uses=1, expires_at=NOW - 1)], []) == {}


def test_an_invite_nobody_knew_about_yet_counts() -> None:
    assert attribute(1, _used([], [_invite("fresh", 1)])).source == "invite"


def test_the_servers_own_link_has_no_inviter() -> None:
    assert attribute(1, _used([_invite(VANITY_CODE, 9, None)], [_invite(VANITY_CODE, 10, None)])).source == "vanity"


def test_a_use_counted_early_waits_for_its_member() -> None:
    used = _used([_invite("a", 3)], [_invite("a", 5)])  # two uses, one member announced
    carried, remaining = left_over(1, used, available=2)
    assert remaining == 1 and attribute(1, carried).source == "invite"
    # The next member brings no new use of their own, and nothing is left after them.
    assert left_over(1, combine(carried, {}), available=1) == ({}, 0)


def test_unsure_stays_unsure_for_the_late_member_too() -> None:
    used = _used([_invite("a", 3), _invite("b", 1)], [_invite("a", 4), _invite("b", 2)])
    carried, remaining = left_over(1, used, available=2)
    assert remaining == 1 and attribute(1, carried).source == "unsure"
    assert left_over(1, carried, available=remaining) == ({}, 0)


def test_combining_adds_uses_of_the_same_invite() -> None:
    first, second = {"a": (_invite("a", 4), 1)}, {"a": (_invite("a", 6), 2), "b": (_invite("b", 1), 1)}
    assert {code: times for code, (_, times) in combine(first, second).items()} == {"a": 3, "b": 1}


def test_descriptions_say_what_is_known_and_no_more() -> None:
    assert "before tracking started" in describe_source(None)
    assert describe_source({"source": "invite", "inviter_id": 7, "invite_code": "a"}) == "<@7> with `a`"
    assert describe_source({"source": "unknown"}).startswith("not known")
    unsure = {"source": "unsure", "candidates_json": json.dumps([{"code": "a", "inviter_id": 7}, {"code": "b", "inviter_id": 8}])}
    assert "not sure" in describe_source(unsure) and "<@7> (`a`), <@8> (`b`)" in describe_source(unsure)
