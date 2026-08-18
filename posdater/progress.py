"""Terminal progress display for feed fetching.

Renders a single self-updating line on a TTY, and plain one-line-per-source
output when piped to a file or a systemd journal.
"""

from __future__ import annotations

import shutil
import sys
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
