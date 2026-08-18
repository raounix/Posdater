"""A single background refresh job with observable progress.

The web UI cannot block for the length of a full fetch -- with 30+ Medium
sources and per-host throttling that is a minute or more. So the request starts
a job and returns immediately; the page polls for progress and shows posts as
they land.
"""

from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass, field

from . import service
from .store import Store

MAX_TRACKED_POSTS = 300


@dataclass
class JobState:
    running: bool = False
    done: int = 0
    total: int = 0
    new: int = 0
    fetched: int = 0
    current: str = ""
    errors: list[str] = field(default_factory=list)
    # Posts found so far this run, newest first, so a watcher can show them
    # while the pass is still going. Capped so a big first run stays bounded.
    new_posts: list[dict] = field(default_factory=list)
    started_at: float = 0.0
    finished_at: float = 0.0
    summary: str = ""

    def as_dict(self) -> dict:
        data = asdict(self)
        data["elapsed"] = round(
            (self.finished_at or time.monotonic()) - self.started_at, 1
        ) if self.started_at else 0.0
        data.pop("started_at")
        data.pop("finished_at")
        return data


class RefreshJob:
    """At most one refresh at a time; a second request just watches the first."""

    def __init__(self, store: Store) -> None:
        self._store = store
        self._lock = threading.Lock()
        self._state = JobState()
        self._thread: threading.Thread | None = None

    @property
    def state(self) -> dict:
        with self._lock:
            return self._state.as_dict()

    def start(self, batch: int | None = None) -> tuple[bool, dict]:
        """Returns ``(started, state)``. ``started`` is False if one was already running."""
        with self._lock:
            if self._state.running:
                return False, self._state.as_dict()
            self._state = JobState(running=True, started_at=time.monotonic())
            state = self._state
        self._thread = threading.Thread(target=self._run, args=(batch,), daemon=True)
        self._thread.start()
        return True, state.as_dict()

    def _on_progress(self, event) -> None:
        with self._lock:
            self._state.done = event.done
            self._state.total = event.total
            self._state.current = event.source.display
            self._state.fetched += event.found
            if not event.ok:
                self._state.errors.append(f"{event.source.display}: {event.error}")

    def _on_new(self, posts) -> None:
        with self._lock:
            for post in reversed(posts):
                if len(self._state.new_posts) >= MAX_TRACKED_POSTS:
                    break
                self._state.new_posts.insert(0, {
                    "guid": post.guid, "title": post.title, "url": post.url,
                    "author": post.author, "published": post.published,
                    "source_id": post.source_id,
                })
            self._state.new = len(self._state.new_posts)

    def _run(self, batch: int | None) -> None:
        try:
            report = service.refresh(self._store, batch=batch,
                                     on_progress=self._on_progress, on_new=self._on_new)
            summary, new = report.summary(), report.new
        except Exception as exc:  # noqa: BLE001 - surface it in the UI, never crash the app
            summary, new = f"failed: {exc}", 0
            with self._lock:
                self._state.errors.append(str(exc))
        with self._lock:
            self._state.running = False
            self._state.new = max(new, len(self._state.new_posts))
            self._state.summary = summary
            self._state.finished_at = time.monotonic()
            self._state.current = ""
