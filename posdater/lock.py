"""An exclusive lock so only one delivery runs at a time.

Without it, a systemd timer firing while you are in the interactive menu means
both processes read the same ``delivered=0`` rows and send every one of them
twice. The flag is only written *after* a send succeeds, so the read-then-send
window is wide open -- seconds per message, minutes for a batch.

A file lock rather than a row in SQLite: it is released by the kernel when the
process dies, so a killed run cannot leave delivery wedged.
"""

from __future__ import annotations

import fcntl
import os
from contextlib import contextmanager
from pathlib import Path

from . import config


class AlreadyRunning(RuntimeError):
    """Another process holds the delivery lock."""


@contextmanager
def delivery_lock(path: Path | str | None = None, wait: bool = False):
    """Hold the delivery lock for the duration of the block.

    Non-blocking by default: a scheduled run that collides with a manual one
    should step aside and let the next tick handle it, not queue up behind it.
    """
    lock_path = Path(path or f"{config.DB_PATH}.delivery.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        flags = fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB
        try:
            fcntl.flock(handle, flags)
        except OSError as exc:
            raise AlreadyRunning(
                "Another Posdater delivery is already running. Skipping this one "
                "so nothing is sent twice."
            ) from exc
        try:
            os.ftruncate(handle, 0)
            os.write(handle, str(os.getpid()).encode())
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        os.close(handle)
