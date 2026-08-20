#!/usr/bin/env python3
"""Long-running Telegram sender.

Fixes the two defects of the previous loop:

* the feed check now happens on *every* iteration. Before, ``update_articles``
  ran once at import and the loop re-sent that same frozen list forever, so a
  genuinely new post was never fetched.
* the sleep lives in ``finally``. Before it sat inside the ``try`` next to a
  bare ``except: pass``, so any raised error skipped the sleep and the loop
  hammered the Telegram API with no delay at all.

Prefer ``--once`` behind a systemd timer over running this as a daemon; see
linux_services/. The daemon mode is kept for convenience.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from posdater import config, service  # noqa: E402
from posdater.config import ConfigError  # noqa: E402
from posdater.lock import AlreadyRunning  # noqa: E402
from posdater.notify import ConsoleNotifier, TelegramNotifier  # noqa: E402
from posdater.store import Store  # noqa: E402

log = logging.getLogger("posdater.bot")

_stop = False


def _handle_signal(signum, _frame) -> None:
    global _stop
    _stop = True
    log.info("Received %s; finishing the current cycle then exiting.", signal.Signals(signum).name)


def cycle(store: Store, notifier, batch: int | None = None) -> None:
    try:
        report = service.run_once(store, notifier, batch=batch)
    except AlreadyRunning as exc:
        # A manual run is in progress. Standing down is correct: the next tick
        # picks up whatever is left, and nothing gets sent twice.
        log.info("%s", exc)
        return
    log.info("Cycle complete: %s", report.summary())
    for name, error in report.failed_feeds:
        log.warning("feed %s: %s", name, error)
    for name, error in report.failed_sends:
        log.error("send %r: %s", name, error)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="run a single cycle and exit")
    parser.add_argument("--dry-run", action="store_true", help="print instead of sending")
    parser.add_argument("--interval", type=int, default=config.POLL_INTERVAL,
                        help="seconds between cycles in daemon mode")
    parser.add_argument("--batch", type=int, default=None, metavar="N",
                        help="check only the N least-recently-checked sources per cycle")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    store = Store()
    try:
        notifier = ConsoleNotifier() if args.dry_run else TelegramNotifier()
    except ConfigError as exc:
        log.error("%s", exc)
        return 2

    if args.once:
        cycle(store, notifier, batch=args.batch)
        return 0

    log.info("Starting; polling every %ss. Database: %s", args.interval, store.path)
    failures = 0
    while not _stop:
        delay = args.interval
        try:
            cycle(store, notifier, batch=args.batch)
            failures = 0
        except Exception:  # noqa: BLE001 - a daemon must survive any single cycle
            failures += 1
            # Back off so a persistent outage does not mean a request every
            # interval, but never faster than the normal cadence.
            delay = min(args.interval, 60 * 2 ** min(failures, 5))
            log.exception("Cycle failed (%s consecutive); next attempt in %ss.", failures, delay)
        finally:
            # Always sleep, even on the error path.
            deadline = time.monotonic() + delay
            while not _stop and time.monotonic() < deadline:
                time.sleep(min(5, deadline - time.monotonic()))

    log.info("Stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
