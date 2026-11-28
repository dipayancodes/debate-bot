"""Structured server channel blueprint and role-permission policy builder."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import discord

ChannelKind = Literal["text", "announcement", "forum", "voice", "stage", "media"]


@dataclass(frozen=True, slots=True)
class ChannelSpec:
    """Single channel specification inside a category."""

    name: str
    kind: ChannelKind
    policy: str = "standard"
    user_limit: int = 0
    topic: str = ""
    slowmode: int = 0


@dataclass(frozen=True, slots=True)
class CategorySpec:
    """Category specification with its ordered channels and default access policy."""

    name: str
    channels: tuple[ChannelSpec, ...]
    policy: str = "public"


def _numbered_voice_rooms(prefix: str, count: int, limit: int) -> tuple[ChannelSpec, ...]:
    return tuple(
        ChannelSpec(
            name=f"{prefix} {i}",
            kind="voice",
            policy="voice_standard",
            user_limit=limit,
        )
        for i in range(1, count + 1)
    )


CHANNEL_BLUEPRINT: tuple[CategorySpec, ...] = (
    CategorySpec(
        name="INFORMATION",
        policy="public",
        channels=(
            ChannelSpec("rules", "text", policy="read_only", topic="Server rules and debate conduct guidelines."),
            ChannelSpec("announcements", "announcement", policy="announcement", topic="Official server announcements."),
            ChannelSpec("debate-updates", "announcement", policy="announcement", topic="Debate league, ruleset, and bot updates."),
            ChannelSpec("welcome", "text", policy="read_only", topic="Welcome to the server! Start here."),
            ChannelSpec("server-guide", "text", policy="read_only", topic="How channels, debates, ranks, and roles work."),
            ChannelSpec("faq", "text", policy="read_only", topic="Frequently asked questions."),
            ChannelSpec("roles", "text", policy="bot_panel_only", topic="Use the buttons here to pick your self-assign roles."),
            ChannelSpec("verification", "text", policy="verification", topic="Complete verification to gain verified member status."),
        ),
    ),
    CategorySpec(
        name="SUPPORT",
        policy="public",
        channels=(
            ChannelSpec("create-ticket", "text", policy="support_desk", topic="Open a support ticket with the team."),
            ChannelSpec("report-a-user", "text", policy="support_desk", topic="Report rule violations or misconduct."),
            ChannelSpec("appeals", "text", policy="support_desk", topic="Appeal a mute, warning, or ban."),
            ChannelSpec("partnerships", "text", policy="support_desk", topic="Community & server partnership inquiries."),
            ChannelSpec("staff-applications", "text", policy="support_desk", topic="Apply to join moderation, judging, or event staff."),
        ),
    ),
    CategorySpec(
        name="COMMUNITY",
        policy="public",
        channels=(
            ChannelSpec("general", "text", policy="standard", topic="Main community chat."),
            ChannelSpec("introductions", "text", policy="standard", topic="Introduce yourself and your debate interests."),
            ChannelSpec("highlights", "text", policy="standard", topic="Best quotes, clips, and debate moments."),
            ChannelSpec("suggestions", "text", policy="standard", topic="Share ideas to improve the server."),
            ChannelSpec("bot-commands", "text", policy="standard", topic="Run slash commands, check profiles, and view leaderboards."),
            ChannelSpec("member-milestones", "text", policy="standard", topic="Celebrate rank-ups, wins, and community milestones."),
        ),
    ),
    CategorySpec(
        name="OFF-TOPIC",
        policy="public",
        channels=(
            ChannelSpec("off-topic", "text"),
            ChannelSpec("memes", "media"),
            ChannelSpec("media", "media"),
            ChannelSpec("pets", "media"),
            ChannelSpec("food-and-cooking", "text"),
            ChannelSpec("gaming", "text"),
            ChannelSpec("movies-and-tv", "text"),
            ChannelSpec("music", "text"),
            ChannelSpec("books-and-reading", "text"),
            ChannelSpec("sports-talk", "text"),
            ChannelSpec("tech-and-gadgets", "text"),
            ChannelSpec("travel-and-places", "text"),
            ChannelSpec("fitness-and-health", "text"),
            ChannelSpec("art-and-creativity", "text"),
            ChannelSpec("anime-and-manga", "text"),
            ChannelSpec("cars-and-bikes", "text"),
            ChannelSpec("late-night-chat", "text"),
            ChannelSpec("career-and-study", "text"),
            ChannelSpec("games-and-puzzles", "text"),
            ChannelSpec("word-games", "text"),
            ChannelSpec("counting", "text"),
            ChannelSpec("vent-and-support", "text"),
            ChannelSpec("find-friends", "text"),
            ChannelSpec("events-and-meetups", "text"),
            ChannelSpec("world-news", "text"),
            ChannelSpec("random-thoughts", "text"),
            ChannelSpec("giveaways", "announcement", policy="event_announcement"),
        ),
    ),
    CategorySpec(
        name="DEBATE TOPICS",
        policy="debate_area",
        channels=(
            ChannelSpec("politics-and-government", "forum", policy="debate_topic"),
            ChannelSpec("law-and-justice", "forum", policy="debate_topic"),
            ChannelSpec("economics-and-business", "forum", policy="debate_topic"),
            ChannelSpec("philosophy-and-ethics", "forum", policy="debate_topic"),
            ChannelSpec("religion-and-belief", "forum", policy="debate_topic"),
            ChannelSpec("science-and-technology", "forum", policy="debate_topic"),
            ChannelSpec("artificial-intelligence", "forum", policy="debate_topic"),
            ChannelSpec("environment-and-climate", "forum", policy="debate_topic"),
            ChannelSpec("health-and-medicine", "forum", policy="debate_topic"),
            ChannelSpec("history", "forum", policy="debate_topic"),
            ChannelSpec("education", "forum", policy="debate_topic"),
            ChannelSpec("international-relations", "forum", policy="debate_topic"),
            ChannelSpec("society-and-culture", "forum", policy="debate_topic"),
            ChannelSpec("sports", "forum", policy="debate_topic"),
            ChannelSpec("entertainment-and-media", "forum", policy="debate_topic"),
            ChannelSpec("topic-requests", "forum", policy="debate_topic"),
            ChannelSpec("open-topics", "forum", policy="debate_topic"),
        ),
    ),
    CategorySpec(
        name="DAILY DISCUSSION",
        policy="debate_area",
        channels=(
            ChannelSpec("topic-of-the-day", "text", policy="debate_topic"),
            ChannelSpec("topic-of-the-week", "text", policy="debate_topic"),
            ChannelSpec("polls", "text", policy="debate_topic"),
            ChannelSpec("devils-advocate", "text", policy="debate_topic"),
            ChannelSpec("change-my-mind", "text", policy="debate_topic"),
            ChannelSpec("quick-takes", "text", policy="debate_topic", slowmode=5),
            ChannelSpec("controversial-topics", "forum", policy="restricted_debate"),
        ),
    ),
    CategorySpec(
        name="STRUCTURED DEBATES",
        policy="debate_area",
        channels=(
            ChannelSpec("debate-formats", "text", policy="read_only"),
            ChannelSpec("challenge-board", "forum", policy="debate_topic"),
            ChannelSpec("debate-registration", "text", policy="debate_topic"),
            ChannelSpec("debate-schedule", "announcement", policy="judge_announcement"),
            ChannelSpec("live-debates", "text", policy="debate_topic"),
            ChannelSpec("results-and-scores", "announcement", policy="judge_announcement"),
            ChannelSpec("leaderboard", "text", policy="bot_panel_only"),
            ChannelSpec("debate-archive", "forum", policy="read_only"),
            ChannelSpec("feedback-requests", "forum", policy="debate_topic"),
        ),
    ),
    CategorySpec(
        name="TOURNAMENTS",
        policy="debate_area",
        channels=(
            ChannelSpec("tournament-announcements", "announcement", policy="event_announcement"),
            ChannelSpec("tournament-info", "text", policy="read_only"),
            ChannelSpec("tournament-signup", "text", policy="debate_topic"),
            ChannelSpec("brackets", "text", policy="event_announcement"),
            ChannelSpec("tournament-chat", "text", policy="debate_topic"),
            ChannelSpec("hall-of-champions", "text", policy="read_only"),
        ),
    ),
    CategorySpec(
        name="LEARNING",
        policy="public",
        channels=(
            ChannelSpec("debate-basics", "forum", policy="learning_hub"),
            ChannelSpec("logical-fallacies", "text", policy="learning_hub"),
            ChannelSpec("research-and-sources", "text", policy="learning_hub"),
            ChannelSpec("argument-writing", "text", policy="learning_hub"),
            ChannelSpec("public-speaking", "text", policy="learning_hub"),
            ChannelSpec("mentorship", "forum", policy="learning_hub"),
            ChannelSpec("resources", "text", policy="learning_hub"),
        ),
    ),
    CategorySpec(
        name="STAGE CHANNELS",
        policy="public",
        channels=(
            ChannelSpec("Main Debate Stage", "stage", policy="stage_debate"),
            ChannelSpec("Tournament Stage", "stage", policy="stage_tournament"),
            ChannelSpec("Masterclass Stage", "stage", policy="stage_learning"),
            ChannelSpec("Open Mic and Q&A", "stage", policy="stage_debate"),
            ChannelSpec("Community Stage", "stage", policy="stage_debate"),
        ),
    ),
    CategorySpec(
        name="VOICE CHANNELS",
        policy="public",
        channels=(
            ChannelSpec("Lounge", "voice", policy="voice_standard"),
            ChannelSpec("Open Discussion", "voice", policy="voice_standard"),
            ChannelSpec("Chill Room", "voice", policy="voice_standard"),
            ChannelSpec("Gaming Room 1", "voice", policy="voice_standard"),
            ChannelSpec("Gaming Room 2", "voice", policy="voice_standard"),
            ChannelSpec("Music Room", "voice", policy="voice_standard"),
            ChannelSpec("Study Room", "voice", policy="voice_standard"),
            ChannelSpec("Practice Room 1", "voice", policy="voice_learning"),
            ChannelSpec("Practice Room 2", "voice", policy="voice_learning"),
            ChannelSpec("Debate Room 1", "voice", policy="voice_debate"),
            ChannelSpec("Debate Room 2", "voice", policy="voice_debate"),
            ChannelSpec("Debate Room 3", "voice", policy="voice_debate"),
            ChannelSpec("Spectator Room", "voice", policy="voice_spectator"),
            ChannelSpec("AFK", "voice", policy="voice_afk"),
        ),
    ),
    CategorySpec(
        name="SOLO AND DUO ROOMS",
        policy="public",
        channels=(
            *_numbered_voice_rooms("Solo", 10, limit=1),
            *_numbered_voice_rooms("Duo", 10, limit=2),
        ),
    ),
    CategorySpec(
        name="TRIO AND QUARTET ROOMS",
        policy="public",
        channels=(
            *_numbered_voice_rooms("Trio", 10, limit=3),
            *_numbered_voice_rooms("Quartet", 10, limit=4),
        ),
    ),
    CategorySpec(
        name="SQUAD AND SEXTET ROOMS",
        policy="public",
        channels=(
            *_numbered_voice_rooms("Squad", 10, limit=5),
            *_numbered_voice_rooms("Sextet", 10, limit=6),
        ),
    ),
    CategorySpec(
        name="STAFF",
        policy="staff_hidden",
        channels=(
            ChannelSpec("staff-announcements", "announcement", policy="staff_announce"),
            ChannelSpec("staff-chat", "text", policy="staff_all"),
            ChannelSpec("moderator-chat", "text", policy="staff_mods"),
            ChannelSpec("judges-panel", "text", policy="staff_judges"),
            ChannelSpec("judge-discussion", "forum", policy="staff_judges"),
            ChannelSpec("mod-log", "text", policy="staff_logs"),
            ChannelSpec("bot-logs", "text", policy="staff_logs"),
            ChannelSpec("staff-voice", "voice", policy="staff_voice"),
        ),
    ),
)


# Role groups referenced by permission policies
LEADERSHIP_ROLES = (
    "Owner",
    "Co-Owner",
    "Administrator",
    "Head Moderator",
    "Head Judge",
    "Community Manager",
    "Tournament Director",
)
MOD_ROLES = (
    "Senior Moderator",
    "Moderator",
    "Trial Moderator",
    "Topic Moderator",
    "Support Team",
    "Event Staff",
)
SENIOR_MOD_ROLES = ("Senior Moderator", "Moderator")
JUDGING_ROLES = (
    "Chief Adjudicator",
    "Judge",
    "Trial Judge",
    "Coach",
    "Mentor",
    "Fact-Checker",
    "Timekeeper",
)


def _role_map(guild: discord.Guild) -> dict[str, discord.Role]:
    return {
        role.name.casefold(): role
        for role in guild.roles
        if not role.is_default()
    }


def _apply_roles(
    overwrites: dict[discord.Role | discord.Member | discord.Object, discord.PermissionOverwrite],
    rmap: dict[str, discord.Role],
    names: tuple[str, ...] | list[str],
    overwrite: discord.PermissionOverwrite,
) -> None:
    for name in names:
        role = rmap.get(name.casefold())
        if role is not None:
            overwrites[role] = overwrite


def _bot_overwrite(guild: discord.Guild) -> tuple[discord.Member, discord.PermissionOverwrite]:
    return (
        guild.me,
        discord.PermissionOverwrite(
            view_channel=True,
            send_messages=True,
            send_messages_in_threads=True,
            create_public_threads=True,
            manage_channels=True,
            manage_messages=True,
            manage_threads=True,
            embed_links=True,
            attach_files=True,
            read_message_history=True,
            connect=True,
            speak=True,
            mute_members=True,
            move_members=True,
        ),
    )


def build_category_overwrites(
    guild: discord.Guild, policy: str
) -> dict[discord.Role | discord.Member | discord.Object, discord.PermissionOverwrite]:
    """Build baseline permission overwrites for a category."""
    rmap = _role_map(guild)
    overwrites: dict[discord.Role | discord.Member | discord.Object, discord.PermissionOverwrite] = {}
    bot_member, bot_ow = _bot_overwrite(guild)
    overwrites[bot_member] = bot_ow

    if policy == "staff_hidden":
        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, *MOD_ROLES, *JUDGING_ROLES],
            discord.PermissionOverwrite(view_channel=True, read_message_history=True),
        )
        return overwrites

    # Public / Debate categories: visible to @everyone, silenced for Muted
    overwrites[guild.default_role] = discord.PermissionOverwrite(
        view_channel=True,
        read_message_history=True,
    )
    _apply_roles(
        overwrites,
        rmap,
        ["Muted"],
        discord.PermissionOverwrite(
            send_messages=False,
            send_messages_in_threads=False,
            create_public_threads=False,
            create_private_threads=False,
            add_reactions=False,
            speak=False,
            request_to_speak=False,
        ),
    )
    if policy == "debate_area":
        _apply_roles(
            overwrites,
            rmap,
            ["Debate Cooldown"],
            discord.PermissionOverwrite(
                send_messages=False,
                send_messages_in_threads=False,
                create_public_threads=False,
            ),
        )
        _apply_roles(
            overwrites,
            rmap,
            ["Topic Moderator"],
            discord.PermissionOverwrite(
                manage_messages=True,
                manage_threads=True,
            ),
        )
    return overwrites


def build_channel_overwrites(
    guild: discord.Guild, spec: ChannelSpec, category_policy: str
) -> dict[discord.Role | discord.Member | discord.Object, discord.PermissionOverwrite]:
    """Build tailored role overwrites for an individual channel."""
    overwrites = build_category_overwrites(guild, category_policy)
    rmap = _role_map(guild)
    p = spec.policy

    staff_write = discord.PermissionOverwrite(
        view_channel=True,
        send_messages=True,
        send_messages_in_threads=True,
        manage_messages=True,
        manage_threads=True,
        embed_links=True,
        attach_files=True,
        mention_everyone=True,
    )

    if p == "read_only":
        overwrites[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True,
            read_message_history=True,
            send_messages=False,
            send_messages_in_threads=False,
            create_public_threads=False,
            add_reactions=True,
        )
        _apply_roles(overwrites, rmap, [*LEADERSHIP_ROLES, *SENIOR_MOD_ROLES], staff_write)

    elif p == "announcement":
        overwrites[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True,
            read_message_history=True,
            send_messages=False,
            create_public_threads=False,
            add_reactions=True,
        )
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, "Senior Moderator"],
            staff_write,
        )

    elif p == "event_announcement":
        overwrites[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True,
            read_message_history=True,
            send_messages=False,
            create_public_threads=False,
            add_reactions=True,
        )
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, "Event Staff", "Senior Moderator"],
            staff_write,
        )

    elif p == "judge_announcement":
        overwrites[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True,
            read_message_history=True,
            send_messages=False,
            create_public_threads=False,
            add_reactions=True,
        )
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, "Chief Adjudicator", "Judge"],
            staff_write,
        )

    elif p == "bot_panel_only":
        overwrites[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True,
            read_message_history=True,
            send_messages=False,
            use_application_commands=True,
            add_reactions=True,
        )
        _apply_roles(overwrites, rmap, [*LEADERSHIP_ROLES, *SENIOR_MOD_ROLES], staff_write)

    elif p == "verification":
        overwrites[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True,
            read_message_history=True,
            send_messages=True,
            use_application_commands=True,
        )
        _apply_roles(overwrites, rmap, [*LEADERSHIP_ROLES, *MOD_ROLES], staff_write)

    elif p == "support_desk":
        overwrites[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True,
            read_message_history=True,
            send_messages=True,
            create_public_threads=True,
            attach_files=True,
        )
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, *MOD_ROLES],
            staff_write,
        )

    elif p == "debate_topic":
        _apply_roles(
            overwrites,
            rmap,
            ["Topic Moderator", *SENIOR_MOD_ROLES, *LEADERSHIP_ROLES, "Chief Adjudicator"],
            discord.PermissionOverwrite(manage_messages=True, manage_threads=True),
        )

    elif p == "restricted_debate":
        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        _apply_roles(
            overwrites,
            rmap,
            [
                "Restricted Access",
                *LEADERSHIP_ROLES,
                *MOD_ROLES,
                "Chief Adjudicator",
                "Judge",
            ],
            discord.PermissionOverwrite(
                view_channel=True,
                read_message_history=True,
                send_messages=True,
                send_messages_in_threads=True,
                create_public_threads=True,
            ),
        )
        _apply_roles(
            overwrites,
            rmap,
            ["Debate Cooldown", "Muted"],
            discord.PermissionOverwrite(
                send_messages=False,
                send_messages_in_threads=False,
                create_public_threads=False,
            ),
        )

    elif p == "learning_hub":
        _apply_roles(
            overwrites,
            rmap,
            ["Coach", "Mentor", "Head Judge", "Chief Adjudicator", *LEADERSHIP_ROLES],
            discord.PermissionOverwrite(
                manage_messages=True,
                manage_threads=True,
                send_messages=True,
                create_public_threads=True,
            ),
        )

    elif p in ("stage_debate", "stage_tournament", "stage_learning"):
        overwrites[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True,
            connect=True,
            speak=False,
            request_to_speak=True,
        )
        stage_mods = [*LEADERSHIP_ROLES, *SENIOR_MOD_ROLES, "Chief Adjudicator", "Judge"]
        if p == "stage_tournament":
            stage_mods.extend(["Event Staff"])
        elif p == "stage_learning":
            stage_mods.extend(["Coach", "Mentor"])
        _apply_roles(
            overwrites,
            rmap,
            stage_mods,
            discord.PermissionOverwrite(
                connect=True,
                speak=True,
                mute_members=True,
                move_members=True,
                priority_speaker=True,
            ),
        )
        _apply_roles(
            overwrites,
            rmap,
            ["Participant", "Team Captain", "Guest Speaker"],
            discord.PermissionOverwrite(connect=True, speak=True, request_to_speak=True),
        )

    elif p == "voice_debate":
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, *SENIOR_MOD_ROLES, "Chief Adjudicator", "Judge", "Timekeeper"],
            discord.PermissionOverwrite(
                mute_members=True,
                move_members=True,
                priority_speaker=True,
            ),
        )
        _apply_roles(
            overwrites,
            rmap,
            ["Debate Cooldown"],
            discord.PermissionOverwrite(speak=False),
        )

    elif p == "voice_learning":
        _apply_roles(
            overwrites,
            rmap,
            ["Coach", "Mentor", *LEADERSHIP_ROLES],
            discord.PermissionOverwrite(mute_members=True, priority_speaker=True),
        )

    elif p == "voice_spectator":
        overwrites[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True,
            connect=True,
            speak=False,
        )
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, *SENIOR_MOD_ROLES, "Chief Adjudicator", "Judge"],
            discord.PermissionOverwrite(speak=True, mute_members=True),
        )

    elif p == "voice_afk":
        overwrites[guild.default_role] = discord.PermissionOverwrite(
            view_channel=True,
            connect=True,
            speak=False,
            stream=False,
        )

    elif p == "staff_announce":
        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        _apply_roles(
            overwrites,
            rmap,
            [*MOD_ROLES, *JUDGING_ROLES],
            discord.PermissionOverwrite(
                view_channel=True,
                read_message_history=True,
                send_messages=False,
                add_reactions=True,
            ),
        )
        _apply_roles(overwrites, rmap, [*LEADERSHIP_ROLES], staff_write)

    elif p == "staff_all":
        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, *MOD_ROLES, *JUDGING_ROLES],
            discord.PermissionOverwrite(
                view_channel=True,
                read_message_history=True,
                send_messages=True,
                send_messages_in_threads=True,
            ),
        )

    elif p == "staff_mods":
        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, *MOD_ROLES],
            discord.PermissionOverwrite(
                view_channel=True,
                read_message_history=True,
                send_messages=True,
                send_messages_in_threads=True,
            ),
        )

    elif p == "staff_judges":
        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, *JUDGING_ROLES],
            discord.PermissionOverwrite(
                view_channel=True,
                read_message_history=True,
                send_messages=True,
                send_messages_in_threads=True,
                create_public_threads=True,
            ),
        )

    elif p == "staff_logs":
        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, *SENIOR_MOD_ROLES],
            discord.PermissionOverwrite(
                view_channel=True,
                read_message_history=True,
                send_messages=False,
            ),
        )

    elif p == "staff_voice":
        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False)
        _apply_roles(
            overwrites,
            rmap,
            [*LEADERSHIP_ROLES, *MOD_ROLES, *JUDGING_ROLES],
            discord.PermissionOverwrite(view_channel=True, connect=True, speak=True),
        )

    return overwrites
