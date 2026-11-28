"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True, slots=True)
class Config:
    """Runtime configuration for the Discord bot."""

    token: str
    guild_id: int | None
    db_path: Path
    log_level: str


def load_config(env_file: str | Path | None = None) -> Config:
    """Load and validate configuration from .env and process environment."""
    load_dotenv(dotenv_path=env_file, override=False)

    token = os.getenv("TOKEN", "").strip()
    if not token:
        raise RuntimeError(
            "Missing Discord bot token. Set TOKEN in .env or environment variables."
        )

    raw_guild_id = os.getenv("GUILD_ID", "").strip()
    guild_id: int | None = None
    if raw_guild_id:
        if not raw_guild_id.isdigit():
            raise RuntimeError(f"Invalid GUILD_ID '{raw_guild_id}': expected integer ID.")
        guild_id = int(raw_guild_id)

    db_path = Path(os.getenv("DB_PATH", "data/debate_bot.db").strip() or "data/debate_bot.db")
    log_level = os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO"

    return Config(
        token=token,
        guild_id=guild_id,
        db_path=db_path,
        log_level=log_level,
    )
