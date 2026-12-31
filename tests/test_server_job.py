"""Tests for the job /automate runs: who ends up able to do what.

Permissions are worked out the way Discord does it, on an invented server
where moderators hold Manage Messages and Manage Threads everywhere. That is
what makes a log channel or a private application leak by accident.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import discord
import pytest

from automations import JOBS, find_job, newest_job
from automations.logs_and_home_turf import ALL_STAFF, JUDGES, MODERATORS, SUBJECT_OF_HOST, build
from cogs.home_turf import QUESTIONS, panel
from utils.automation import CreateChannel, EditChannel, Overwrites, bits, read_overwrites
from utils.registry import ENGLISH_HELP, HOST_APPLICATIONS, INVITE_LOGS, LOGS_CATEGORY

GUILD, BOT = 1, 2
ADMINS = {"owner", "co-owner", "administrator"}
ROLES = {key: 100 + i for i, key in enumerate(
    [*ALL_STAFF, "team-captain", "participant", "guest-speaker", "muted", "debate-cooldown", "restricted-access",
     "room-hosts-heading"]
)}
CATEGORIES = {key: 300 + i for i, key in enumerate(
    ["support", "structured-debates", "voice-channels", "stage-channels", "tournaments", "english-learning",
     "staffs", "home-turf"]
)}
HOSTS = {name: 500 + i for i, name in enumerate(SUBJECT_OF_HOST)}
ROOMS = {600 + i: role for i, role in enumerate(HOSTS.values())}
EVERYONE = bits(
    "view_channel send_messages send_messages_in_threads read_message_history connect speak add_reactions stream"
)
MODERATING = bits("manage_messages manage_threads mute_members move_members")
SERVER_WIDE = {
    **{key: MODERATING for key in ("moderator", "trial-moderator", "topic-moderator", "head-judge", "judge",
                                   "tournament-director", "chief-adjudicator")},
    **{key: MODERATING | bits("manage_channels") for key in ("senior-moderator", "head-moderator", "community-manager")},
    **{key: bits("manage_threads") for key in ("support-team", "event-staff")},
}


def _config() -> Any:
    rooms = tuple(ROOMS.items())
    return SimpleNamespace(
        role_ids=ROLES, category_ids=CATEGORIES, home_turf_rooms=ROOMS, home_turf_subject_rooms=rooms[:15],
        home_turf_viewpoint_rooms=rooms[15:], host_applications_channel_id=700, invite_log_channel_id=701,
        moderation_log_channel_id=702, mod_actions_log_channel_id=703, warning_log_channel_id=704,
        mute_log_channel_id=705, language_mod_log_channel_id=706, ai_review_log_channel_id=707,
        bot_log_channel_id=708,
        channel_ids={"quick-takes": 709, "change-my-mind": 710, "devils-advocate": 711, "create-ticket": 712},
    )


def _guild() -> Any:
    names = {number: SimpleNamespace(name=name) for name, number in HOSTS.items()}
    return SimpleNamespace(id=GUILD, me=SimpleNamespace(id=BOT), get_role=names.get)


STEPS = build(_config(), _guild())
CREATED = {step.key: step for step in STEPS if isinstance(step, CreateChannel)}
EDITED = {step.channel_id: step for step in STEPS if isinstance(step, EditChannel)}


def _can(key: str | None, overwrites: Overwrites, *, role_id: int | None = None) -> discord.Permissions:
    """What somebody with one role can do in a channel, by Discord's rules."""
    if key in ADMINS:
        return discord.Permissions.all()
    role_id = role_id if role_id is not None else ROLES.get(key or "")
    base = EVERYONE | SERVER_WIDE.get(key or "", 0)
    for target in (GUILD, role_id):
        if target in overwrites:
            base = base & ~overwrites[target].deny | overwrites[target].allow
    return discord.Permissions(base)


def _logs() -> dict[str, Overwrites]:
    existing = {
        f"{step.channel_id}": step.overwrites({})
        for step in EDITED.values() if step.category == LOGS_CATEGORY and step.overwrites is not None
    }
    new = {key: step.overwrites for key, step in CREATED.items() if step.category == LOGS_CATEGORY}
    return {**existing, **new}


def test_the_job_is_the_size_that_was_agreed() -> None:
    assert len(CREATED) == 29 and len(_logs()) == 20
    assert sum(step.section == "New channels" for step in CREATED.values()) == 16
    assert sum(step.section == "Home Turf" for step in STEPS) == 27
    assert len({step.name for step in CREATED.values()}) == 29


def test_every_log_is_read_only_and_moderators_cannot_erase_entries() -> None:
    admin_only = {"security-alerts", "role-logs", "channel-logs", "server-logs", "command-logs", "bot-errors", "automate-logs"}
    for name, overwrites in _logs().items():
        readers = {key for key in ALL_STAFF if _can(key, overwrites).view_channel}
        expected = set(ADMINS) if name in admin_only else ADMINS | set(MODERATORS)
        if name == "debate-logs":
            expected |= set(JUDGES)
        assert readers == expected, name
        assert not _can(None, overwrites).view_channel, name
        for key in readers - ADMINS:
            can = _can(key, overwrites)
            assert not (can.send_messages or can.manage_messages or can.manage_channels or can.manage_threads), (name, key)
            assert not (can.send_messages_in_threads or can.create_public_threads), (name, key)
        assert discord.Permissions(overwrites[BOT].allow).send_messages, name


def test_only_reviewers_can_open_private_applications() -> None:
    step = EDITED[700]
    assert step.overwrites is not None
    overwrites = step.overwrites({ROLES["coach"]: step.overwrites({})[BOT]})  # old entries must not survive
    can_open = {key for key in ALL_STAFF if _can(key, overwrites).manage_threads}
    assert can_open == ADMINS | {"community-manager", "head-moderator"}
    member = _can(None, overwrites)
    assert member.view_channel and member.send_messages_in_threads
    assert not member.send_messages and not member.create_private_threads


def test_a_host_has_powers_in_their_own_room_only() -> None:
    powers = ("mute_members", "move_members", "manage_messages", "set_voice_channel_status")
    wrong_host = next(iter(HOSTS.values()))
    for room_id, own_role in ROOMS.items():
        step = EDITED[room_id]
        assert step.overwrites is not None and step.name in SUBJECT_OF_HOST.values()
        before = read_overwrites({"permission_overwrites": [
            {"id": str(wrong_host), "type": 0, "allow": str(bits("set_voice_channel_status")), "deny": "0"},
            {"id": str(ROLES["muted"]), "type": 0, "allow": "0", "deny": str(bits("view_channel"))},
        ]})
        after = step.overwrites(before)
        for role_id in HOSTS.values():
            can = _can(None, after, role_id=role_id)
            assert all(getattr(can, power) for power in powers) == (role_id == own_role)
            assert any(getattr(can, power) for power in powers) == (role_id == own_role)
        assert not _can("muted", after).view_channel


def test_match_rooms_are_for_listening_and_the_green_room_is_not_open() -> None:
    match_room = CREATED["match-room-1"].overwrites
    assert _can(None, match_room).connect and not _can(None, match_room).speak
    for key in ("participant", "team-captain", "judge", "moderator", "timekeeper"):
        assert _can(key, match_room).speak, key
    green = CREATED["green-room"].overwrites
    assert _can(None, green).view_channel and not _can(None, green).connect
    for key in (*ALL_STAFF, "participant", "team-captain", "guest-speaker"):
        assert _can(key, green).connect, key


def test_muted_members_get_into_nothing_new() -> None:
    for step in CREATED.values():
        assert not _can("muted", step.overwrites).view_channel, step.name


def test_everything_fits_discords_limits() -> None:
    assert len(newest_job().id) <= 80
    for step in CREATED.values():
        assert len(step.name) <= 100 and len(step.topic or "") <= 1024
        if step.kind in ("text", "announcement", "forum"):
            # Discord would rewrite anything else, and the rename would never look finished.
            assert step.name == step.name.lower().replace(" ", "-")
    for question, hint in QUESTIONS:
        assert len(question) <= 45 and len(hint) <= 100
    assert len(QUESTIONS) == 5
    names = {room: SUBJECT_OF_HOST[host] for (room, _), host in zip(ROOMS.items(), HOSTS)}
    assert all(len(f"Host {name.split('┊')[1]}") <= 45 for name in names.values())


@pytest.mark.asyncio
async def test_the_panels_have_one_button_per_room() -> None:
    names = {room: SUBJECT_OF_HOST[host] for (room, _), host in zip(ROOMS.items(), HOSTS)}
    bot = SimpleNamespace(config=_config())
    sizes = []
    for kind in ("subjects", "viewpoints"):
        embed, view = panel(bot, kind, names)  # type: ignore[arg-type]
        buttons = [item.item for item in view.children]
        sizes.append(len(buttons))
        assert all(button.emoji and "┊" not in button.label for button in buttons)
        assert len(embed) <= 6000
    assert sizes == [15, 10]


def test_every_log_the_code_writes_to_is_created_by_the_job() -> None:
    """A typo in a log's key would lose its entries without any error."""
    known = set(CREATED) | {step.register_as for step in EDITED.values() if step.register_as}
    used: set[str] = set()
    root = Path(__file__).resolve().parent.parent
    for path in ("cogs/server_logs.py", "cogs/tickets.py", "cogs/invites.py", "cogs/automate.py", "utils/log_hub.py"):
        text = (root / path).read_text(encoding="utf-8")
        used |= set(re.findall(r'"((?:[a-z]+-)+(?:logs|alerts|errors))"', text))
    assert {"message-logs", "voice-logs", "security-alerts", "bot-errors", "ticket-logs"} <= used
    assert used <= known
    assert {LOGS_CATEGORY, INVITE_LOGS, ENGLISH_HELP, HOST_APPLICATIONS} <= known


def test_jobs_can_be_found_again_for_undo() -> None:
    assert find_job(newest_job().id) is newest_job()
    assert find_job("never-existed") is None
    # A run in #automate-logs names its job, so a job that was used has to stay.
    assert find_job("2026-12-logs-and-home-turf") is not None
    assert len({job.id for job in JOBS}) == len(JOBS)
