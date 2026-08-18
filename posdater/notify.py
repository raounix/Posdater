"""Delivering posts to Telegram.

This talks to the Bot API over plain HTTP with ``requests``. The previous
implementation pulled in ``python-telegram-bot`` and an asyncio event loop to
make a single ``sendMessage`` call; doing it directly removes the dependency,
removes the event loop, and lets us honour the ``retry_after`` value that the
API actually returns instead of guessing with a hardcoded sleep.
"""

from __future__ import annotations

import html
import logging
import time

import requests

from . import config
from .feeds import Post

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"

# Telegram caps messages to a channel at roughly 20/minute.
SEND_INTERVAL = 3.0
MAX_ATTEMPTS = 4


class DeliveryError(RuntimeError):
    """A message could not be delivered after all retries."""


def format_post(post: Post, source_label: str | None = None) -> str:
    """Render a post as Telegram HTML: a titled link, plus author and origin."""
    parts = [f'<a href="{html.escape(post.url, quote=True)}">{html.escape(post.title)}</a>']
    meta = []
    if post.author:
        meta.append(html.escape(post.author))
    if source_label:
        meta.append(html.escape(source_label))
    if meta:
        parts.append(" · ".join(meta))
    return "\n".join(parts)


class TelegramNotifier:
    def __init__(self, token: str | None = None, chat_id: str | None = None) -> None:
        if token is None or chat_id is None:
            token, chat_id = config.telegram_credentials()
        self._token = token
        self._chat_id = chat_id
        self._session = requests.Session()

    def _call(self, method: str, payload: dict) -> dict:
        response = self._session.post(
            API.format(token=self._token, method=method),
            json=payload,
            timeout=config.HTTP_TIMEOUT,
        )
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not body.get("ok"):
            description = body.get("description", f"HTTP {response.status_code}")
            retry_after = (body.get("parameters") or {}).get("retry_after")
            raise TelegramAPIError(description, retry_after, response.status_code)
        return body["result"]

    def check(self) -> str:
        """Verify the token. Returns the bot username."""
        return self._call("getMe", {}).get("username", "?")

    def send(self, text: str) -> None:
        """Send one message, retrying on rate limits and transient failures."""
        delay = 2.0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                self._call(
                    "sendMessage",
                    {
                        "chat_id": self._chat_id,
                        "text": text,
                        "parse_mode": "HTML",
                        "disable_web_page_preview": False,
                    },
                )
                return
            except TelegramAPIError as exc:
                if not exc.retryable or attempt == MAX_ATTEMPTS:
                    raise DeliveryError(str(exc)) from exc
                # Honour the API's own backoff when it gives us one.
                wait = exc.retry_after if exc.retry_after is not None else delay
                log.warning("Telegram: %s -- retrying in %ss (attempt %s/%s)",
                            exc, wait, attempt, MAX_ATTEMPTS)
                time.sleep(wait)
                delay *= 2
            except requests.RequestException as exc:
                if attempt == MAX_ATTEMPTS:
                    raise DeliveryError(f"network failure: {exc}") from exc
                log.warning("Telegram network error: %s -- retrying in %ss", exc, delay)
                time.sleep(delay)
                delay *= 2

    def send_post(self, post: Post, source_label: str | None = None) -> None:
        self.send(format_post(post, source_label))


class TelegramAPIError(RuntimeError):
    def __init__(self, description: str, retry_after: int | None, status: int) -> None:
        super().__init__(description)
        self.retry_after = retry_after
        self.status = status

    @property
    def retryable(self) -> bool:
        # 429 = flood control, 5xx = Telegram's problem. 4xx otherwise means a
        # bad token or chat id, which retrying will never fix.
        return self.status == 429 or self.status >= 500


class ConsoleNotifier:
    """Prints instead of sending -- used by the CLI and by ``--dry-run``."""

    def send_post(self, post: Post, source_label: str | None = None) -> None:
        origin = f"  [{source_label}]" if source_label else ""
        print(f"  • {post.title}\n    {post.url}{origin}")

    def check(self) -> str:
        return "console"
