from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Set

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if not value or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _parse_optional_int(value: str | None) -> int | None:
    if not value or not value.strip():
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


def _parse_id_set(value: str | None) -> Set[int]:
    ids: Set[int] = set()
    if not value:
        return ids
    for chunk in value.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            ids.add(int(chunk))
        except ValueError:
            continue
    return ids


@dataclass(frozen=True)
class Settings:
    bot_token: str = field(default_factory=lambda: os.getenv("BOT_TOKEN", "").strip())
    bot_username: str = field(default_factory=lambda: os.getenv("BOT_USERNAME", "").strip().lstrip("@"))
    telegram_api_id: int | None = field(
        default_factory=lambda: _parse_optional_int(os.getenv("TELEGRAM_API_ID"))
    )
    telegram_api_hash: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_API_HASH", "").strip()
    )
    mtproto_session_path: Path = field(
        default_factory=lambda: BASE_DIR / os.getenv("MTPROTO_SESSION_PATH", "data/mtproto_bot").strip()
    )
    app_secret: str = field(
        default_factory=lambda: os.getenv("APP_SECRET", "").strip() or secrets.token_urlsafe(48)
    )
    webhook_secret: str = field(
        default_factory=lambda: os.getenv("WEBHOOK_SECRET", "").strip() or "dev-webhook-secret"
    )
    admin_ids: Set[int] = field(default_factory=lambda: _parse_id_set(os.getenv("ADMIN_IDS")))
    required_channel_id: int | None = field(
        default_factory=lambda: _parse_optional_int(os.getenv("REQUIRED_CHANNEL_ID"))
    )
    storage_channel_id: int | None = field(
        default_factory=lambda: _parse_optional_int(os.getenv("STORAGE_CHANNEL_ID"))
    )
    access_mode: str = field(default_factory=lambda: os.getenv("ACCESS_MODE", "hybrid").strip().lower())
    public_app_url: str = field(default_factory=lambda: os.getenv("PUBLIC_APP_URL", "").strip().rstrip("/"))

    init_data_max_age_seconds: int = field(
        default_factory=lambda: _parse_int(os.getenv("INIT_DATA_MAX_AGE_SECONDS"), 86400)
    )
    session_ttl_seconds: int = field(
        default_factory=lambda: _parse_int(os.getenv("SESSION_TTL_SECONDS"), 43200)
    )
    playback_token_ttl_seconds: int = field(
        default_factory=lambda: _parse_int(os.getenv("PLAYBACK_TOKEN_TTL_SECONDS"), 180)
    )
    channel_cache_ttl_seconds: int = field(
        default_factory=lambda: _parse_int(os.getenv("CHANNEL_CACHE_TTL_SECONDS"), 120)
    )
    strict_ip_binding: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("STRICT_IP_BINDING"), False)
    )
    enforce_single_session: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("ENFORCE_SINGLE_SESSION"), True)
    )

    bunny_stream_library_id: str = field(
        default_factory=lambda: os.getenv("BUNNY_STREAM_LIBRARY_ID", "").strip()
    )
    bunny_stream_token_key: str = field(
        default_factory=lambda: os.getenv("BUNNY_STREAM_TOKEN_KEY", "").strip()
    )

    database_path: Path = field(
        default_factory=lambda: BASE_DIR / os.getenv("DATABASE_PATH", "data/miniapp.db").strip()
    )
    demo_mode: bool = field(default_factory=lambda: _parse_bool(os.getenv("DEMO_MODE"), False))

    @property
    def telegram_configured(self) -> bool:
        return bool(self.bot_token and not self.bot_token.startswith("123456789:REPLACE"))

    @property
    def mtproto_configured(self) -> bool:
        return bool(self.telegram_configured and self.telegram_api_id and self.telegram_api_hash)


settings = Settings()
