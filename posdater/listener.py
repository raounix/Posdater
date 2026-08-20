"""Handle taps on the "Mark read" button attached to delivered posts.

Without this the loop is open: you read a post in Telegram, but the database
never hears about it, so the web UI keeps showing it as unread forever.

Runs as its own long-poll process. It is deliberately separate from delivery --
delivery is a short job on a timer, while receiving taps needs something that
stays connected.
"""

from __future__ import annotations

import logging

from .notify import DeliveryError, TelegramNotifier
from .store import Store

log = logging.getLogger(__name__)

OFFSET_KEY = "telegram_update_offset"


def handle_callback(store: Store, notifier: TelegramNotifier, query: dict) -> str | None:
    """Act on one callback. Returns the post title if something was marked read."""
    data = (query.get("data") or "").strip()
    callback_id = query.get("id", "")

    if not data.startswith("r:"):
        notifier.answer_callback(callback_id)
        return None

    try:
        row_id = int(data[2:])
    except ValueError:
        notifier.answer_callback(callback_id, "Unrecognised button.")
        return None

    title = store.mark_read_by_row(row_id)
    if title is None:
        notifier.answer_callback(callback_id, "That post is no longer in the database.")
        return None

    notifier.answer_callback(callback_id, "Marked read")
    message = query.get("message") or {}
    chat = (message.get("chat") or {}).get("id")
    if chat and message.get("message_id"):
        notifier.strike_message(chat, message["message_id"])
    return title


def poll_forever(store: Store, notifier: TelegramNotifier, should_stop=None,
                 timeout: int = 25) -> int:
    """Long-poll until ``should_stop()`` returns True. Returns taps handled."""
    raw = store.get_meta(OFFSET_KEY)
    offset = int(raw) if raw and raw.isdigit() else None
    handled = 0
    backoff = 5

    log.info("Listening for Mark-read taps (offset=%s).", offset)
    while not (should_stop and should_stop()):
        try:
            queries, next_offset = notifier.poll_once(offset, timeout=timeout)
            backoff = 5
        except DeliveryError as exc:
            log.warning("getUpdates failed: %s -- retrying in %ss", exc, backoff)
            if should_stop:
                # Sleep in slices so a shutdown signal is not held up.
                import time
                deadline = time.monotonic() + backoff
                while not should_stop() and time.monotonic() < deadline:
                    time.sleep(0.5)
            backoff = min(120, backoff * 2)
            continue

        for query in queries:
            title = handle_callback(store, notifier, query)
            if title:
                handled += 1
                log.info("Marked read from Telegram: %s", title[:70])

        # Persist only after the batch is handled: a crash mid-batch replays it
        # rather than dropping it, and marking read twice is harmless.
        if next_offset is not None and next_offset != offset:
            offset = next_offset
            store.set_meta(OFFSET_KEY, offset)
    return handled
