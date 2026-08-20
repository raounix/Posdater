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

MAX_ATTEMPTS = 4


class DeliveryError(RuntimeError):
    """A message could not be delivered after all retries."""


class AmbiguousDelivery(DeliveryError):
    """The message may or may not have reached the channel.

    Raised when Telegram accepted the request but the reply never arrived.
    Callers should mark the post delivered rather than retry: a duplicate in
    the channel is worse than a post that might have been missed, and there is
    no way to ask Telegram which happened.
    """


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

    def _call(self, method: str, payload: dict, timeout: float | None = None) -> dict:
        response = self._session.post(
            API.format(token=self._token, method=method),
            json=payload,
            timeout=timeout or config.HTTP_TIMEOUT,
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

    def send(self, text: str, reply_markup: dict | None = None) -> None:
        """Send one message, retrying on rate limits and transient failures."""
        delay = 2.0
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                self._call("sendMessage", payload)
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
            except requests.ReadTimeout as exc:
                # The request reached Telegram; only the reply went missing. It
                # may well have posted to the channel already, and sendMessage
                # has no idempotency key -- retrying is how you get the same
                # post twice. Treat it as delivered-unknown and move on.
                raise AmbiguousDelivery(
                    f"no reply from Telegram after the message was sent: {exc}"
                ) from exc
            except requests.RequestException as exc:
                # Connection refused, DNS failure, TLS error: the request never
                # landed, so a retry cannot duplicate anything.
                if attempt == MAX_ATTEMPTS:
                    raise DeliveryError(f"network failure: {exc}") from exc
                log.warning("Telegram network error: %s -- retrying in %ss", exc, delay)
                time.sleep(delay)
                delay *= 2

    def send_post(self, post: Post, source_label: str | None = None) -> None:
        markup = None
        if post.row_id is not None:
            # callback_data is capped at 64 bytes, hence the row id rather than
            # the guid. Tapping this is what closes the loop between reading in
            # Telegram and the post still showing as unread in the web UI.
            markup = {"inline_keyboard": [[
                {"text": "✓ Mark read", "callback_data": f"r:{post.row_id}"},
            ]]}
        self.send(format_post(post, source_label), reply_markup=markup)

    # ------------------------------------------------------------- callbacks

    def poll_once(self, offset: int | None, timeout: int = 25) -> tuple[list[dict], int | None]:
        """Long-poll for callback taps.

        Returns ``(callback_queries, next_offset)``. Telegram only drops an
        update once you acknowledge it with a higher offset, so the caller
        persists ``next_offset`` and a restart never replays or loses a tap.
        """
        payload = {"timeout": timeout, "allowed_updates": ["callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        try:
            updates = self._call("getUpdates", payload, timeout=timeout + 10)
        except TelegramAPIError as exc:
            raise DeliveryError(str(exc)) from exc

        queries, highest = [], offset
        for update in updates:
            highest = update["update_id"] + 1
            if "callback_query" in update:
                queries.append(update["callback_query"])
        return queries, highest

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        """Clear the spinner on the tapped button."""
        try:
            self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})
        except TelegramAPIError as exc:
            log.warning("answerCallbackQuery failed: %s", exc)

    def strike_message(self, chat_id, message_id: int) -> None:
        """Drop the button and grey the message, so the chat shows what is done."""
        try:
            self._call("editMessageReplyMarkup", {
                "chat_id": chat_id, "message_id": message_id,
                "reply_markup": {"inline_keyboard": [[{"text": "✓ read", "callback_data": "noop"}]]},
            })
        except TelegramAPIError as exc:
            log.debug("editMessageReplyMarkup failed: %s", exc)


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
