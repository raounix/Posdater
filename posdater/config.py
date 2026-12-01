"""Paths and credentials.

Every path here is absolute and derived from this file's location, so the app
behaves identically no matter what the current working directory is (systemd,
cron, or a shell in any subdirectory).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DB_PATH = Path(os.environ.get("POSDATER_DB") or ROOT / "db" / "posdater.sqlite3")
TELEGRAM_CONFIG = Path(
    os.environ.get("POSDATER_TELEGRAM_CONFIG") or ROOT / "env_files" / "telegram.json"
)
LEGACY_MEDIUM_JSON = ROOT / "db" / "medium.json"
LEGACY_BLOGS_JSON = ROOT / "db" / "blogs.json"

# Network
HTTP_TIMEOUT = float(os.environ.get("POSDATER_HTTP_TIMEOUT", "15"))
HTTP_WORKERS = int(os.environ.get("POSDATER_HTTP_WORKERS", "4"))
USER_AGENT = "Posdater/2.0 (+https://github.com/raounix/Posdater)"

# Seconds between Telegram messages. The API caps a channel at ~20/minute.
SEND_INTERVAL = float(os.environ.get("POSDATER_SEND_INTERVAL", "3"))

# When you follow a new source, treat the posts already in its feed as read?
# Default yes, so following a busy tag does not dump its backlog on you. Set
# POSDATER_SEED_NEW_SOURCES=0 if you would rather read that backlog yourself.
SEED_NEW_SOURCES = os.environ.get("POSDATER_SEED_NEW_SOURCES", "1") not in ("0", "false", "no")

# Posts older than this are never sent -- they are marked delivered and
# skipped. 0 disables the cutoff. Guards against a large backlog (a fresh
# migration, or a bot that was down for a week) turning into an hour of
# back-to-back Telegram messages.
MAX_POST_AGE_DAYS = int(os.environ.get("POSDATER_MAX_POST_AGE_DAYS", "0"))

# Warn when this many posts are queued; the backlog is probably not something
# you actually want delivered one by one.
BACKLOG_WARN_AT = int(os.environ.get("POSDATER_BACKLOG_WARN_AT", "100"))

# How many sources a single pass checks. 0 means "all of them". Setting this
# below your source count spreads the load: pair it with a shorter poll
# interval so each source is still visited about as often, while the host sees
# a trickle of requests instead of one burst (which is what earns a 429).
BATCH_SIZE = int(os.environ.get("POSDATER_BATCH_SIZE", "0"))

# "each" sends one Telegram message per post; "digest" rolls everything queued
# into a few list messages instead -- one notification per run, not fifty.
DELIVERY_MODE = os.environ.get("POSDATER_DELIVERY_MODE", "each").strip().lower()

# How often the bot polls, in seconds.
POLL_INTERVAL = int(os.environ.get("POSDATER_POLL_INTERVAL", "3600"))


class ConfigError(RuntimeError):
    """Raised when required credentials are missing or malformed."""


def telegram_credentials() -> tuple[str, str]:
    """Return ``(token, chat_id)``.

    Environment variables win over the JSON file so the bot can run in a
    container or a systemd unit without a secrets file on disk.
    """
    token = os.environ.get("TELEGRAM_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if token and chat_id:
        return token, chat_id

    if not TELEGRAM_CONFIG.exists():
        example = ROOT / "env_files" / "telegram.json.example"
        raise ConfigError(
            "No Telegram credentials. Either set TELEGRAM_TOKEN and "
            f"TELEGRAM_CHAT_ID, or create {TELEGRAM_CONFIG} (template: {example})."
        )

    try:
        data = json.loads(TELEGRAM_CONFIG.read_text(encoding="utf-8"))
        section = data["telegram"]
        token = token or section["token"]
        chat_id = chat_id or str(section["channel_id"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise ConfigError(f"{TELEGRAM_CONFIG} is malformed: {exc}") from exc

    if not token or token.startswith("Your Bot"):
        raise ConfigError(f"{TELEGRAM_CONFIG} still holds the placeholder token.")
    return token, chat_id
