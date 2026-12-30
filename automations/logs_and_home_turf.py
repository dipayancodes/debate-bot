"""Logs category, sixteen new channels, Home Turf, and Room Host applications.

Everything the owner approved, in the order it happens. Role and channel IDs
come from the settings file. The permission sets copy the ones the server
already uses on neighbouring channels, so a new debate forum behaves like the
debate forums that were already there.
"""

from __future__ import annotations

from typing import Any

import discord

from cogs.guide import PublishGuide
from cogs.home_turf import PostApplicationPanels
from cogs.panels import EditFaqText, EditRulesText
from utils.automation import (
    MEMBER,
    Change,
    CreateChannel,
    EditChannel,
    Job,
    Overwrite,
    Overwrites,
    RenameRole,
    Step,
    adjusting,
    allow_deny,
    bits,
    exactly,
)
from utils.registry import ENGLISH_HELP, HOST_APPLICATIONS, INVITE_LOGS, LOGS_CATEGORY

ADMINS = ("owner", "co-owner", "administrator")
MODERATORS = ("head-moderator", "community-manager", "senior-moderator", "moderator")
LEADERSHIP = (*ADMINS, "head-moderator", "head-judge", "community-manager", "tournament-director")
JUDGES = ("head-judge", "tournament-director", "chief-adjudicator", "judge")
ALL_STAFF = (
    *LEADERSHIP, "senior-moderator", "moderator", "trial-moderator", "topic-moderator",
    "support-team", "event-staff", "chief-adjudicator", "judge", "trial-judge", "coach",
    "mentor", "fact-checker", "timekeeper",
)

# Copied from the server's own channels.
MUTED = allow_deny(
    deny="add_reactions view_channel send_messages speak request_to_speak create_public_threads "
         "create_private_threads send_messages_in_threads"
)
COOLDOWN_TEXT = allow_deny(deny="send_messages create_public_threads send_messages_in_threads")
COOLDOWN_VOICE = allow_deny(deny="speak")
BOT_ACCESS = allow_deny(
    "manage_channels view_channel send_messages manage_messages embed_links attach_files "
    "read_message_history connect speak mute_members move_members manage_threads "
    "create_public_threads create_private_threads send_messages_in_threads",
    kind=MEMBER,
)
ANNOUNCER = allow_deny(
    "view_channel send_messages manage_messages embed_links attach_files mention_everyone "
    "manage_threads send_messages_in_threads"
)
MODERATE = allow_deny("manage_messages manage_threads")
PUBLIC = allow_deny("view_channel read_message_history")
HIDDEN = allow_deny(deny="view_channel")

# Moderators hold Manage Messages across the whole server, so without these
# blocks they could delete the entries about themselves.
READ_ONLY = allow_deny(
    "view_channel read_message_history",
    "send_messages send_messages_in_threads create_public_threads create_private_threads "
    "manage_messages manage_threads manage_channels",
)
HOST_POWERS = bits("set_voice_channel_status mute_members move_members manage_messages")

SUBJECT_OF_HOST = {
    # host role: new room name
    "Political Analyst": "🗳️┊The Ballot Box",
    "Legal Scholar": "🧑‍⚖️┊Objection!",
    "Economist": "📈┊Supply and Demand",
    "Philosopher": "🌊┊The Deep End",
    "Theologian": "🕯️┊Matters of Faith",
    "Scientist": "🧪┊The Lab",
    "AI Researcher": "🤖┊Machine Minds",
    "Environmental Expert": "🌳┊One Planet",
    "Medical Voice": "💊┊Second Opinion",
    "Historian": "⏳┊Time Machine",
    "Educator": "✏️┊Chalk Talk",
    "Diplomat": "🛂┊The Embassy",
    "Sociologist": "🏘️┊Town Square",
    "Sports Analyst": "⏱️┊Extra Time",
    "Media Critic": "🎬┊Director's Cut",
    "Vegan Advocate": "🥕┊Plant Based",
    "Flat Earth Advocate": "🗺️┊Edge of the Map",
    "Feminist Advocate": "🟰┊Equal Ground",
    "Hindu Studies Scholar": "🕉️┊Dharma Dialogue",
    "Christian Studies Scholar": "✝️┊Gospel Corner",
    "Islamic Studies Scholar": "☪️┊The Majlis",
    "Buddhist Studies Scholar": "☸️┊The Middle Way",
    "Jewish Studies Scholar": "✡️┊Torah Table",
    "Atheist Advocate": "⚛️┊Reason Alone",
    "Sikh Studies Scholar": "🪯┊Sikhi Sessions",
}


class _Access:
    """Builds permission lists from role names instead of role numbers."""

    def __init__(self, config: Any, guild: discord.Guild) -> None:
        self._roles: dict[str, int] = config.role_ids
        self._guild = guild

    def list(
        self, everyone: Overwrite, *groups: tuple[tuple[str, ...], Overwrite], muted: Overwrite = MUTED
    ) -> Overwrites:
        """Later groups win when a role is named twice."""
        result: Overwrites = {self._guild.id: everyone}
        for keys, overwrite in groups:
            for key in keys:
                if key in self._roles:
                    result[self._roles[key]] = overwrite
        if "muted" in self._roles:
            result[self._roles["muted"]] = muted
        if self._guild.me is not None:
            result[self._guild.me.id] = BOT_ACCESS
        return result

    def log_channel(self, *readers: tuple[str, ...]) -> Overwrites:
        """Readable by the groups given and the admins. Only the bot can write."""
        return self.list(HIDDEN, *((group, READ_ONLY) for group in (ADMINS, *readers)), muted=HIDDEN)

    def role(self, key: str) -> int | None:
        return self._roles.get(key)


def build(config: Any, guild: discord.Guild) -> list[Step]:
    access = _Access(config, guild)
    return [
        *_logs(config, access),
        *_new_channels(config, access),
        *_unlock_quick_channels(config, guild),
        *_home_turf(config, guild),
        *_applications(config, access),
        EditRulesText("Rules, FAQ and guide"),
        EditFaqText("Rules, FAQ and guide"),
        PublishGuide("Rules, FAQ and guide"),
    ]


# ---------------------------------------------------------------------------
# Logs
# ---------------------------------------------------------------------------


def _logs(config: Any, access: _Access) -> list[Step]:
    section = "Logs"
    moderators = access.log_channel(MODERATORS)
    judges_too = access.log_channel(MODERATORS, JUDGES)
    admins = access.log_channel()
    readers = "Moderators and up can read it."
    admins_only = "Only admins can read it."

    def existing(position: int, channel_id: int | None, topic: str, **extra: Any) -> EditChannel:
        return EditChannel(
            section, channel_id, "moves to Logs, read-only for Moderators and up",
            category=LOGS_CATEGORY, position=position, topic=topic,
            overwrites=exactly(moderators), **extra,
        )

    def new(position: int, name: str, about: str, overwrites: Overwrites, who: str) -> CreateChannel:
        return CreateChannel(
            section, name.split("┊", 1)[1], "text", name, about, overwrites,
            category=LOGS_CATEGORY, position=position,
            topic=f"{about[0].upper()}{about[1:]}. {who}",
        )

    return [
        CreateChannel(
            section, LOGS_CATEGORY, "category", "Logs", "new category, hidden from members", moderators
        ),
        existing(0, config.moderation_log_channel_id, f"General moderation log. {readers}"),
        existing(1, config.mod_actions_log_channel_id, f"Actions moderators take through the bot. {readers}"),
        existing(2, config.warning_log_channel_id, f"Warnings, and messages the bot removed. {readers}"),
        existing(3, config.mute_log_channel_id, f"Mutes, kicks and bans. {readers}"),
        existing(
            4, config.language_mod_log_channel_id,
            f"Messages removed by the English-only rule. {readers}", name="📋┊language-logs",
        ),
        existing(5, config.ai_review_log_channel_id, f"Cases the bot wants a person to decide. {readers}"),
        new(6, "💬┊message-logs", "messages members edit or delete", moderators, readers),
        new(7, "🪪┊member-logs", "name and profile changes, timeouts and boosts", moderators, readers),
        existing(
            8, config.invite_log_channel_id, f"Who joined, who invited them, and who left. {readers}",
            name="📋┊invite-logs", register_as=INVITE_LOGS,
        ),
        new(9, "🔊┊voice-logs", "who joins, leaves and moves between voice channels", moderators, readers),
        new(10, "🎫┊ticket-logs", "tickets opened and closed, with a saved copy", moderators, readers),
        new(
            11, "🎙️┊debate-logs", "debates and tournaments started, finished and scored", judges_too,
            "Moderators and judges can read it.",
        ),
        new(12, "🚨┊security-alerts", "pings the owner about dangerous changes", admins, admins_only),
        new(13, "🎭┊role-logs", "roles given, removed or changed", admins, admins_only),
        new(14, "🧱┊channel-logs", "channels, threads and permissions changed", admins, admins_only),
        new(15, "⚙️┊server-logs", "server settings, emojis, webhooks and events", admins, admins_only),
        new(16, "💻┊command-logs", "who used which bot command", admins, admins_only),
        existing(17, config.bot_log_channel_id, f"Technical messages from the bot. {readers}"),
        new(18, "🐞┊bot-errors", "problems inside the bot", admins, admins_only),
        new(19, "🪄┊automate-logs", "every /automate run, with its Undo button", admins, admins_only),
    ]


# ---------------------------------------------------------------------------
# New channels
# ---------------------------------------------------------------------------


def _new_channels(config: Any, access: _Access) -> list[Step]:
    section = "New channels"
    category = config.category_ids
    cooldown = ("debate-cooldown",)
    helpers = (*LEADERSHIP, "senior-moderator", "moderator")
    debate_mods = (*helpers, "topic-moderator", "chief-adjudicator")

    debate_forum = access.list(PUBLIC, (debate_mods, MODERATE), (cooldown, COOLDOWN_TEXT))
    learning = access.list(PUBLIC, ((*helpers, "coach", "mentor"), MODERATE))
    practice_voice = access.list(
        PUBLIC, ((*LEADERSHIP, "coach", "mentor"), allow_deny("mute_members priority_speaker"))
    )
    run_a_room = allow_deny("view_channel connect speak mute_members move_members priority_speaker")
    take_the_floor = allow_deny("view_channel connect speak")
    officials = (*helpers, "chief-adjudicator", "judge", "timekeeper")
    staff_room = allow_deny("view_channel read_message_history send_messages send_messages_in_threads")

    match_room = access.list(
        allow_deny("view_channel read_message_history connect", "speak"),
        (officials, run_a_room),
        (("participant", "team-captain"), take_the_floor),
        (cooldown, COOLDOWN_VOICE),
    )

    steps: list[Step] = [
        CreateChannel(
            section, "ask-for-help", "text", "🆘┊ask-for-help", "quick questions, for everyone",
            access.list(PUBLIC, ((*helpers, "support-team"), MODERATE)),
            category=category.get("support"),
            topic="Ask anything about the server and anyone can answer. For something private, open a ticket.",
        ),
        CreateChannel(
            section, "debate-schedule", "announcement", "📅┊debate-schedule",
            "upcoming debates; judges and event staff post here",
            access.list(
                allow_deny(
                    "view_channel read_message_history add_reactions", "send_messages create_public_threads"
                ),
                (("topic-moderator",), MODERATE),
                ((*LEADERSHIP, "chief-adjudicator", "judge", "event-staff"), ANNOUNCER),
                (cooldown, COOLDOWN_TEXT),
            ),
            category=category.get("structured-debates"),
            topic="Dates and times of upcoming debates.",
        ),
        CreateChannel(
            section, "motion-bank", "forum", "🗃️┊motion-bank", "ideas for debate motions, for everyone",
            debate_forum, category=category.get("structured-debates"),
            topic="Post a motion worth debating, one per post. Say why both sides have a fair chance.",
        ),
        CreateChannel(
            section, "fact-check-requests", "forum", "🔎┊fact-check-requests",
            "ask others to check a claim, for everyone",
            debate_forum, category=category.get("structured-debates"),
            topic="Post a claim you want checked, with a link to where you saw it. Answer with sources.",
        ),
    ]
    for number in (1, 2):
        steps.append(CreateChannel(
            section, f"prep-room-{number}", "voice", f"🧩┊Prep Room {number}",
            "team preparation, 5 people at most", practice_voice,
            category=category.get("voice-channels"), user_limit=5,
        ))
    steps.append(CreateChannel(
        section, "green-room", "voice", "Green Room",
        "where speakers wait before going on stage; speakers, judges and staff only",
        access.list(
            allow_deny("view_channel read_message_history", "connect"),
            (ALL_STAFF, take_the_floor),
            (officials, run_a_room),
            (("participant", "team-captain", "guest-speaker"), take_the_floor),
        ),
        category=category.get("stage-channels"),
    ))
    for number in (1, 2, 3, 4):
        steps.append(CreateChannel(
            section, f"match-room-{number}", "voice", f"🥊┊Match Room {number}",
            "tournament matches; everyone can listen, players and officials speak", match_room,
            category=category.get("tournaments"),
        ))
    steps += [
        CreateChannel(
            section, ENGLISH_HELP, "text", "🔤┊english-help",
            "English questions in any language, for everyone", learning,
            category=category.get("english-learning"),
            topic="Ask about English words, grammar or translations. You can use your own language here.",
        ),
        CreateChannel(
            section, "writing-practice", "forum", "🖊️┊writing-practice",
            "share writing and get corrections, for everyone", learning,
            category=category.get("english-learning"),
            topic="Post something you wrote in English, one text per post. Correct others kindly.",
        ),
        CreateChannel(
            section, "speaking-practice", "voice", "🗣️┊Speaking Practice",
            "practise speaking English, 10 people at most", practice_voice,
            category=category.get("english-learning"), user_limit=10,
        ),
        CreateChannel(
            section, "staff-commands", "text", "⌨️┊staff-commands", "bot commands for staff",
            access.list(HIDDEN, (ALL_STAFF, staff_room), muted=HIDDEN),
            category=category.get("staffs"),
            topic="Use bot commands here to keep staff-chat clear.",
        ),
        CreateChannel(
            section, "judges-voice", "voice", "⚖️┊judges-voice", "private voice room for judges",
            access.list(HIDDEN, ((*ADMINS, *JUDGES, "trial-judge"), take_the_floor), muted=HIDDEN),
            category=category.get("staffs"),
        ),
    ]
    return steps


def _unlock_quick_channels(config: Any, guild: discord.Guild) -> list[Step]:
    """Members could read these three but not take part."""
    opened = adjusting({guild.id: Change(clear=bits("send_messages send_messages_in_threads"))})
    return [
        EditChannel(
            "Fixes", config.channel_ids.get(key), "members can type and reply again", overwrites=opened
        )
        for key in ("quick-takes", "change-my-mind", "devils-advocate")
    ]


# ---------------------------------------------------------------------------
# Home Turf
# ---------------------------------------------------------------------------


def _home_turf(config: Any, guild: discord.Guild) -> list[Step]:
    section = "Home Turf"
    host_roles = set(config.home_turf_rooms.values())
    steps: list[Step] = [
        EditChannel(
            section, config.category_ids.get("home-turf"), "the category gets its new name",
            name="Home Turf",
        )
    ]
    for room_id, role_id in config.home_turf_rooms.items():
        role = guild.get_role(role_id)
        host = role.name if role is not None else "its host"
        # Only this room's host has powers here. Another room's host listed on
        # it is a mistake (Equal Ground was controlled by Flat Earth Advocate).
        changes = {other: Change(remove=True) for other in host_roles if other != role_id}
        changes[role_id] = Change(allow=HOST_POWERS)
        steps.append(EditChannel(
            section, room_id, f"{host} can mute, remove people, delete messages and set the status",
            name=SUBJECT_OF_HOST.get(host), overwrites=adjusting(changes),
        ))
    steps.append(RenameRole(
        section, config.role_ids.get("room-hosts-heading"),
        "Room Hosts ========================", "heading above the host roles",
    ))
    return steps


def _applications(config: Any, access: _Access) -> list[Step]:
    section = "Room Host applications"
    reviewers = ("community-manager", "head-moderator")
    # Private threads are visible to anyone with Manage Threads, and ten staff
    # roles hold it across the server, so leaving them out is not enough.
    others = tuple(key for key in ALL_STAFF if key not in (*ADMINS, *reviewers))
    return [
        EditChannel(
            section, config.host_applications_channel_id,
            "becomes the place to apply; only reviewers can open the private threads",
            name="📝┊host-applications",
            topic="Want to run a Home Turf room? Press the button for the room you want to host.",
            overwrites=exactly(access.list(
                allow_deny(
                    "view_channel read_message_history send_messages_in_threads attach_files",
                    "send_messages create_public_threads create_private_threads",
                ),
                (others, allow_deny(deny="manage_threads")),
                ((*ADMINS, *reviewers), ANNOUNCER),
            )),
            register_as=HOST_APPLICATIONS,
        ),
        PostApplicationPanels(section),
    ]


JOB = Job(
    id="2026-12-logs-and-home-turf",
    title="Logs, new channels, Home Turf and Room Host applications",
    summary=(
        "Moves every log into one category and adds 12 more, adds 16 channels for debates, "
        "tournaments, English practice and staff, turns Guestrooms into Home Turf, and opens "
        "Room Host applications."
    ),
    build=build,
)
