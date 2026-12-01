"""Orchestration: fetch -> record -> deliver."""

from __future__ import annotations

import hashlib
import logging
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from xml.sax.saxutils import quoteattr

from .feeds import (FeedError, Post, discover_feed_url, fetch, fetch_all,
                    resolve_youtube_channel)
from . import config, rules as rules_mod
from .lock import delivery_lock
from .notify import AmbiguousDelivery, DeliveryError, format_digest
from .sources import (KIND_LABELS, RSS, YOUTUBE, InvalidSource, Source, from_feed_url,
                      normalize, youtube_page_url)
from .store import Store

log = logging.getLogger(__name__)


@dataclass
class RunReport:
    fetched: int = 0
    new: int = 0
    delivered: int = 0
    skipped: int = 0
    failed_feeds: list[tuple[str, str]] = field(default_factory=list)
    failed_sends: list[tuple[str, str]] = field(default_factory=list)

    def summary(self) -> str:
        bits = [f"{self.fetched} fetched", f"{self.new} new", f"{self.delivered} delivered"]
        if self.skipped:
            bits.append(f"{self.skipped} skipped as stale")
        if self.failed_feeds:
            bits.append(f"{len(self.failed_feeds)} feed error(s)")
        if self.failed_sends:
            bits.append(f"{len(self.failed_sends)} send error(s)")
        return ", ".join(bits)


def refresh(store: Store, report: RunReport | None = None, batch: int | None = None,
            on_progress=None, on_new=None) -> RunReport:
    """Fetch sources and record posts we have not seen before.

    Posts are stored **as each feed returns**, not in one batch at the end, so a
    caller can surface them while the rest of the pass is still running. With
    30+ throttled sources a full pass takes a minute; waiting for all of it
    before showing anything makes the tool feel broken.

    With ``batch`` set (or ``POSDATER_BATCH_SIZE``), only that many
    least-recently-checked sources are visited, so consecutive runs rotate
    through the list instead of hitting every feed at once.

    ``on_progress(event)`` fires per source as it completes.
    ``on_new(posts)`` fires per source with whatever was genuinely new.
    """
    report = report or RunReport()
    batch = config.BATCH_SIZE if batch is None else batch
    total = len(store.sources())
    sources = store.sources_due(batch) if batch and batch < total else store.sources()
    if not sources:
        log.info("No sources configured.")
        return report
    if batch and batch < total:
        log.info("Checking %s of %s sources this pass.", len(sources), total)

    marks = store.legacy_marks()
    active_rules = store.rules()
    unseeded = store.unseeded_source_ids()

    def handle(event) -> None:
        if event.posts:
            fresh = _ingest(store, event.posts, marks, active_rules, unseeded)
            report.new += len(fresh)
            if fresh and on_new:
                on_new(fresh)
        if on_progress:
            on_progress(event)

    posts, failures = fetch_all(sources, on_progress=handle)
    report.fetched += len(posts)
    report.failed_feeds.extend((s.display, err) for s, err in failures)

    # A source we fetched successfully has had its whole current feed window
    # recorded by guid, so its pre-2.0 title markers have done their job.
    failed_ids = {s.id for s, _ in failures}
    for source in sources:
        if source.id not in failed_ids:
            store.clear_legacy_marks(source.id)
            if source.id in unseeded:
                store.mark_seeded(source.id)

    # Advance the rotation for everything we attempted, successful or not.
    store.touch_sources(s.id for s in sources)

    errors = {s.id: err for s, err in failures}
    for source in sources:
        store.record_outcome(source.id, errors.get(source.id))

    log.info("Fetched %s posts from %s sources; %s new.", len(posts), len(sources), report.new)
    return report


def _ingest(store: Store, posts: list[Post], marks: dict[int, set[str]] | None = None,
            active_rules: list[dict] | None = None,
            unseeded: set[int] | None = None) -> list[Post]:
    """Record posts. Returns only the ones that are genuinely new *and* wanted.

    Three things route a post straight to "seen" instead:

    * its source is still waiting to be seeded (added by an OPML import), so
      this first fetch is its backlog, not news;
    * a mute/require rule filters it out;
    * a pre-2.0 read marker says you already read it.
    """
    unseeded = store.unseeded_source_ids() if unseeded is None else unseeded
    if unseeded:
        backlog = [p for p in posts if p.source_id in unseeded]
        if backlog:
            store.ingest(backlog, mark_seen=True)
            posts = [p for p in posts if p.source_id not in unseeded]

    active_rules = store.rules() if active_rules is None else active_rules
    if active_rules:
        posts, filtered = rules_mod.split(posts, active_rules)
        if filtered:
            # Stored as seen so a refetch does not re-judge them as new.
            store.ingest(filtered, mark_seen=True)

    marks = store.legacy_marks() if marks is None else marks
    if not marks:
        return store.ingest(posts)

    already_read, unread = [], []
    for post in posts:
        source_marks = marks.get(post.source_id)
        if source_marks and legacy_fingerprint(post.title) in source_marks:
            already_read.append(post)
        else:
            unread.append(post)
    if already_read:
        store.ingest(already_read, mark_seen=True)
        log.info("%s post(s) matched pre-2.0 read markers and were not re-queued.",
                 len(already_read))
    return store.ingest(unread)


def refresh_source(store: Store, source_id: int,
                   on_new=None) -> tuple[Source | None, RunReport]:
    """Check exactly one source.

    Deliberately calls :func:`~posdater.feeds.fetch` rather than ``fetch_all``:
    ``fetch_all`` resets the per-host circuit breaker for a whole pass, and a
    one-off refresh firing during a full run would wipe that state halfway
    through. Everything else -- dedup, legacy markers, failure tracking, the
    rotation clock -- behaves exactly as it does in a full pass.
    """
    report = RunReport()
    source = store.source_by_id(source_id)
    if source is None:
        return None, report

    error = None
    posts: list[Post] = []
    try:
        posts = fetch(source)
    except FeedError as exc:
        error = str(exc)
        log.warning("%s: %s", source.display, exc)
    except Exception as exc:  # noqa: BLE001 - a bad feed must not take the app down
        error = repr(exc)
        log.exception("%s: unexpected failure", source.display)

    report.fetched = len(posts)
    unseeded = store.unseeded_source_ids()
    if posts:
        fresh = _ingest(store, posts, store.legacy_marks(), unseeded=unseeded)
        report.new = len(fresh)
        if fresh and on_new:
            on_new(fresh)

    if error is None:
        store.clear_legacy_marks(source.id)
        if source.id in unseeded:
            store.mark_seeded(source.id)
    else:
        report.failed_feeds.append((source.display, error))

    store.touch_sources([source.id])
    store.record_outcome(source.id, error)
    return source, report


def deliver(
    store: Store,
    notifier,
    report: RunReport | None = None,
    limit: int = 50,
    interval: float | None = None,
    on_send=None,
    max_age_days: int | None = None,
    lock: bool = True,
    digest: bool | None = None,
) -> RunReport:
    """Send everything still pending.

    Each post is marked delivered immediately after its own send succeeds, so a
    crash halfway through never re-sends what already went out and never drops
    what did not.

    Held under an exclusive lock: the flag is written after the send, so two
    overlapping runs (a timer firing during a manual one) would otherwise both
    read the same pending rows and send every post twice. A second run raises
    :class:`~posdater.lock.AlreadyRunning` rather than queueing.

    ``on_send(done, total, post, error)`` fires per message. Telegram caps a
    channel at roughly 20 messages a minute, so a full batch of 50 spends over
    two minutes pacing itself -- long enough that silence looks like a hang.
    """
    if lock:
        with delivery_lock():
            return deliver(store, notifier, report, limit, interval,
                           on_send, max_age_days, lock=False, digest=digest)
    report = report or RunReport()
    interval = config.SEND_INTERVAL if interval is None else interval
    max_age_days = config.MAX_POST_AGE_DAYS if max_age_days is None else max_age_days

    # Drain anything too old to be worth a notification before picking a batch,
    # so the cutoff applies to the whole queue and not just this run's slice.
    if max_age_days > 0:
        report.skipped += store.skip_stale(max_age_days)
        if report.skipped:
            log.info("Skipped %s post(s) older than %s day(s).", report.skipped, max_age_days)

    pending = store.pending_delivery(limit=limit)
    if not pending:
        return report

    labels = {s.id: s.display for s in store.sources(active_only=False)}
    digest = config.DELIVERY_MODE == "digest" if digest is None else digest
    if digest:
        return _deliver_digest(store, notifier, report, pending, labels, interval, on_send)
    log.info("Delivering %s pending post(s).", len(pending))

    for index, post in enumerate(pending):
        error = None
        try:
            notifier.send_post(post, labels.get(post.source_id))
        except AmbiguousDelivery as exc:
            # Might already be in the channel. Mark it delivered so the next run
            # cannot post it a second time, and say so rather than counting it
            # as a clean send.
            store.mark_delivered([post.guid])
            error = str(exc)
            log.warning("Uncertain delivery of %r: %s", post.title, exc)
            report.failed_sends.append((post.title, f"uncertain: {error}"))
        except DeliveryError as exc:
            error = str(exc)
            log.error("Could not deliver %r: %s", post.title, exc)
            report.failed_sends.append((post.title, error))
        else:
            store.mark_delivered([post.guid])
            report.delivered += 1
        if on_send:
            on_send(index + 1, len(pending), post, error)
        if error is None and interval and index + 1 < len(pending):
            time.sleep(interval)
    return report


def _deliver_digest(store: Store, notifier, report: RunReport, pending: list[Post],
                    labels: dict, interval: float, on_send) -> RunReport:
    """Send the queue as a few list messages instead of one message per post.

    Same guarantees as per-post delivery, at message granularity: a message's
    posts are marked delivered only once Telegram accepts it, an uncertain send
    is marked rather than retried, and a hard failure stops the run with the
    rest still queued.
    """
    messages = format_digest(pending, labels)
    log.info("Delivering %s post(s) as %s digest message(s).", len(pending), len(messages))
    done = 0
    for index, (text, posts) in enumerate(messages):
        guids = [p.guid for p in posts]
        error = None
        try:
            notifier.send(text, preview=False)
        except AmbiguousDelivery as exc:
            store.mark_delivered(guids)
            error = f"uncertain: {exc}"
            report.failed_sends.append((f"digest of {len(posts)}", error))
        except DeliveryError as exc:
            error = str(exc)
            log.error("Could not deliver a digest: %s", exc)
            report.failed_sends.append((f"digest of {len(posts)}", error))
        else:
            store.mark_delivered(guids)
            report.delivered += len(posts)
        for post in posts:
            done += 1
            if on_send:
                on_send(done, len(pending), post, error)
        if error and not error.startswith("uncertain"):
            break
        if interval and index + 1 < len(messages):
            time.sleep(interval)
    return report


def run_once(store: Store, notifier, limit: int = 50, interval: float | None = None,
             batch: int | None = None, on_progress=None, on_new=None,
             on_send=None, max_age_days: int | None = None,
             digest: bool | None = None) -> RunReport:
    report = RunReport()
    refresh(store, report, batch=batch, on_progress=on_progress, on_new=on_new)
    deliver(store, notifier, report, limit=limit, interval=interval,
            on_send=on_send, max_age_days=max_age_days, digest=digest)
    return report


def legacy_fingerprint(title: str) -> str:
    """The pre-2.0 read-marker: md5 of the post title.

    Kept only so a migrating install can tell which posts in a feed the user had
    already read. New read-tracking uses the feed's guid instead -- see store.py.
    """
    return hashlib.md5(title.encode("utf-8")).hexdigest()


def add_source(
    store: Store,
    kind: str,
    value: str,
    backfill: bool | None = None,
    known_fingerprints: set[str] | None = None,
) -> tuple[Source, int, int]:
    """Follow a new source. Returns ``(source, marked_seen, left_pending)``.

    By default the posts already in the feed are recorded as seen, so following
    a busy tag does not immediately push its ten-item backlog at you.

    * ``backfill=True`` queues them for delivery instead.
    * ``known_fingerprints`` carries pre-2.0 read markers: posts whose title
      hash is in the set count as already read, and everything else in the feed
      is treated as genuinely new. This is what preserves read state across the
      JSON-to-SQLite migration.
    """
    backfill = (not config.SEED_NEW_SOURCES) if backfill is None else backfill
    if kind == YOUTUBE and youtube_page_url(value):
        # A handle (@name) or /c/ URL: YouTube's feeds only take the UC… id,
        # which the channel page carries.
        value = resolve_youtube_channel(youtube_page_url(value))
    if kind == RSS:
        # Accept a homepage, not just a feed URL: resolve it before storing so
        # the DB always holds something we can actually fetch.
        _, value = normalize(kind, value)
        value = discover_feed_url(value)
    source = store.add_source(kind, value)
    if known_fingerprints:
        # Persisted before the fetch: if the feed 429s, the markers survive and
        # the next run still knows which posts were already read.
        store.set_legacy_marks(source.id, known_fingerprints)

    posts, failures = fetch_all([source])
    if failures:
        log.warning("Added %s but its feed did not respond: %s", source.display, failures[0][1])
        return source, 0, 0

    if known_fingerprints:
        already_read = [p for p in posts if legacy_fingerprint(p.title) in known_fingerprints]
        unread = [p for p in posts if legacy_fingerprint(p.title) not in known_fingerprints]
        seen = len(store.ingest(already_read, mark_seen=True))
        pending = len(store.ingest(unread, mark_seen=False))
        store.clear_legacy_marks(source.id)
        return source, seen, pending

    if not backfill:
        recorded = len(store.ingest(posts, mark_seen=True))
        return source, recorded, 0
    fresh = _ingest(store, posts, marks={}, unseeded=set())
    return source, len(posts) - len(fresh), len(fresh)


def apply_rules_to_unread(store: Store) -> int:
    """Run the current rules over what is already unread. Returns posts filtered."""
    active = store.rules()
    if not active:
        return 0
    _, filtered = rules_mod.split(store.unread_for_filtering(), active)
    return store.mark_filtered(p.guid for p in filtered)


# ------------------------------------------------------------------------ OPML


def export_opml(store: Store) -> str:
    """Every followed source as OPML 2.0, the format every feed reader imports."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<opml version="2.0">',
        "  <head>",
        "    <title>Posdater subscriptions</title>",
        f"    <dateCreated>{datetime.now(timezone.utc):%a, %d %b %Y %H:%M:%S} GMT</dateCreated>",
        "  </head>",
        "  <body>",
    ]
    by_kind: dict[str, list[Source]] = {}
    for source in store.sources(active_only=True):
        by_kind.setdefault(source.kind, []).append(source)
    for kind, items in by_kind.items():
        lines.append(f"    <outline text={quoteattr(KIND_LABELS.get(kind, kind))}>")
        for source in items:
            name = source.label or source.value
            lines.append(
                f"      <outline type=\"rss\" text={quoteattr(name)} title={quoteattr(name)} "
                f"xmlUrl={quoteattr(source.feed_url)} posdaterKind={quoteattr(kind)}/>")
        lines.append("    </outline>")
    lines += ["  </body>", "</opml>", ""]
    return "\n".join(lines)


@dataclass
class ImportReport:
    added: list[str] = field(default_factory=list)
    existing: list[str] = field(default_factory=list)
    invalid: list[tuple[str, str]] = field(default_factory=list)


MAX_OPML_BYTES = 2 * 1024 * 1024


def import_opml(store: Store, data: bytes | str, backfill: bool | None = None) -> ImportReport:
    """Follow every feed in an OPML file, without fetching any of them now.

    Fetching a few hundred feeds inline would take minutes and trip every rate
    limit there is. Instead each source is stored unseeded: the next normal
    pass fetches it and, unless ``backfill``, records what it finds as already
    seen -- exactly what following it by hand would have done.
    """
    if isinstance(data, str):
        data = data.encode("utf-8")
    if len(data) > MAX_OPML_BYTES:
        raise ValueError("That OPML file is larger than 2 MB.")
    if b"<!ENTITY" in data or b"<!DOCTYPE" in data:
        raise ValueError("OPML with a DOCTYPE or entity declarations is not accepted.")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"Not a valid OPML file: {exc}") from exc
    if root.tag.lower() != "opml":
        raise ValueError("Not an OPML file (no <opml> root element).")

    backfill = (not config.SEED_NEW_SOURCES) if backfill is None else backfill
    report = ImportReport()
    for outline in root.iter("outline"):
        url = outline.get("xmlUrl") or outline.get("xmlurl")
        if not url:
            continue
        try:
            kind, value = from_feed_url(url)
        except InvalidSource as exc:
            report.invalid.append((url, str(exc)))
            continue
        if store.find_source(kind, value):
            report.existing.append(value)
            continue
        try:
            source = store.add_source(kind, value, seeded=backfill)
        except ValueError as exc:
            report.invalid.append((url, str(exc)))
            continue
        report.added.append(source.display)
    return report
