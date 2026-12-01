"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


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


def _parse_float(raw: str | None, default: float, name: str) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"Invalid {name} '{raw}': expected float.") from exc


@dataclass(frozen=True, slots=True)
class Config:
    """Runtime configuration for the Discord bot and AI moderation system."""

    token: str
    guild_id: int | None = None
    db_path: Path = Path("data/debate_bot.db")
    log_level: str = "INFO"

    # Groq API & model configuration
    groq_api_key: str = ""
    groq_text_model: str = "openai/gpt-oss-120b"
    groq_safety_model: str = "openai/gpt-oss-safeguard-20b"
    groq_vision_model: str = "qwen/qwen3.8-27b"

    # Moderation & escalation defaults
    moderation_log_channel_id: int | None = None
    moderation_enabled: bool = True
    ai_moderation_enabled: bool = True
    warnings_before_mute: int = 3
    mutes_before_ban: int = 3
    first_mute_duration_hours: int = 24
    max_mute_duration_hours: int = 48
    moderation_confidence_threshold: float = 0.85
    ai_context_window_messages: int = 15


def load_config(env_file: str | Path | None = None) -> Config:
    """Load and validate configuration from .env and process environment."""
    load_dotenv(dotenv_path=env_file, override=False)

    token = (os.getenv("TOKEN") or os.getenv("DISCORD_BOT_TOKEN") or "").strip()
    if not token:
        raise RuntimeError(
            "Missing Discord bot token. Set TOKEN or DISCORD_BOT_TOKEN in .env or environment variables."
        )

    raw_guild_id = os.getenv("GUILD_ID", "").strip()
    guild_id: int | None = None
    if raw_guild_id:
        if not raw_guild_id.isdigit():
            raise RuntimeError(f"Invalid GUILD_ID '{raw_guild_id}': expected integer ID.")
        guild_id = int(raw_guild_id)

    raw_mod_log_id = os.getenv("MODERATION_LOG_CHANNEL_ID", "").strip()
    mod_log_channel_id: int | None = None
    if raw_mod_log_id:
        if not raw_mod_log_id.isdigit():
            raise RuntimeError(
                f"Invalid MODERATION_LOG_CHANNEL_ID '{raw_mod_log_id}': expected integer ID."
            )
        mod_log_channel_id = int(raw_mod_log_id)

    db_path = Path(os.getenv("DB_PATH", "data/debate_bot.db").strip() or "data/debate_bot.db")
    log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"

    return Config(
        token=token,
        guild_id=guild_id,
        db_path=db_path,
        log_level=log_level,
        groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
        groq_text_model=(
            os.getenv("GROQ_TEXT_MODEL", "openai/gpt-oss-120b").strip()
            or "openai/gpt-oss-120b"
        ),
        groq_safety_model=(
            os.getenv("GROQ_SAFETY_MODEL", "openai/gpt-oss-safeguard-20b").strip()
            or "openai/gpt-oss-safeguard-20b"
        ),
        groq_vision_model=(
            os.getenv("GROQ_VISION_MODEL", "qwen/qwen3.8-27b").strip()
            or "qwen/qwen3.8-27b"
        ),
        moderation_log_channel_id=mod_log_channel_id,
        moderation_enabled=_parse_bool(os.getenv("MODERATION_ENABLED"), True),
        ai_moderation_enabled=_parse_bool(os.getenv("AI_MODERATION_ENABLED"), True),
        warnings_before_mute=max(
            1, _parse_int(os.getenv("WARNINGS_BEFORE_MUTE"), 3, "WARNINGS_BEFORE_MUTE")
        ),
        mutes_before_ban=max(
            1, _parse_int(os.getenv("MUTES_BEFORE_BAN"), 3, "MUTES_BEFORE_BAN")
        ),
        first_mute_duration_hours=max(
            1,
            _parse_int(
                os.getenv("FIRST_MUTE_DURATION_HOURS"), 24, "FIRST_MUTE_DURATION_HOURS"
            ),
        ),
        max_mute_duration_hours=max(
            1,
            _parse_int(
                os.getenv("MAX_MUTE_DURATION_HOURS"), 48, "MAX_MUTE_DURATION_HOURS"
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
        ai_context_window_messages=max(
            5,
            min(
                40,
                _parse_int(
                    os.getenv("AI_CONTEXT_WINDOW_MESSAGES"),
                    15,
                    "AI_CONTEXT_WINDOW_MESSAGES",
                ),
            ),
        ),
    )
