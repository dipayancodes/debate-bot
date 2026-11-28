"""Structured role catalog with recommended Discord hierarchy, colors, and presets."""

from __future__ import annotations

from dataclasses import dataclass

import discord


@dataclass(frozen=True, slots=True)
class RoleSpec:
    """Definition for a single server role in exact top-to-bottom hierarchy order."""

    name: str
    category: str
    hex_color: str
    hoist: bool = False
    mentionable: bool = False
    self_assign: bool = False
    perm_preset: str = "member"

    @property
    def discord_color(self) -> discord.Color:
        return discord.Color.from_str(self.hex_color)


CATEGORY_ORDER: tuple[str, ...] = (
    "Leadership",
    "Moderation",
    "Judging and Coaching",
    "Achievements",
    "Progression Ranks",
    "Topic Specialist Roles",
    "Tournament Roles",
    "Topic Interest Roles",
    "Debate Style",
    "Format Specialist",
    "Notifications",
    "System Roles",
)

SELF_ASSIGN_CATEGORIES: dict[str, tuple[str, str]] = {
    "topics": ("Topic Interest Roles", "📚"),
    "styles": ("Debate Style", "🎭"),
    "formats": ("Format Specialist", "🏛️"),
    "notifications": ("Notifications", "🔔"),
}

STAFF_ASSIGN_CATEGORIES: tuple[str, ...] = (
    "Topic Specialist Roles",
    "Progression Ranks",
    "Achievements",
    "Judging and Coaching",
    "Tournament Roles",
)


# Ordered strictly from HIGHEST position (top of Discord role list) to LOWEST.
ROLE_CATALOG: tuple[RoleSpec, ...] = (
    # 1. Leadership — Royal gold to crimson prestige palette
    RoleSpec("Owner", "Leadership", "#F1C40F", hoist=True, perm_preset="admin"),
    RoleSpec("Co-Owner", "Leadership", "#E67E22", hoist=True, perm_preset="admin"),
    RoleSpec("Administrator", "Leadership", "#E74C3C", hoist=True, perm_preset="admin"),
    RoleSpec("Head Moderator", "Leadership", "#C0392B", hoist=True, perm_preset="senior_mod"),
    RoleSpec("Head Judge", "Leadership", "#9B59B6", hoist=True, perm_preset="judge_lead"),
    RoleSpec("Community Manager", "Leadership", "#1ABC9C", hoist=True, perm_preset="senior_mod"),
    RoleSpec("Tournament Director", "Leadership", "#D35400", hoist=True, perm_preset="event_lead"),

    # 2. Moderation — Steel-blue to teal authority palette
    RoleSpec("Senior Moderator", "Moderation", "#2980B9", hoist=True, perm_preset="senior_mod"),
    RoleSpec("Moderator", "Moderation", "#3498DB", hoist=True, perm_preset="mod"),
    RoleSpec("Trial Moderator", "Moderation", "#5DADE2", hoist=False, perm_preset="trial_mod"),
    RoleSpec("Topic Moderator", "Moderation", "#48C9B0", hoist=False, perm_preset="trial_mod"),
    RoleSpec("Support Team", "Moderation", "#16A085", hoist=False, perm_preset="support"),
    RoleSpec("Event Staff", "Moderation", "#2ECC71", hoist=False, perm_preset="support"),

    # 3. Judging and Coaching — Violet & sapphire scholarly palette
    RoleSpec("Chief Adjudicator", "Judging and Coaching", "#8E44AD", hoist=True, perm_preset="judge_lead"),
    RoleSpec("Judge", "Judging and Coaching", "#A569BD", hoist=False, perm_preset="judge"),
    RoleSpec("Trial Judge", "Judging and Coaching", "#BB8FCE", hoist=False, perm_preset="member"),
    RoleSpec("Coach", "Judging and Coaching", "#3F51B5", hoist=False, perm_preset="member"),
    RoleSpec("Mentor", "Judging and Coaching", "#5C6BC0", hoist=False, perm_preset="member"),
    RoleSpec("Fact-Checker", "Judging and Coaching", "#00ACC1", hoist=False, perm_preset="member"),
    RoleSpec("Timekeeper", "Judging and Coaching", "#26A69A", hoist=False, perm_preset="member"),

    # 4. Achievements — Warm trophy metallics & vivid highlights
    RoleSpec("Founding Member", "Achievements", "#FFD700", hoist=True),
    RoleSpec("Tournament Champion", "Achievements", "#FFAB00", hoist=True),
    RoleSpec("Season Winner", "Achievements", "#FF7043"),
    RoleSpec("Undefeated", "Achievements", "#FF5252"),
    RoleSpec("Tournament Finalist", "Achievements", "#EC407A"),
    RoleSpec("Best Argument", "Achievements", "#AB47BC"),
    RoleSpec("Mind Changer", "Achievements", "#7E57C2"),
    RoleSpec("Top Contributor", "Achievements", "#26C6DA"),

    # 5. Progression Ranks — Highest (Grandmaster) down to Newcomer
    RoleSpec("Grandmaster", "Progression Ranks", "#FF2E93", hoist=True),
    RoleSpec("Veteran", "Progression Ranks", "#E84393", hoist=True),
    RoleSpec("Strategist", "Progression Ranks", "#6C5CE7", hoist=True),
    RoleSpec("Rhetorician", "Progression Ranks", "#0984E3"),
    RoleSpec("Orator", "Progression Ranks", "#00B894"),
    RoleSpec("Advocate", "Progression Ranks", "#00CEC9"),
    RoleSpec("Debater", "Progression Ranks", "#74B9FF"),
    RoleSpec("Newcomer", "Progression Ranks", "#95A5A6"),

    # 6. Topic Specialist Roles (verified by staff) — Deep jewel tones
    RoleSpec("Political Analyst", "Topic Specialist Roles", "#C0392B"),
    RoleSpec("Legal Scholar", "Topic Specialist Roles", "#884EA0"),
    RoleSpec("Economist", "Topic Specialist Roles", "#D4AC0D"),
    RoleSpec("Philosopher", "Topic Specialist Roles", "#5B2C6F"),
    RoleSpec("Theologian", "Topic Specialist Roles", "#B7950B"),
    RoleSpec("Scientist", "Topic Specialist Roles", "#1F618D"),
    RoleSpec("AI Researcher", "Topic Specialist Roles", "#00BFA5"),
    RoleSpec("Environmental Expert", "Topic Specialist Roles", "#1E8449"),
    RoleSpec("Medical Voice", "Topic Specialist Roles", "#E74C3C"),
    RoleSpec("Historian", "Topic Specialist Roles", "#A04000"),
    RoleSpec("Educator", "Topic Specialist Roles", "#2E86C1"),
    RoleSpec("Diplomat", "Topic Specialist Roles", "#117864"),
    RoleSpec("Sociologist", "Topic Specialist Roles", "#AF7AC5"),
    RoleSpec("Sports Analyst", "Topic Specialist Roles", "#E67E22"),
    RoleSpec("Media Critic", "Topic Specialist Roles", "#D81B60"),

    # 7. Tournament Roles (temporary) — High-contrast event colors
    RoleSpec("Team Captain", "Tournament Roles", "#FF6D00", mentionable=True),
    RoleSpec("Participant", "Tournament Roles", "#FF9100"),
    RoleSpec("Guest Speaker", "Tournament Roles", "#00E5FF"),
    RoleSpec("Volunteer", "Tournament Roles", "#69F0AE"),
    RoleSpec("Spectator", "Tournament Roles", "#90A4AE"),

    # 8. Topic Interest Roles (self-assign) — Clean mid-tone accents
    RoleSpec("Politics", "Topic Interest Roles", "#E57373", self_assign=True),
    RoleSpec("Law", "Topic Interest Roles", "#BA68C8", self_assign=True),
    RoleSpec("Economics", "Topic Interest Roles", "#FFD54F", self_assign=True),
    RoleSpec("Philosophy", "Topic Interest Roles", "#9575CD", self_assign=True),
    RoleSpec("Religion", "Topic Interest Roles", "#F0B27A", self_assign=True),
    RoleSpec("Science", "Topic Interest Roles", "#4FC3F7", self_assign=True),
    RoleSpec("AI", "Topic Interest Roles", "#4DD0E1", self_assign=True),
    RoleSpec("Environment", "Topic Interest Roles", "#81C784", self_assign=True),
    RoleSpec("Health", "Topic Interest Roles", "#F06292", self_assign=True),
    RoleSpec("History", "Topic Interest Roles", "#BCAAA4", self_assign=True),
    RoleSpec("Education", "Topic Interest Roles", "#64B5F6", self_assign=True),
    RoleSpec("World Affairs", "Topic Interest Roles", "#4DB6AC", self_assign=True),
    RoleSpec("Society", "Topic Interest Roles", "#CE93D8", self_assign=True),
    RoleSpec("Sports", "Topic Interest Roles", "#FFB74D", self_assign=True),
    RoleSpec("Media", "Topic Interest Roles", "#FF8A65", self_assign=True),

    # 9. Debate Style (self-assign)
    RoleSpec("Formal Debater", "Debate Style", "#546E7A", self_assign=True),
    RoleSpec("Casual Debater", "Debate Style", "#8D6E63", self_assign=True),
    RoleSpec("Devil's Advocate", "Debate Style", "#D84315", self_assign=True),
    RoleSpec("Fact-Driven", "Debate Style", "#00838F", self_assign=True),
    RoleSpec("Logic-Driven", "Debate Style", "#283593", self_assign=True),
    RoleSpec("Philosophical Thinker", "Debate Style", "#6A1B9A", self_assign=True),
    RoleSpec("Beginner Friendly", "Debate Style", "#558B2F", self_assign=True),
    RoleSpec("Looking for Opponent", "Debate Style", "#00C853", mentionable=True, self_assign=True),
    RoleSpec("Looking for Team", "Debate Style", "#00B0FF", mentionable=True, self_assign=True),

    # 10. Format Specialist (self-assign)
    RoleSpec("Oxford Style", "Format Specialist", "#1565C0", self_assign=True),
    RoleSpec("Lincoln-Douglas", "Format Specialist", "#2E7D32", self_assign=True),
    RoleSpec("Parliamentary", "Format Specialist", "#6A1B9A", self_assign=True),
    RoleSpec("Public Forum", "Format Specialist", "#00838F", self_assign=True),
    RoleSpec("Policy Debate", "Format Specialist", "#4527A0", self_assign=True),
    RoleSpec("Karl Popper", "Format Specialist", "#AD1457", self_assign=True),
    RoleSpec("Switch-Side", "Format Specialist", "#EF6C00", self_assign=True),
    RoleSpec("Speed Debate", "Format Specialist", "#C62828", self_assign=True),

    # 11. Notifications (self-assign) — Subtle uniform slate-blue ping tags
    RoleSpec("Announcements", "Notifications", "#78909C", self_assign=True),
    RoleSpec("Debate Events", "Notifications", "#78909C", self_assign=True),
    RoleSpec("Tournament Alerts", "Notifications", "#78909C", self_assign=True),
    RoleSpec("Topic of the Day", "Notifications", "#78909C", self_assign=True),
    RoleSpec("Polls", "Notifications", "#78909C", self_assign=True),
    RoleSpec("Live Debate Alerts", "Notifications", "#78909C", self_assign=True),
    RoleSpec("Giveaways", "Notifications", "#78909C", self_assign=True),

    # 12. System Roles — Functional states at the base of hierarchy
    RoleSpec("Bots", "System Roles", "#607D8B", hoist=True, perm_preset="member"),
    RoleSpec("Verified", "System Roles", "#2ECC71", perm_preset="member"),
    RoleSpec("Debate Cooldown", "System Roles", "#F39C12", perm_preset="member"),
    RoleSpec("Restricted Access", "System Roles", "#E67E22", perm_preset="restricted"),
    RoleSpec("Muted", "System Roles", "#546E7A", perm_preset="muted"),
)


def roles_by_category(category: str) -> list[RoleSpec]:
    """Return all RoleSpecs belonging to a category in hierarchy order."""
    return [r for r in ROLE_CATALOG if r.category == category]


def build_permissions(
    preset: str, bot_perms: discord.Permissions
) -> discord.Permissions:
    """Compute safe Discord permissions capped by the bot's own permissions."""
    if preset == "admin":
        desired = discord.Permissions(administrator=True)
    elif preset == "senior_mod":
        desired = discord.Permissions(
            manage_messages=True,
            manage_threads=True,
            manage_channels=True,
            manage_nicknames=True,
            moderate_members=True,
            kick_members=True,
            ban_members=True,
            view_audit_log=True,
            mute_members=True,
            deafen_members=True,
            move_members=True,
        )
    elif preset == "mod":
        desired = discord.Permissions(
            manage_messages=True,
            manage_threads=True,
            manage_nicknames=True,
            moderate_members=True,
            kick_members=True,
            view_audit_log=True,
            mute_members=True,
            move_members=True,
        )
    elif preset == "trial_mod":
        desired = discord.Permissions(
            manage_messages=True,
            manage_threads=True,
            moderate_members=True,
        )
    elif preset == "event_lead":
        desired = discord.Permissions(
            manage_events=True,
            manage_threads=True,
            manage_messages=True,
            mute_members=True,
            move_members=True,
        )
    elif preset == "judge_lead":
        desired = discord.Permissions(
            manage_threads=True,
            manage_messages=True,
            priority_speaker=True,
            mute_members=True,
        )
    elif preset == "judge":
        desired = discord.Permissions(
            manage_threads=True,
            priority_speaker=True,
        )
    elif preset == "support":
        desired = discord.Permissions(
            manage_threads=True,
        )
    elif preset == "muted":
        return discord.Permissions(
            view_channel=True,
            read_message_history=True,
            send_messages=False,
            send_messages_in_threads=False,
            create_public_threads=False,
            create_private_threads=False,
            add_reactions=False,
            speak=False,
        )
    elif preset == "restricted":
        return discord.Permissions(
            view_channel=True,
            read_message_history=True,
            create_public_threads=False,
            create_private_threads=False,
            attach_files=False,
            embed_links=False,
        )
    else:
        return discord.Permissions.none()

    if bot_perms.administrator:
        return desired
    # Clamp desired permissions to only what the bot itself holds
    return discord.Permissions(desired.value & bot_perms.value)
