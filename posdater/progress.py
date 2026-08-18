"""Terminal progress display for feed fetching.

Renders a single self-updating line on a TTY, and plain one-line-per-source
output when piped to a file or a systemd journal.
"""

from __future__ import annotations

import itertools
import shutil
import sys
import threading
import time


class TerminalProgress:
    """Call the instance with a :class:`~posdater.feeds.FetchProgress`."""

    SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, stream=None, enabled: bool | None = None) -> None:
        self.stream = stream or sys.stderr
        self.tty = self.stream.isatty() if enabled is None else enabled
        self.started = time.monotonic()
        self.new_posts = 0
        self.errors = 0
        self._width = 0

    def __call__(self, event) -> None:
        if not event.ok:
            self.errors += 1
        if self.tty:
            self._render_line(event)
        elif not event.ok:
            print(f"  ! {event.source.display}: {event.error}", file=self.stream, flush=True)

    def _render_line(self, event) -> None:
        columns = shutil.get_terminal_size((80, 20)).columns
        frac = event.done / event.total if event.total else 1.0
        bar_width = max(10, min(24, columns - 52))
        filled = int(bar_width * frac)
        bar = "━" * filled + "┈" * (bar_width - filled)
        spin = self.SPINNER[event.done % len(self.SPINNER)]
        mark = "✓" if event.ok else "✗"
        label = event.source.value
        room = max(8, columns - bar_width - 34)
        if len(label) > room:
            label = label[: room - 1] + "…"
        found = f"  +{self.new_posts} new" if self.new_posts else ""
        line = (f"  {spin} [{bar}] {event.done:>3}/{event.total}  "
                f"{mark} {label}{found}")
        pad = max(0, self._width - len(line))
        self._width = len(line)
        print(f"\r{line}{' ' * pad}", end="", file=self.stream, flush=True)

    def on_new(self, posts) -> None:
        """Pass this as ``on_new`` so the counter climbs during the pass."""
        self.new_posts += len(posts)

    def finish(self, summary: str = "") -> None:
        if self.tty and self._width:
            print(f"\r{' ' * self._width}\r", end="", file=self.stream, flush=True)
        elapsed = time.monotonic() - self.started
        if summary:
            print(f"{summary} in {elapsed:.1f}s", file=self.stream, flush=True)


class Spinner:
    """Spinner for a blocking call with no measurable progress.

    Used by ``add``, which makes a single feed request that may sit through a
    couple of rate-limit retries. Silent when stderr is not a terminal.
    """

    def __init__(self, message: str, stream=None) -> None:
        self.message = message
        self.stream = stream or sys.stderr
        self.tty = self.stream.isatty()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "Spinner":
        if not self.tty:
            print(f"{self.message}...", file=self.stream, flush=True)
            return self
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)

    def _spin(self) -> None:
        for frame in itertools.cycle(TerminalProgress.SPINNER):
            if self._stop.is_set():
                break
            print(f"\r  {frame} {self.message}", end="", file=self.stream, flush=True)
            self._stop.wait(0.08)
        print(f"\r{' ' * (len(self.message) + 6)}\r", end="", file=self.stream, flush=True)


class SendProgress:
    """Progress for the Telegram delivery loop.

    Pass the instance as ``on_send``. Delivery is deliberately slow -- one
    message every few seconds to stay under the channel rate limit -- so this
    also counts down the wait rather than leaving the terminal blank.
    """

    def __init__(self, stream=None, enabled: bool | None = None) -> None:
        self.stream = stream or sys.stderr
        self.tty = self.stream.isatty() if enabled is None else enabled
        self.sent = 0
        self.failed = 0
        self._width = 0

    def __call__(self, done: int, total: int, post, error: str | None) -> None:
        if error:
            self.failed += 1
        else:
            self.sent += 1
        if not self.tty:
            state = "sent" if not error else f"FAILED ({error})"
            print(f"  [{done}/{total}] {state}: {post.title[:70]}", file=self.stream, flush=True)
            return
        columns = shutil.get_terminal_size((80, 20)).columns
        mark = "✓" if not error else "✗"
        title = post.title
        room = max(12, columns - 26)
        if len(title) > room:
            title = title[: room - 1] + "…"
        line = f"  {mark} sending {done}/{total}  {title}"
        pad = max(0, self._width - len(line))
        self._width = len(line)
        print(f"\r{line}{' ' * pad}", end="", file=self.stream, flush=True)

    def finish(self) -> None:
        if self.tty and self._width:
            print(f"\r{' ' * self._width}\r", end="", file=self.stream, flush=True)
