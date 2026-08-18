"""Import the pre-2.0 JSON files into the SQLite store.

Three legacy shapes existed, and two of them disagreed with each other:

* ``db/medium.json``  (CLI + bot)  ``{"accounts": {"@u": [md5...]}, "topics": {...}}``
* ``api/medium.json`` (web UI)     ``{"accounts": ["@u"], "topics": ["tag"]}``
* ``db/blogs.json``                ``{"urls": ["https://..."]}``

Only the *subscriptions* carry over. The old read-markers were md5 hashes of
post titles, which cannot be mapped onto feed guids, so every migrated source is
seeded from its current feed instead: you keep who you follow, and you do not
get a few hundred old posts pushed at you on the first run.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from . import config
from .feeds import FeedError, discover_feed_url
from .service import refresh
from .sources import MEDIUM_TAG, MEDIUM_USER, RSS, InvalidSource, normalize
from .store import Store

log = logging.getLogger(__name__)


def _load(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        log.warning("Skipping %s: %s", path, exc)
        return None


def _entries(section) -> list[tuple[str, set[str]]]:
    """Reduce either legacy shape to ``(identifier, read-markers)`` pairs.

    The CLI/bot format mapped each name to its list of md5 title hashes; the web
    UI format was a bare list with no read state at all.
    """
    if isinstance(section, dict):
        return [
            (name, set(marks) if isinstance(marks, list) else set())
            for name, marks in section.items()
        ]
    if isinstance(section, list):
        return [(v, set()) for v in section if isinstance(v, str)]
    return []


def discover() -> list[tuple[str, str, set[str]]]:
    """Collect ``(kind, value, read-markers)`` from every legacy file present."""
    found: list[tuple[str, str, set[str]]] = []
    for path in (config.LEGACY_MEDIUM_JSON, config.ROOT / "api" / "medium.json"):
        data = _load(path)
        if not data:
            continue
        log.info("Reading %s", path)
        found += [(MEDIUM_USER, v, m) for v, m in _entries(data.get("accounts"))]
        found += [(MEDIUM_TAG, v, m) for v, m in _entries(data.get("topics"))]

    blogs = _load(config.LEGACY_BLOGS_JSON)
    if blogs:
        log.info("Reading %s", config.LEGACY_BLOGS_JSON)
        found += [(RSS, url, set()) for url, _ in _entries(blogs.get("urls"))]

    # Merge duplicates across files, unioning their read markers.
    merged: dict[tuple[str, str], set[str]] = {}
    for kind, value, marks in found:
        merged.setdefault((kind, value), set()).update(marks)
    return [(kind, value, marks) for (kind, value), marks in merged.items()]


def run(store: Store, backfill: bool = False,
        on_progress=None, on_new=None) -> dict[str, list[str]]:
    """Recreate subscriptions from the legacy JSON files.

    Sources are registered first and fetched afterwards in a single concurrent
    pass. Registering 30+ sources one at a time meant 30+ back-to-back requests,
    which Medium answers with 429; one pass shares a connection pool and honours
    the retry budget in feeds.py.
    """
    result: dict[str, list[str]] = {"added": [], "skipped": [], "failed": []}
    registered = 0

    for kind, value, marks in discover():
        try:
            if kind == RSS:
                # A blogs.json entry is a site URL, not a feed URL.
                _, value = normalize(kind, value)
                value = discover_feed_url(value)
            source = store.add_source(kind, value)
        except InvalidSource as exc:
            result["failed"].append(f"{kind} {value}: {exc}")
            continue
        except FeedError as exc:
            result["failed"].append(f"{kind} {value}: {exc}")
            continue
        except ValueError as exc:
            result["skipped"].append(f"{kind} {value}: {exc}")
            continue

        if marks and not backfill:
            store.set_legacy_marks(source.id, marks)
        result["added"].append(f"{source.display} ({len(marks)} read marker(s))")
        registered += 1

    if registered:
        log.info("Registered %s source(s); fetching them now.", registered)
        report = refresh(store, on_progress=on_progress, on_new=on_new)
        result["fetched"] = [report.summary()]
        result["failed"] += [f"{name}: {err}" for name, err in report.failed_feeds]
    return result
