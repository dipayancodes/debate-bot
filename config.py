"""Application configuration loaded from environment variables."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

_DEFAULT_CREATE_ROOM_HUB_CHANNEL_ID = 1578656347942158466
_DEFAULT_CREATE_ROOM_CATEGORY_ID = 1578656105117126696


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_int(raw: str | None, default: int, name: str) -> int:
    if raw is None or not raw.strip():
        return default
    val = raw.strip()
    if not val.lstrip("-").isdigit():
        raise RuntimeError(f"Invalid {name} '{raw}': expected integer.")
    return int(val)


def _parse_opt_int(raw: str | None, name: str) -> int | None:
    if raw is None or not raw.strip():
        return None
    val = raw.strip()
    if not val.isdigit():
        raise RuntimeError(f"Invalid {name} '{raw}': expected integer ID.")
    return int(val)


def _parse_float(raw: str | None, default: float, name: str) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"Invalid {name} '{raw}': expected float.") from exc


def _parse_str_tuple(raw: str | None) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return ()
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _parse_int_tuple(raw: str | None, name: str) -> tuple[int, ...]:
    items = _parse_str_tuple(raw)
    result: list[int] = []
    for item in items:
        if not item.isdigit():
            raise RuntimeError(f"Invalid ID '{item}' in {name}: expected integer.")
        result.append(int(item))
    return tuple(result)


def _parse_id_pairs(raw: str | None, name: str) -> tuple[tuple[int, int], ...]:
    """Parse ``channel=role`` pairs, one per line or comma-separated.

    Anything after a ``#`` is a comment, so each pair can be labelled with the
    room it belongs to. A pair of bare 19-digit numbers is unreviewable.
    """
    pairs: list[tuple[int, int]] = []
    for line in (raw or "").splitlines():
        for item in line.split("#", 1)[0].split(","):
            item = item.strip()
            if not item:
                continue
            left, sep, right = item.partition("=")
            if not sep or not left.strip().isdigit() or not right.strip().isdigit():
                raise RuntimeError(f"Invalid entry '{item}' in {name}: expected channel_id=role_id.")
            pairs.append((int(left), int(right)))
    return tuple(pairs)


def _parse_thresholds(raw: str | None, default: tuple[int, ...]) -> tuple[int, ...]:
    """Parse a comma-separated progression ladder, validated against the rank count."""
    items = _parse_str_tuple(raw)
    if not items:
        return default
    values: list[int] = []
    for item in items:
        if not item.isdigit():
            raise RuntimeError(
                f"Invalid PROGRESSION_THRESHOLDS entry '{item}': expected a non-negative integer."
            )
        values.append(int(item))
    if len(values) != len(default):
        raise RuntimeError(
            f"PROGRESSION_THRESHOLDS needs exactly {len(default)} values "
            f"(one per rank), got {len(values)}."
        )
    if values[0] != 0:
        raise RuntimeError("PROGRESSION_THRESHOLDS must start at 0 for the first rank.")
    if any(b <= a for a, b in zip(values, values[1:])):
        raise RuntimeError("PROGRESSION_THRESHOLDS must increase strictly from left to right.")
    return tuple(values)


def _parse_kv_map(raw: str | None) -> dict[str, str]:
    if not raw or not raw.strip():
        return {}
    mapping: dict[str, str] = {}
    for pair in raw.split(","):
        pair = pair.strip()
        if "=" in pair:
            k, v = pair.split("=", 1)
            k_clean = k.strip().casefold()
            v_clean = v.strip()
            if k_clean and v_clean:
                mapping[k_clean] = v_clean
    return mapping


@dataclass(frozen=True, slots=True)
class Config:
    """Runtime configuration for the Debate Discord bot and AI moderation."""

    token: str
    guild_id: int | None = None
    db_path: Path = Path("data/debate_bot.db")
    log_level: str = "INFO"
    log_file: str = ""

    # Server branding & typography
    server_name: str = "Debate"
    bot_timezone: str = "UTC"
    embed_color_hex: str = "#1E3A5F"
    embed_footer_text: str = "Debate | English-only community"
    font_path: str = ""
    font_bold_path: str = ""

    # Groq & Debate AI
    groq_api_key: str = ""
    groq_text_model: str = "openai/gpt-oss-120b"
    groq_safety_model: str = "openai/gpt-oss-safeguard-20b"
    ai_api_key: str = ""
    ai_model: str = ""

    # Tickets, Guest Rooms & Personal Voice Rooms
    report_category_id: int | None = None
    muted_category_id: int | None = None
    guest_rooms_category_id: int | None = None
    create_room_hub_channel_id: int | None = _DEFAULT_CREATE_ROOM_HUB_CHANNEL_ID
    create_room_category_id: int | None = _DEFAULT_CREATE_ROOM_CATEGORY_ID
    # Voice chats where Activities stay off
    no_activities_channel_ids: tuple[int, ...] = ()

    # Role IDs (None = fall back to role name lookup)
    muted_role_id: int | None = None
    newcomer_role_id: int | None = None
    debater_role_id: int | None = None
    advocate_role_id: int | None = None
    orator_role_id: int | None = None
    rhetorician_role_id: int | None = None
    strategist_role_id: int | None = None
    veteran_role_id: int | None = None
    grandmaster_role_id: int | None = None
    administrator_role_id: int | None = None
    head_moderator_role_id: int | None = None
    moderator_role_id: int | None = None
    guest_mod_role_id: int | None = None
    topic_of_the_day_role_id: int | None = None
    judge_role_id: int | None = None
    chief_adjudicator_role_id: int | None = None
    head_judge_role_id: int | None = None
    timekeeper_role_id: int | None = None
    fact_checker_role_id: int | None = None
    tournament_director_role_id: int | None = None
    coach_role_id: int | None = None
    mentor_role_id: int | None = None
    rank_role_ids: tuple[str, ...] = (
        "Newcomer",
        "Debater",
        "Advocate",
        "Orator",
        "Rhetorician",
        "Strategist",
        "Veteran",
        "Grandmaster",
    )
    topic_interest_role_ids: tuple[str, ...] = ()
    specialist_role_ids: tuple[str, ...] = ()
    moderation_exempt_role_ids: tuple[int, ...] = ()

    # Key channel IDs & overrides
    channel_ids: dict[str, int] = field(default_factory=dict)
    forum_ids: dict[str, int] = field(default_factory=dict)
    channel_overrides: dict[str, str] = field(default_factory=dict)
    topic_category_forum_map: dict[str, str] = field(default_factory=dict)
    channel_name_prefix_strip: bool = True

    # Roles and categories by a readable key, for the /automate jobs, the logs
    # and Home Turf. The older per-role fields above stay for existing callers.
    role_ids: dict[str, int] = field(default_factory=dict)
    category_ids: dict[str, int] = field(default_factory=dict)

    # Home Turf: (voice room, role that hosts it), in the order shown on the
    # application panels.
    home_turf_subject_rooms: tuple[tuple[int, int], ...] = ()
    home_turf_viewpoint_rooms: tuple[tuple[int, int], ...] = ()
    host_applications_channel_id: int | None = None

    # Separate Moderation & Bot Log Channels
    invite_log_channel_id: int | None = None
    moderation_log_channel_id: int | None = None
    warning_log_channel_id: int | None = None
    deletion_log_channel_id: int | None = None
    mute_log_channel_id: int | None = None
    ban_log_channel_id: int | None = None
    language_mod_log_channel_id: int | None = None
    ai_review_log_channel_id: int | None = None
    promotion_log_channel_id: int | None = None
    mod_actions_log_channel_id: int | None = None
    bot_log_channel_id: int | None = None

    # Ranks, Welcome & Server Guide Channels
    rank_excluded_channel_ids: tuple[int, ...] = ()
    progression_thresholds: tuple[int, ...] = (0, 10000, 20000, 30000, 40000, 50000, 60000, 70000)
    member_milestones_channel_id: int | None = None
    # Daily news digest
    news_enabled: bool = True
    news_channel_id: int | None = None
    news_role_id: int | None = None
    news_hour_utc: int = 0
    news_stories_per_topic: int = 4
    news_max_age_hours: int = 24
    news_dedupe_days: int = 7
    news_forum_posts: bool = True
    news_forum_pictures: bool = True
    welcome_channel_id: int | None = None
    server_guide_channel_id: int | None = None

    # English-only & Exemptions
    english_only_enabled: bool = True
    allowed_language_channel_ids: tuple[int, ...] = ()
    additional_language_forum_id: int | None = None
    additional_language_channel_ids: tuple[int, ...] = ()
    moderation_exempt_channel_ids: tuple[int, ...] = ()
    moderation_exempt_category_ids: tuple[int, ...] = ()

    # Moderation & Escalation Behavior
    moderation_enabled: bool = True
    ai_moderation_enabled: bool = True
    text_violation_delete_delay_seconds: int = 10
    warning_active_minutes: int = 60
    warnings_before_mute: int = 3
    mute_strikes_before_ban: int = 3
    moderation_confidence_threshold: float = 0.85
    ai_context_window_messages: int = 20

    # Intent-first moderation behaviour
    conduct_requires_direct_target: bool = True
    auto_action_only_direct_threats: bool = True
    language_detection_use_ai: bool = True
    language_min_confidence: float = 0.90
    # Pointers to the report, ticket and guide channels for people who ask
    signposts_enabled: bool = True

    # Server Promotion Moderation (Strict)
    promotion_moderation_enabled: bool = True
    own_server_invite_codes: tuple[str, ...] = ()
    promotion_exempt_channel_ids: tuple[int, ...] = ()
    promotion_exempt_category_ids: tuple[int, ...] = ()
    promotion_scan_nicknames: bool = True
    promotion_scan_custom_status: bool = False

    # Web Search (keyless: Google News RSS + DuckDuckGo)
    web_search_max_results: int = 5
    web_search_extract_articles: int = 3
    search_cache_hours: int = 6
    search_user_cooldown_seconds: int = 60
    search_user_daily_cap: int = 5

    # Topic Schedules
    topic_daily_time_utc: str = "00:00"
    topic_weekly_time_utc: str = "00:00"
    topic_weekly_day: str = "Monday"
    topic_thread_archive_delay_hours: int = 24

    @property
    def home_turf_rooms(self) -> dict[int, int]:
        """Every Home Turf voice room mapped to the role that hosts it."""
        return dict((*self.home_turf_subject_rooms, *self.home_turf_viewpoint_rooms))

    @property
    def effective_ai_api_key(self) -> str:
        return self.ai_api_key or self.groq_api_key

    @property
    def effective_ai_model(self) -> str:
        return self.ai_model or self.groq_text_model



log = logging.getLogger(__name__)

# Settings whose value is a credential. These are NEVER read from
# .env.example, whatever it contains: that file is committed to the
# repository, so on a public repo anything in it is world-readable the moment
# it is pushed. Secrets belong in .env, which is gitignored.
_SECRET_SUFFIXES = (
    "_TOKEN", "_API_KEY", "_APIKEY", "_KEY", "_SECRET", "_PASSWORD",
    "_PASS", "_CREDENTIALS", "_PRIVATE_KEY", "_WEBHOOK", "_WEBHOOK_URL",
    "_DSN", "_CONNECTION_STRING",
)
# A webhook URL is a credential in its own right: holding it is enough to post
# as the bot, so it is treated like a token rather than like a channel ID.
_SECRET_NAMES = frozenset({
    "TOKEN", "PASSWORD", "SECRET", "WEBHOOK_URL", "DATABASE_URL",
})


def is_secret_setting(name: str) -> bool:
    """Whether a setting holds a credential rather than configuration."""
    upper = name.upper()
    return upper in _SECRET_NAMES or upper.endswith(_SECRET_SUFFIXES)


def looks_like_real_secret(value: str) -> bool:
    """Rough check for a credential someone pasted where a placeholder belongs.

    Deliberately loose: a false alarm costs one log line, while a missed one
    means a live token sitting in a public repository.
    """
    candidate = value.strip().strip("'\"")
    if len(candidate) < 20:
        return False
    placeholder_markers = (
        "your", "here", "xxx", "placeholder", "change", "example",
        "replace", "...", "<", ">", "put-", "add-",
    )
    lowered = candidate.casefold()
    return not any(marker in lowered for marker in placeholder_markers)


def load_shared_defaults(path: str | Path = ".env.example") -> int:
    """Fill in any setting .env did not provide, from .env.example.

    .env.example is the shared, committed half of the configuration: channel
    IDs, role IDs and feature toggles, none of which are secret -- a Discord
    ID is visible to every member of the server anyway. Keeping them there
    means they can be edited and reviewed like code, and that .env holds only
    the two things that genuinely must stay private.

    Precedence runs real environment variables, then .env, then this file, so
    anything set in .env still wins.

    Returns how many settings were filled in.
    """
    try:
        values = dotenv_values(path)
    except OSError as exc:
        log.debug("Could not read %s: %s", path, exc)
        return 0

    filled = 0
    exposed: list[str] = []
    for key, value in values.items():
        if not key or value is None or not value.strip():
            continue
        if is_secret_setting(key):
            # Never loaded from here, even if present. Warn loudly when the
            # value looks real, because the file is in the repository.
            if looks_like_real_secret(value):
                exposed.append(key)
            continue
        if key not in os.environ:
            os.environ[key] = value
            filled += 1

    if exposed:
        log.error(
            "SECURITY: %s in %s %s a real value. That file is committed to the "
            "repository, so the value is exposed to anyone who can read it. "
            "It was NOT loaded. Move it to .env and rotate it.",
            ", ".join(sorted(exposed)), path,
            "holds" if len(exposed) == 1 else "hold",
        )
    return filled


def load_config(env_file: str | Path | None = None,
                example_file: str | Path | None = ".env.example") -> Config:
    """Load and validate configuration.

    Three layers, highest priority first: real environment variables, then
    .env, then .env.example. The last holds everything that is not a secret,
    so the private file stays down to the credentials alone.
    """
    load_dotenv(dotenv_path=env_file, override=False)
    if example_file:
        filled = load_shared_defaults(example_file)
        if filled:
            log.info("Loaded %d shared setting(s) from %s", filled, example_file)

    token = (os.getenv("TOKEN") or os.getenv("DISCORD_BOT_TOKEN") or "").strip()
    if not token:
        raise RuntimeError(
            "Missing Discord bot token. Set TOKEN or DISCORD_BOT_TOKEN in .env or environment variables."
        )

    guild_id = _parse_opt_int(os.getenv("GUILD_ID"), "GUILD_ID")
    mod_log_id = _parse_opt_int(
        os.getenv("MOD_LOG_CHANNEL_ID") or os.getenv("MODERATION_LOG_CHANNEL_ID"),
        "MOD_LOG_CHANNEL_ID",
    )

    channel_env_keys = {
        "rules": "CHANNEL_RULES",
        "faq": "CHANNEL_FAQ",
        "welcome": "CHANNEL_WELCOME",
        "introductions": "CHANNEL_INTRODUCTIONS",
        "verification": "CHANNEL_VERIFICATION",
        "suggestions": "CHANNEL_SUGGESTIONS",
        "general": "CHANNEL_GENERAL",
        "debate-chat": "CHANNEL_DEBATE_CHAT",
        "server-guide": "CHANNEL_SERVER_GUIDE",
        "roles": "CHANNEL_ROLES",
        "bot-commands": "CHANNEL_BOT_COMMANDS",
        "topic-of-the-day": "CHANNEL_TOPIC_OF_THE_DAY",
        "topic-of-the-week": "CHANNEL_TOPIC_OF_THE_WEEK",
        "topic-requests": "CHANNEL_TOPIC_REQUESTS",
        "controversial-topics": "CHANNEL_CONTROVERSIAL",
        "challenge-board": "CHANNEL_CHALLENGE_BOARD",
        "debate-registration": "CHANNEL_DEBATE_REGISTRATION",
        "debate-schedule": "CHANNEL_DEBATE_SCHEDULE",
        "live-debates": "CHANNEL_LIVE_DEBATES",
        "results-and-scores": "CHANNEL_RESULTS_AND_SCORES",
        "leaderboard": "CHANNEL_LEADERBOARD",
        "debate-archive": "CHANNEL_DEBATE_ARCHIVE",
        "tournament-announcements": "CHANNEL_TOURNAMENT_ANNOUNCEMENTS",
        "brackets": "CHANNEL_BRACKETS",
        "hall-of-champions": "CHANNEL_HALL_OF_CHAMPIONS",
        "report-a-user": "CHANNEL_REPORT_A_USER",
        "create-ticket": "CHANNEL_CREATE_TICKET",
        "appeals": "CHANNEL_APPEALS",
        "quick-takes": "CHANNEL_QUICK_TAKES",
        "change-my-mind": "CHANNEL_CHANGE_MY_MIND",
        "devils-advocate": "CHANNEL_DEVILS_ADVOCATE",
    }
    channel_ids: dict[str, int] = {}
    for canonical, env_name in channel_env_keys.items():
        val = _parse_opt_int(os.getenv(env_name), env_name)
        if val is not None:
            channel_ids[canonical] = val

    role_env_keys = {
        "owner": "OWNER_ROLE_ID",
        "co-owner": "CO_OWNER_ROLE_ID",
        "administrator": "ADMINISTRATOR_ROLE_ID",
        "head-moderator": "HEAD_MODERATOR_ROLE_ID",
        "head-judge": "HEAD_JUDGE_ROLE_ID",
        "community-manager": "COMMUNITY_MANAGER_ROLE_ID",
        "tournament-director": "TOURNAMENT_DIRECTOR_ROLE_ID",
        "senior-moderator": "SENIOR_MODERATOR_ROLE_ID",
        "moderator": "MODERATOR_ROLE_ID",
        "trial-moderator": "TRIAL_MODERATOR_ROLE_ID",
        "topic-moderator": "TOPIC_MODERATOR_ROLE_ID",
        "support-team": "SUPPORT_TEAM_ROLE_ID",
        "event-staff": "EVENT_STAFF_ROLE_ID",
        "chief-adjudicator": "CHIEF_ADJUDICATOR_ROLE_ID",
        "judge": "JUDGE_ROLE_ID",
        "trial-judge": "TRIAL_JUDGE_ROLE_ID",
        "coach": "COACH_ROLE_ID",
        "mentor": "MENTOR_ROLE_ID",
        "fact-checker": "FACT_CHECKER_ROLE_ID",
        "timekeeper": "TIMEKEEPER_ROLE_ID",
        "team-captain": "TEAM_CAPTAIN_ROLE_ID",
        "participant": "PARTICIPANT_ROLE_ID",
        "guest-speaker": "GUEST_SPEAKER_ROLE_ID",
        "muted": "MUTED_ROLE_ID",
        "debate-cooldown": "DEBATE_COOLDOWN_ROLE_ID",
        "restricted-access": "RESTRICTED_ACCESS_ROLE_ID",
        "room-hosts-heading": "ROOM_HOSTS_HEADING_ROLE_ID",
    }
    role_ids: dict[str, int] = {}
    for canonical, env_name in role_env_keys.items():
        val = _parse_opt_int(os.getenv(env_name), env_name)
        if val is not None:
            role_ids[canonical] = val

    category_env_keys = {
        "support": "CATEGORY_SUPPORT",
        "structured-debates": "CATEGORY_STRUCTURED_DEBATES",
        "voice-channels": "CATEGORY_VOICE_CHANNELS",
        "stage-channels": "CATEGORY_STAGE_CHANNELS",
        "tournaments": "CATEGORY_TOURNAMENTS",
        "english-learning": "CATEGORY_ENGLISH_LEARNING",
        "staffs": "CATEGORY_STAFFS",
        "home-turf": "GUEST_ROOMS_CATEGORY_ID",
    }
    category_ids: dict[str, int] = {}
    for canonical, env_name in category_env_keys.items():
        val = _parse_opt_int(os.getenv(env_name), env_name)
        if val is not None:
            category_ids[canonical] = val

    forum_env_keys = {
        "politics-and-government": "FORUM_POLITICS",
        "law-and-justice": "FORUM_LAW",
        "economics-and-business": "FORUM_ECONOMICS",
        "philosophy-and-ethics": "FORUM_PHILOSOPHY",
        "religion-and-belief": "FORUM_RELIGION",
        "science-and-technology": "FORUM_SCIENCE",
        "artificial-intelligence": "FORUM_AI",
        "environment-and-climate": "FORUM_ENVIRONMENT",
        "health-and-medicine": "FORUM_HEALTH",
        "history": "FORUM_HISTORY",
        "education": "FORUM_EDUCATION",
        "international-relations": "FORUM_INTERNATIONAL",
        "society-and-culture": "FORUM_SOCIETY",
        "sports": "FORUM_SPORTS",
        "entertainment-and-media": "FORUM_ENTERTAINMENT",
        "open-topics": "FORUM_OPEN_TOPICS",
    }
    forum_ids: dict[str, int] = {}
    for canonical, env_name in forum_env_keys.items():
        val = _parse_opt_int(os.getenv(env_name), env_name)
        if val is not None:
            forum_ids[canonical] = val

    text_model = (
        os.getenv("GROQ_TEXT_MODEL") or os.getenv("GROQ_MODEL") or "openai/gpt-oss-120b"
    ).strip() or "openai/gpt-oss-120b"

    context_window = max(
        5,
        min(
            40,
            _parse_int(
                os.getenv("CONTEXT_MESSAGES_TO_ANALYZE")
                or os.getenv("AI_CONTEXT_WINDOW_MESSAGES"),
                20,
                "CONTEXT_MESSAGES_TO_ANALYZE",
            ),
        ),
    )

    db_path = Path(os.getenv("DB_PATH", "data/debate_bot.db").strip() or "data/debate_bot.db")
    log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"

    return Config(
        token=token,
        guild_id=guild_id,
        db_path=db_path,
        log_level=log_level,
        log_file=os.getenv("LOG_FILE", "").strip(),
        server_name=os.getenv("SERVER_NAME", "Debate").strip() or "Debate",
        bot_timezone=os.getenv("BOT_TIMEZONE", "UTC").strip() or "UTC",
        embed_color_hex=os.getenv("EMBED_COLOR_HEX", "#1E3A5F").strip() or "#1E3A5F",
        embed_footer_text=(
            os.getenv("EMBED_FOOTER_TEXT", "Debate | English-only community").strip()
            or "Debate | English-only community"
        ),
        font_path=os.getenv("FONT_PATH", "").strip(),
        font_bold_path=os.getenv("FONT_BOLD_PATH", "").strip(),
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_text_model=text_model,
        groq_safety_model=(
            os.getenv("GROQ_SAFETY_MODEL", "openai/gpt-oss-safeguard-20b").strip()
            or "openai/gpt-oss-safeguard-20b"
        ),
        ai_api_key=os.getenv("AI_API_KEY", "").strip(),
        ai_model=os.getenv("AI_MODEL", "").strip(),
        report_category_id=_parse_opt_int(os.getenv("REPORT_CATEGORY_ID"), "REPORT_CATEGORY_ID"),
        muted_category_id=_parse_opt_int(os.getenv("MUTED_CATEGORY_ID"), "MUTED_CATEGORY_ID"),
        guest_rooms_category_id=_parse_opt_int(
            os.getenv("GUEST_ROOMS_CATEGORY_ID"), "GUEST_ROOMS_CATEGORY_ID"
        ),
        create_room_hub_channel_id=_parse_opt_int(
            os.getenv("CREATE_ROOM_HUB_CHANNEL_ID") or str(_DEFAULT_CREATE_ROOM_HUB_CHANNEL_ID),
            "CREATE_ROOM_HUB_CHANNEL_ID",
        ),
        create_room_category_id=_parse_opt_int(
            os.getenv("CREATE_ROOM_CATEGORY_ID") or str(_DEFAULT_CREATE_ROOM_CATEGORY_ID),
            "CREATE_ROOM_CATEGORY_ID",
        ),
        no_activities_channel_ids=_parse_int_tuple(
            os.getenv("NO_ACTIVITIES_CHANNEL_IDS"), "NO_ACTIVITIES_CHANNEL_IDS"
        ),
        muted_role_id=_parse_opt_int(os.getenv("MUTED_ROLE_ID"), "MUTED_ROLE_ID"),
        newcomer_role_id=_parse_opt_int(os.getenv("NEWCOMER_ROLE_ID"), "NEWCOMER_ROLE_ID"),
        debater_role_id=_parse_opt_int(os.getenv("DEBATER_ROLE_ID"), "DEBATER_ROLE_ID"),
        advocate_role_id=_parse_opt_int(os.getenv("ADVOCATE_ROLE_ID"), "ADVOCATE_ROLE_ID"),
        orator_role_id=_parse_opt_int(os.getenv("ORATOR_ROLE_ID"), "ORATOR_ROLE_ID"),
        rhetorician_role_id=_parse_opt_int(
            os.getenv("RHETORICIAN_ROLE_ID"), "RHETORICIAN_ROLE_ID"
        ),
        strategist_role_id=_parse_opt_int(
            os.getenv("STRATEGIST_ROLE_ID"), "STRATEGIST_ROLE_ID"
        ),
        veteran_role_id=_parse_opt_int(os.getenv("VETERAN_ROLE_ID"), "VETERAN_ROLE_ID"),
        grandmaster_role_id=_parse_opt_int(
            os.getenv("GRANDMASTER_ROLE_ID"), "GRANDMASTER_ROLE_ID"
        ),
        administrator_role_id=_parse_opt_int(
            os.getenv("ADMINISTRATOR_ROLE_ID"), "ADMINISTRATOR_ROLE_ID"
        ),
        head_moderator_role_id=_parse_opt_int(
            os.getenv("HEAD_MODERATOR_ROLE_ID"), "HEAD_MODERATOR_ROLE_ID"
        ),
        moderator_role_id=_parse_opt_int(os.getenv("MODERATOR_ROLE_ID"), "MODERATOR_ROLE_ID"),
        guest_mod_role_id=_parse_opt_int(os.getenv("GUEST_MOD_ROLE_ID"), "GUEST_MOD_ROLE_ID"),
        topic_of_the_day_role_id=_parse_opt_int(
            os.getenv("TOPIC_OF_THE_DAY_ROLE_ID"), "TOPIC_OF_THE_DAY_ROLE_ID"
        ),
        judge_role_id=_parse_opt_int(os.getenv("JUDGE_ROLE_ID"), "JUDGE_ROLE_ID"),
        chief_adjudicator_role_id=_parse_opt_int(
            os.getenv("CHIEF_ADJUDICATOR_ROLE_ID"), "CHIEF_ADJUDICATOR_ROLE_ID"
        ),
        head_judge_role_id=_parse_opt_int(os.getenv("HEAD_JUDGE_ROLE_ID"), "HEAD_JUDGE_ROLE_ID"),
        timekeeper_role_id=_parse_opt_int(os.getenv("TIMEKEEPER_ROLE_ID"), "TIMEKEEPER_ROLE_ID"),
        fact_checker_role_id=_parse_opt_int(
            os.getenv("FACT_CHECKER_ROLE_ID"), "FACT_CHECKER_ROLE_ID"
        ),
        tournament_director_role_id=_parse_opt_int(
            os.getenv("TOURNAMENT_DIRECTOR_ROLE_ID"), "TOURNAMENT_DIRECTOR_ROLE_ID"
        ),
        coach_role_id=_parse_opt_int(os.getenv("COACH_ROLE_ID"), "COACH_ROLE_ID"),
        mentor_role_id=_parse_opt_int(os.getenv("MENTOR_ROLE_ID"), "MENTOR_ROLE_ID"),
        rank_role_ids=_parse_str_tuple(os.getenv("RANK_ROLE_IDS"))
        or (
            "Newcomer",
            "Debater",
            "Advocate",
            "Orator",
            "Rhetorician",
            "Strategist",
            "Veteran",
            "Grandmaster",
        ),
        topic_interest_role_ids=_parse_str_tuple(os.getenv("TOPIC_INTEREST_ROLE_IDS")),
        specialist_role_ids=_parse_str_tuple(os.getenv("SPECIALIST_ROLE_IDS")),
        moderation_exempt_role_ids=_parse_int_tuple(
            os.getenv("MODERATION_EXEMPT_ROLE_IDS"), "MODERATION_EXEMPT_ROLE_IDS"
        ),
        channel_ids=channel_ids,
        forum_ids=forum_ids,
        channel_overrides=_parse_kv_map(os.getenv("CHANNEL_OVERRIDES")),
        topic_category_forum_map=_parse_kv_map(os.getenv("TOPIC_CATEGORY_FORUM_MAP")),
        channel_name_prefix_strip=_parse_bool(os.getenv("CHANNEL_NAME_PREFIX_STRIP"), True),
        moderation_log_channel_id=mod_log_id,
        warning_log_channel_id=_parse_opt_int(
            os.getenv("WARNING_LOG_CHANNEL_ID"), "WARNING_LOG_CHANNEL_ID"
        ),
        deletion_log_channel_id=_parse_opt_int(
            os.getenv("DELETION_LOG_CHANNEL_ID"), "DELETION_LOG_CHANNEL_ID"
        ),
        mute_log_channel_id=_parse_opt_int(
            os.getenv("MUTE_LOG_CHANNEL_ID"), "MUTE_LOG_CHANNEL_ID"
        ),
        ban_log_channel_id=_parse_opt_int(
            os.getenv("BAN_LOG_CHANNEL_ID"), "BAN_LOG_CHANNEL_ID"
        ),
        language_mod_log_channel_id=_parse_opt_int(
            os.getenv("LANGUAGE_MOD_LOG_CHANNEL_ID"), "LANGUAGE_MOD_LOG_CHANNEL_ID"
        ),
        ai_review_log_channel_id=_parse_opt_int(
            os.getenv("AI_REVIEW_LOG_CHANNEL_ID"), "AI_REVIEW_LOG_CHANNEL_ID"
        ),
        promotion_log_channel_id=_parse_opt_int(
            os.getenv("PROMOTION_LOG_CHANNEL_ID"), "PROMOTION_LOG_CHANNEL_ID"
        ),
        mod_actions_log_channel_id=_parse_opt_int(
            os.getenv("MOD_ACTIONS_LOG_CHANNEL_ID"), "MOD_ACTIONS_LOG_CHANNEL_ID"
        ),
        bot_log_channel_id=_parse_opt_int(
            os.getenv("BOT_LOG_CHANNEL_ID"), "BOT_LOG_CHANNEL_ID"
        ),
        invite_log_channel_id=_parse_opt_int(
            os.getenv("INVITE_LOG_CHANNEL_ID"), "INVITE_LOG_CHANNEL_ID"
        ),
        role_ids=role_ids,
        category_ids=category_ids,
        home_turf_subject_rooms=_parse_id_pairs(
            os.getenv("HOME_TURF_SUBJECT_ROOMS"), "HOME_TURF_SUBJECT_ROOMS"
        ),
        home_turf_viewpoint_rooms=_parse_id_pairs(
            os.getenv("HOME_TURF_VIEWPOINT_ROOMS"), "HOME_TURF_VIEWPOINT_ROOMS"
        ),
        host_applications_channel_id=_parse_opt_int(
            os.getenv("HOST_APPLICATIONS_CHANNEL_ID"), "HOST_APPLICATIONS_CHANNEL_ID"
        ),
        rank_excluded_channel_ids=_parse_int_tuple(
            os.getenv("RANK_EXCLUDED_CHANNEL_IDS"), "RANK_EXCLUDED_CHANNEL_IDS"
        ),
        progression_thresholds=_parse_thresholds(
            os.getenv("PROGRESSION_THRESHOLDS"),
            (0, 10_000, 20_000, 30_000, 40_000, 50_000, 60_000, 70_000),
        ),
        member_milestones_channel_id=_parse_opt_int(
            os.getenv("MEMBER_MILESTONES_CHANNEL_ID"), "MEMBER_MILESTONES_CHANNEL_ID"
        ),
        news_enabled=_parse_bool(os.getenv("NEWS_ENABLED"), True),
        news_channel_id=_parse_opt_int(os.getenv("NEWS_CHANNEL_ID"), "NEWS_CHANNEL_ID"),
        news_role_id=_parse_opt_int(os.getenv("NEWS_ROLE_ID"), "NEWS_ROLE_ID"),
        news_hour_utc=_parse_int(os.getenv("NEWS_HOUR_UTC"), 0, "NEWS_HOUR_UTC"),
        news_stories_per_topic=_parse_int(
            os.getenv("NEWS_STORIES_PER_TOPIC"), 4, "NEWS_STORIES_PER_TOPIC"
        ),
        news_max_age_hours=_parse_int(
            os.getenv("NEWS_MAX_AGE_HOURS"), 24, "NEWS_MAX_AGE_HOURS"
        ),
        news_dedupe_days=_parse_int(os.getenv("NEWS_DEDUPE_DAYS"), 7, "NEWS_DEDUPE_DAYS"),
        news_forum_posts=_parse_bool(os.getenv("NEWS_FORUM_POSTS"), True),
        news_forum_pictures=_parse_bool(os.getenv("NEWS_FORUM_PICTURES"), True),
        welcome_channel_id=_parse_opt_int(
            os.getenv("WELCOME_CHANNEL_ID"), "WELCOME_CHANNEL_ID"
        ),
        server_guide_channel_id=_parse_opt_int(
            os.getenv("SERVER_GUIDE_CHANNEL_ID"), "SERVER_GUIDE_CHANNEL_ID"
        )
        or channel_ids.get("server-guide"),
        english_only_enabled=_parse_bool(os.getenv("ENGLISH_ONLY_ENABLED"), True),
        allowed_language_channel_ids=_parse_int_tuple(
            os.getenv("ALLOWED_LANGUAGE_CHANNEL_IDS"), "ALLOWED_LANGUAGE_CHANNEL_IDS"
        ),
        additional_language_forum_id=_parse_opt_int(
            os.getenv("ADDITIONAL_LANGUAGE_FORUM_ID"), "ADDITIONAL_LANGUAGE_FORUM_ID"
        ),
        additional_language_channel_ids=_parse_int_tuple(
            os.getenv("ADDITIONAL_LANGUAGE_CHANNEL_IDS"), "ADDITIONAL_LANGUAGE_CHANNEL_IDS"
        ),
        moderation_exempt_channel_ids=_parse_int_tuple(
            os.getenv("MODERATION_EXEMPT_CHANNEL_IDS"), "MODERATION_EXEMPT_CHANNEL_IDS"
        ),
        moderation_exempt_category_ids=_parse_int_tuple(
            os.getenv("MODERATION_EXEMPT_CATEGORY_IDS"), "MODERATION_EXEMPT_CATEGORY_IDS"
        ),
        moderation_enabled=_parse_bool(os.getenv("MODERATION_ENABLED"), True),
        ai_moderation_enabled=_parse_bool(os.getenv("AI_MODERATION_ENABLED"), True),
        text_violation_delete_delay_seconds=max(
            0,
            _parse_int(
                os.getenv("TEXT_VIOLATION_DELETE_DELAY_SECONDS"),
                10,
                "TEXT_VIOLATION_DELETE_DELAY_SECONDS",
            ),
        ),
        moderation_confidence_threshold=min(
            1.0,
            max(
                0.0,
                _parse_float(
                    os.getenv("MODERATION_CONFIDENCE_THRESHOLD"),
                    0.85,
                    "MODERATION_CONFIDENCE_THRESHOLD",
                ),
            ),
        ),
        ai_context_window_messages=context_window,
        conduct_requires_direct_target=_parse_bool(
            os.getenv("CONDUCT_REQUIRES_DIRECT_TARGET"), True
        ),
        auto_action_only_direct_threats=_parse_bool(
            os.getenv("AUTO_ACTION_ONLY_DIRECT_THREATS"), True
        ),
        language_detection_use_ai=_parse_bool(os.getenv("LANGUAGE_DETECTION_USE_AI"), True),
        signposts_enabled=_parse_bool(os.getenv("SIGNPOSTS_ENABLED"), True),
        language_min_confidence=min(
            1.0,
            max(
                0.5,
                _parse_float(
                    os.getenv("LANGUAGE_MIN_CONFIDENCE"), 0.90, "LANGUAGE_MIN_CONFIDENCE"
                ),
            ),
        ),
        warnings_before_mute=max(
            1, _parse_int(os.getenv("WARNINGS_BEFORE_MUTE"), 3, "WARNINGS_BEFORE_MUTE")
        ),
        warning_active_minutes=max(
            1,
            _parse_int(
                os.getenv("WARNING_ACTIVE_MINUTES"), 60, "WARNING_ACTIVE_MINUTES"
            ),
        ),
        mute_strikes_before_ban=max(
            1,
            _parse_int(
                os.getenv("MUTE_STRIKES_BEFORE_BAN"), 3, "MUTE_STRIKES_BEFORE_BAN"
            ),
        ),
        promotion_moderation_enabled=_parse_bool(
            os.getenv("PROMOTION_MODERATION_ENABLED"), True
        ),
        own_server_invite_codes=tuple(
            dict.fromkeys(
                [
                    *(c.lower() for c in _parse_str_tuple(os.getenv("OWN_SERVER_INVITE_CODES"))),
                    "jtvkfaesbh",
                ]
            )
        ),
        promotion_exempt_channel_ids=_parse_int_tuple(
            os.getenv("PROMOTION_EXEMPT_CHANNEL_IDS"), "PROMOTION_EXEMPT_CHANNEL_IDS"
        ),
        promotion_exempt_category_ids=_parse_int_tuple(
            os.getenv("PROMOTION_EXEMPT_CATEGORY_IDS"), "PROMOTION_EXEMPT_CATEGORY_IDS"
        ),
        promotion_scan_nicknames=_parse_bool(os.getenv("PROMOTION_SCAN_NICKNAMES"), True),
        promotion_scan_custom_status=_parse_bool(
            os.getenv("PROMOTION_SCAN_CUSTOM_STATUS"), False
        ),
        web_search_max_results=min(
            10,
            max(1, _parse_int(os.getenv("WEB_SEARCH_MAX_RESULTS"), 5, "WEB_SEARCH_MAX_RESULTS")),
        ),
        web_search_extract_articles=min(
            6,
            max(
                0,
                _parse_int(
                    os.getenv("WEB_SEARCH_EXTRACT_ARTICLES"), 3, "WEB_SEARCH_EXTRACT_ARTICLES"
                ),
            ),
        ),
        search_cache_hours=max(
            1, _parse_int(os.getenv("SEARCH_CACHE_HOURS"), 6, "SEARCH_CACHE_HOURS")
        ),
        search_user_cooldown_seconds=max(
            0,
            _parse_int(
                os.getenv("SEARCH_USER_COOLDOWN_SECONDS"),
                60,
                "SEARCH_USER_COOLDOWN_SECONDS",
            ),
        ),
        search_user_daily_cap=max(
            1, _parse_int(os.getenv("SEARCH_USER_DAILY_CAP"), 5, "SEARCH_USER_DAILY_CAP")
        ),
        topic_daily_time_utc=os.getenv("TOPIC_DAILY_TIME_UTC", "00:00").strip() or "00:00",
        topic_weekly_time_utc=os.getenv("TOPIC_WEEKLY_TIME_UTC", "00:00").strip() or "00:00",
        topic_weekly_day=os.getenv("TOPIC_WEEKLY_DAY", "Monday").strip() or "Monday",
        topic_thread_archive_delay_hours=max(
            1,
            _parse_int(
                os.getenv("TOPIC_THREAD_ARCHIVE_DELAY_HOURS"),
                24,
                "TOPIC_THREAD_ARCHIVE_DELAY_HOURS",
            ),
        ),
    )
