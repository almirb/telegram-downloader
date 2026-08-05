"""Loads Telegram credentials and download settings from the .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DOWNLOAD_DIR = PROJECT_ROOT / "downloads"
SESSIONS_DIR = PROJECT_ROOT / "sessions"
DEFAULT_CONCURRENCY = 3


class ConfigError(RuntimeError):
    """Credentials are missing or invalid."""


@dataclass(frozen=True)
class Settings:
    api_id: int
    api_hash: str
    bot_token: str | None
    session_path: Path
    concurrency: int = DEFAULT_CONCURRENCY


def load_settings(session_name: str = "telegram-downloader") -> Settings:
    load_dotenv(PROJECT_ROOT / ".env")

    raw_api_id = os.getenv("TELEGRAM_API_ID", "").strip()
    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip() or None

    if not raw_api_id or not api_hash:
        raise ConfigError(
            "TELEGRAM_API_ID and TELEGRAM_API_HASH not found. "
            f"Copy {PROJECT_ROOT / '.env.example'} to .env and fill in the credentials "
            "you get from https://my.telegram.org."
        )

    try:
        api_id = int(raw_api_id)
    except ValueError as exc:
        raise ConfigError(f"TELEGRAM_API_ID must be numeric, got: {raw_api_id!r}") from exc

    raw_concurrency = os.getenv("DOWNLOAD_CONCURRENCY", "").strip() or str(DEFAULT_CONCURRENCY)
    try:
        concurrency = int(raw_concurrency)
    except ValueError as exc:
        raise ConfigError(
            f"DOWNLOAD_CONCURRENCY must be an integer, got: {raw_concurrency!r}"
        ) from exc
    if concurrency < 1:
        raise ConfigError(f"DOWNLOAD_CONCURRENCY must be at least 1, got: {concurrency}")

    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    return Settings(
        api_id=api_id,
        api_hash=api_hash,
        bot_token=bot_token,
        session_path=SESSIONS_DIR / session_name,
        concurrency=concurrency,
    )
