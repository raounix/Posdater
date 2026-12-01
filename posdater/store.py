"""SQLite-backed store for sources and seen posts.

Two invariants matter here:

1. ``posts.guid`` is the primary key **globally**, not per source. A post that
   shows up under three followed tags is stored once and therefore delivered
   once.
2. ``delivered`` flips only after a notifier confirms the send. If the process
   dies mid-run, the post is still pending and goes out on the next run instead
   of being silently lost.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config
from .feeds import Post
from .sources import Source, normalize

SCHEMA_VERSION = 9

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id       INTEGER PRIMARY KEY,
    kind     TEXT    NOT NULL,
    value    TEXT    NOT NULL,
    label    TEXT,
    added_at TEXT    NOT NULL,
    active   INTEGER NOT NULL DEFAULT 1,
    -- When this source was last attempted. Drives round-robin fetching so a
    -- run touches only the stalest few sources instead of every feed at once.
    last_checked TEXT,
    -- Consecutive failed fetches. A source that never recovers is a dead
    -- account or a moved feed; without this it just silently stops producing.
    failures  INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    -- 0 = the next successful fetch records this source's current posts as
    -- already seen. Set for sources added without a fetch (an OPML import),
    -- so they do not dump their whole backlog on the first pass.
    seeded   INTEGER NOT NULL DEFAULT 1,
    -- Free-form subject ("security", "javascript") the daily plan groups by.
    topic    TEXT,
    UNIQUE(kind, value)
);

CREATE TABLE IF NOT EXISTS posts (
    guid       TEXT    PRIMARY KEY,
    title      TEXT    NOT NULL,
    url        TEXT    NOT NULL,
    author     TEXT,
    published  TEXT,
    source_id  INTEGER REFERENCES sources(id) ON DELETE SET NULL,
    first_seen TEXT    NOT NULL,
    delivered  INTEGER NOT NULL DEFAULT 0,
    read       INTEGER NOT NULL DEFAULT 0,
    -- A post you removed. The row is kept on purpose: it is the tombstone that
    -- stops the next fetch from inserting the same guid as a brand-new post.
    hidden     INTEGER NOT NULL DEFAULT 0,
    -- What the feed said about the post. Optional: many feeds are titles only.
    summary    TEXT,
    content    TEXT,
    image      TEXT,
    -- Saved for later. Starred posts are never pruned.
    starred    INTEGER NOT NULL DEFAULT 0,
    starred_at TEXT,
    -- When you read it (not when it was auto-marked seen). Feeds the activity chart.
    read_at    TEXT,
    -- One line on what you took from it, written in the reader.
    note       TEXT,
    note_at    TEXT
);

-- The daily reading plan: the few posts picked for each day.
CREATE TABLE IF NOT EXISTS plan (
    day      TEXT    NOT NULL,
    guid     TEXT    NOT NULL REFERENCES posts(guid) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    topic    TEXT,
    PRIMARY KEY (day, guid)
) WITHOUT ROWID;

-- Mute and require rules, applied as posts arrive. source_id NULL = global.
CREATE TABLE IF NOT EXISTS rules (
    id         INTEGER PRIMARY KEY,
    action     TEXT    NOT NULL CHECK (action IN ('mute', 'require')),
    pattern    TEXT    NOT NULL,
    source_id  INTEGER REFERENCES sources(id) ON DELETE CASCADE,
    created_at TEXT    NOT NULL,
    UNIQUE(action, pattern, source_id)
);

-- Pre-2.0 read markers (md5 of the post title), kept per source until the feed
-- window has rolled past them. They are consulted on every fetch, not just at
-- migration time: if the first fetch after a migration fails (Medium answers
-- 429 readily), the markers are still here on the next run and the backlog
-- still does not get re-delivered.
CREATE TABLE IF NOT EXISTS legacy_marks (
    source_id   INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    fingerprint TEXT    NOT NULL,
    PRIMARY KEY (source_id, fingerprint)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_posts_pending ON posts(delivered, first_seen);
CREATE INDEX IF NOT EXISTS idx_posts_unread  ON posts(read, published DESC);
"""

# Created after the column migrations, since an old database gains these
# columns only once _migrate has run its ALTERs.
_LATE_INDEXES = """
CREATE INDEX IF NOT EXISTS idx_posts_starred ON posts(starred, starred_at DESC);
CREATE INDEX IF NOT EXISTS idx_posts_read_at ON posts(read_at);
"""

# Epoch milliseconds, the unit every sync timestamp uses. Computed inside
# SQLite so triggers can stamp rows without the application's help.
NOW_MS = "CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER)"

# Change tracking for syncing with the Android app. Every row that can sync
# carries changed_at (epoch ms). Triggers stamp it on insert and on the
# state changes that matter, so none of the methods below need to know
# about sync. An update that sets changed_at itself -- the sync code
# applying a remote change -- is left alone, which is what stops a change
# from bouncing back and forth forever.
_SYNC_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS tombstones (
    kind       TEXT    NOT NULL,      -- 'source' | 'rule'
    key        TEXT    NOT NULL,
    changed_at INTEGER NOT NULL,
    PRIMARY KEY (kind, key)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS plan_days (
    day        TEXT    PRIMARY KEY,
    changed_at INTEGER NOT NULL
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_posts_changed ON posts(changed_at);

CREATE TRIGGER IF NOT EXISTS posts_ins_stamp AFTER INSERT ON posts
WHEN NEW.changed_at IS NULL
BEGIN UPDATE posts SET changed_at = {NOW_MS} WHERE rowid = NEW.rowid; END;

CREATE TRIGGER IF NOT EXISTS posts_upd_stamp
AFTER UPDATE OF read, starred, hidden, note ON posts
WHEN NEW.changed_at IS OLD.changed_at
 AND (NEW.read IS NOT OLD.read OR NEW.starred IS NOT OLD.starred
      OR NEW.hidden IS NOT OLD.hidden OR NEW.note IS NOT OLD.note)
BEGIN UPDATE posts SET changed_at = {NOW_MS} WHERE rowid = NEW.rowid; END;

CREATE TRIGGER IF NOT EXISTS sources_ins_stamp AFTER INSERT ON sources
BEGIN
    UPDATE sources SET changed_at = COALESCE(NEW.changed_at, {NOW_MS}) WHERE id = NEW.id;
    DELETE FROM tombstones WHERE kind = 'source' AND key = NEW.kind || ':' || NEW.value;
END;

CREATE TRIGGER IF NOT EXISTS sources_upd_stamp AFTER UPDATE OF topic ON sources
WHEN NEW.changed_at IS OLD.changed_at AND NEW.topic IS NOT OLD.topic
BEGIN UPDATE sources SET changed_at = {NOW_MS} WHERE id = NEW.id; END;

CREATE TRIGGER IF NOT EXISTS sources_del_tomb AFTER DELETE ON sources
BEGIN
    INSERT OR REPLACE INTO tombstones (kind, key, changed_at)
    VALUES ('source', OLD.kind || ':' || OLD.value, {NOW_MS});
END;

CREATE TRIGGER IF NOT EXISTS rules_ins_stamp AFTER INSERT ON rules
WHEN NEW.changed_at IS NULL
BEGIN UPDATE rules SET changed_at = {NOW_MS} WHERE id = NEW.id; END;

-- A rule of a source being deleted cascades here after the source row is
-- gone, so its key gets a '?' that matches nothing: the other side removes
-- that rule anyway when it removes the source.
CREATE TRIGGER IF NOT EXISTS rules_del_tomb AFTER DELETE ON rules
BEGIN
    INSERT OR REPLACE INTO tombstones (kind, key, changed_at)
    VALUES ('rule', OLD.action || '|' || OLD.pattern || '|' || COALESCE(
        (SELECT kind || ':' || value FROM sources WHERE id = OLD.source_id),
        CASE WHEN OLD.source_id IS NULL THEN '' ELSE '?' END), {NOW_MS});
END;
"""

POST_COLUMNS = (
    "summary TEXT", "content TEXT", "image TEXT",
    "starred INTEGER NOT NULL DEFAULT 0", "starred_at TEXT", "read_at TEXT",
    "note TEXT", "note_at TEXT", "changed_at INTEGER",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _escape_like(term: str) -> str:
    """Neutralise LIKE wildcards so searching for "100%" or "snake_case" works."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class Store:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path or config.DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _migrate(self) -> None:
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(_SCHEMA)
            # Databases created before v3 predate sources.last_checked.
            columns = {r[1] for r in conn.execute("PRAGMA table_info(sources)")}
            if "last_checked" not in columns:
                conn.execute("ALTER TABLE sources ADD COLUMN last_checked TEXT")
            if "failures" not in columns:
                conn.execute("ALTER TABLE sources ADD COLUMN failures INTEGER NOT NULL DEFAULT 0")
            if "last_error" not in columns:
                conn.execute("ALTER TABLE sources ADD COLUMN last_error TEXT")
            if "seeded" not in columns:
                conn.execute("ALTER TABLE sources ADD COLUMN seeded INTEGER NOT NULL DEFAULT 1")
            if "topic" not in columns:
                conn.execute("ALTER TABLE sources ADD COLUMN topic TEXT")
            if "changed_at" not in columns:
                # Existing rows predate sync: stamp them 1 ms after the epoch
                # so the first sync carries them, but any real edit wins.
                conn.execute("ALTER TABLE sources ADD COLUMN changed_at INTEGER")
                conn.execute("UPDATE sources SET changed_at = 1")
            rule_columns = {r[1] for r in conn.execute("PRAGMA table_info(rules)")}
            if "changed_at" not in rule_columns:
                conn.execute("ALTER TABLE rules ADD COLUMN changed_at INTEGER")
                conn.execute("UPDATE rules SET changed_at = 1")
            post_columns = {r[1] for r in conn.execute("PRAGMA table_info(posts)")}
            if "hidden" not in post_columns:
                conn.execute("ALTER TABLE posts ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
            for definition in POST_COLUMNS:
                if definition.split()[0] not in post_columns:
                    conn.execute(f"ALTER TABLE posts ADD COLUMN {definition}")
            if "changed_at" not in post_columns:
                conn.execute("UPDATE posts SET changed_at = 1")
            conn.executescript(_LATE_INDEXES)
            conn.executescript(_SYNC_SCHEMA)
            conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            conn.commit()
        finally:
            conn.close()

    # ------------------------------------------------------------------ sources

    def add_source(self, kind: str, value: str, label: str | None = None,
                   seeded: bool = True) -> Source:
        """Register a source. Raises :class:`ValueError` if it already exists.

        ``seeded=False`` defers seeding to the first successful fetch.
        """
        kind, value = normalize(kind, value)
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM sources WHERE kind=? AND value=?", (kind, value)
            ).fetchone()
            if existing:
                raise ValueError(f"{kind} {value!r} is already being followed.")
            cursor = conn.execute(
                "INSERT INTO sources (kind, value, label, added_at, active, seeded) "
                "VALUES (?,?,?,?,1,?)",
                (kind, value, label, _now(), 1 if seeded else 0),
            )
            return Source(kind=kind, value=value, id=cursor.lastrowid, label=label)

    def remove_source(self, kind: str, value: str) -> bool:
        kind, value = normalize(kind, value)
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM sources WHERE kind=? AND value=?", (kind, value)
            )
            return cursor.rowcount > 0

    def remove_source_by_id(self, source_id: int) -> bool:
        with self._connect() as conn:
            return conn.execute("DELETE FROM sources WHERE id=?", (source_id,)).rowcount > 0

    def sources(self, active_only: bool = True) -> list[Source]:
        query = "SELECT id, kind, value, label, active FROM sources"
        if active_only:
            query += " WHERE active=1"
        query += " ORDER BY kind, value"
        with self._connect() as conn:
            return [
                Source(
                    kind=row["kind"],
                    value=row["value"],
                    id=row["id"],
                    label=row["label"],
                    active=bool(row["active"]),
                )
                for row in conn.execute(query)
            ]

    def sources_due(self, limit: int) -> list[Source]:
        """The ``limit`` least-recently-checked active sources.

        Never-checked sources sort first, so a newly added feed is picked up on
        the next run rather than waiting out a full rotation.
        """
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT id, kind, value, label, active FROM sources
                   WHERE active=1
                   ORDER BY COALESCE(last_checked, '') ASC, id ASC
                   LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            Source(kind=r["kind"], value=r["value"], id=r["id"],
                   label=r["label"], active=bool(r["active"]))
            for r in rows
        ]

    def record_outcome(self, source_id: int, error: str | None) -> None:
        """Reset the failure counter on success, bump it on failure."""
        with self._connect() as conn:
            if error is None:
                conn.execute(
                    "UPDATE sources SET failures=0, last_error=NULL WHERE id=?", (source_id,))
            else:
                conn.execute(
                    "UPDATE sources SET failures=failures+1, last_error=? WHERE id=?",
                    (error[:300], source_id))

    def ailing_sources(self, threshold: int = 3) -> list[dict]:
        """Sources that have failed ``threshold`` times in a row."""
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                """SELECT id, kind, value, failures, last_error, last_checked
                   FROM sources WHERE active=1 AND failures >= ?
                   ORDER BY failures DESC, value ASC""", (threshold,))]

    def touch_sources(self, source_ids: Iterable[int]) -> int:
        """Mark sources as attempted, whatever the outcome.

        Failures advance the rotation too -- otherwise a permanently broken or
        throttled feed would sit at the head of the queue forever and starve
        everything behind it.
        """
        ids = list(source_ids)
        if not ids:
            return 0
        now = _now()
        with self._connect() as conn:
            placeholders = ",".join("?" * len(ids))
            return conn.execute(
                f"UPDATE sources SET last_checked=? WHERE id IN ({placeholders})",
                [now, *ids],
            ).rowcount

    def unseeded_source_ids(self) -> set[int]:
        with self._connect() as conn:
            return {r[0] for r in conn.execute("SELECT id FROM sources WHERE seeded=0")}

    def mark_seeded(self, source_id: int) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE sources SET seeded=1 WHERE id=?", (source_id,))

    # -------------------------------------------------------------------- posts

    def ingest(self, posts: Iterable[Post], mark_seen: bool = False) -> list[Post]:
        """Insert posts we have never seen before.

        Returns only the genuinely new ones. With ``mark_seen=True`` they are
        recorded as already delivered and read -- used when a source is first
        added, so following a new tag does not dump its ten-post backlog on you.
        """
        posts = list(posts)
        if not posts:
            return []
        flag = 1 if mark_seen else 0
        now = _now()
        fresh: list[Post] = []
        with self._connect() as conn:
            for post in posts:
                cursor = conn.execute(
                    """INSERT OR IGNORE INTO posts
                       (guid, title, url, author, published, source_id, first_seen,
                        delivered, read, summary, content, image)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        post.guid, post.title, post.url, post.author,
                        post.published, post.source_id, now, flag, flag,
                        post.summary, post.content, post.image,
                    ),
                )
                if cursor.rowcount:
                    fresh.append(post)
                elif post.summary or post.content or post.image:
                    # Known post: fill in a body stored before bodies were kept.
                    # Never touches read/delivered/hidden.
                    conn.execute(
                        """UPDATE posts SET summary=COALESCE(summary, ?),
                                            content=COALESCE(content, ?),
                                            image=COALESCE(image, ?)
                           WHERE guid=? AND (summary IS NULL OR content IS NULL OR image IS NULL)""",
                        (post.summary, post.content, post.image, post.guid),
                    )
        return fresh

    def set_legacy_marks(self, source_id: int, fingerprints: Iterable[str]) -> int:
        rows = [(source_id, f) for f in fingerprints]
        if not rows:
            return 0
        with self._connect() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO legacy_marks (source_id, fingerprint) VALUES (?,?)", rows
            )
        return len(rows)

    def legacy_marks(self) -> dict[int, set[str]]:
        """All outstanding pre-2.0 read markers, keyed by source id."""
        marks: dict[int, set[str]] = {}
        with self._connect() as conn:
            for row in conn.execute("SELECT source_id, fingerprint FROM legacy_marks"):
                marks.setdefault(row["source_id"], set()).add(row["fingerprint"])
        return marks

    def clear_legacy_marks(self, source_id: int) -> int:
        with self._connect() as conn:
            return conn.execute(
                "DELETE FROM legacy_marks WHERE source_id=?", (source_id,)
            ).rowcount

    def pending_delivery(self, limit: int = 50) -> list[Post]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT rowid AS row_id, guid, title, url, author, published, source_id, summary
                   FROM posts WHERE delivered=0 AND hidden=0
                   ORDER BY COALESCE(published, first_seen) ASC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [Post(**dict(row)) for row in rows]

    def hide(self, refs: Iterable[str]) -> int:
        """Remove posts from every list and from the delivery queue, for good.

        ``refs`` may be guids or post URLs -- a URL is what you can actually
        see in the CLI and the web UI. The row is kept as a tombstone: deleting
        it would let the next fetch re-insert the same guid as a new post.
        """
        refs = [r for r in refs if r]
        if not refs:
            return 0
        placeholders = ",".join("?" * len(refs))
        with self._connect() as conn:
            return conn.execute(
                f"""UPDATE posts SET hidden=1, read=1, delivered=1
                    WHERE hidden=0 AND (guid IN ({placeholders}) OR url IN ({placeholders}))""",
                [*refs, *refs],
            ).rowcount

    def unhide(self, refs: Iterable[str]) -> int:
        """Undo :meth:`hide`. The post comes back unread, but is *not* re-queued
        for Telegram -- restoring a mis-click should not push a notification."""
        refs = [r for r in refs if r]
        if not refs:
            return 0
        placeholders = ",".join("?" * len(refs))
        with self._connect() as conn:
            return conn.execute(
                f"""UPDATE posts SET hidden=0, read=0
                    WHERE hidden=1 AND (guid IN ({placeholders}) OR url IN ({placeholders}))""",
                [*refs, *refs],
            ).rowcount

    def mark_read_by_row(self, row_id: int) -> str | None:
        """Mark one post read (and not for delivery) by its row id.

        Returns the title so a Telegram callback can confirm what it acted on,
        or None if the row is gone.
        """
        with self._connect() as conn:
            row = conn.execute("SELECT title FROM posts WHERE rowid=?", (row_id,)).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE posts SET read=1, delivered=1, read_at=COALESCE(read_at, ?) WHERE rowid=?",
                (_now(), row_id))
            return row["title"]

    def star_by_row(self, row_id: int) -> str | None:
        """Star one post by row id (the Telegram Save button). Returns its title."""
        with self._connect() as conn:
            row = conn.execute("SELECT title FROM posts WHERE rowid=?", (row_id,)).fetchone()
            if row is None:
                return None
            conn.execute(
                "UPDATE posts SET starred=1, starred_at=COALESCE(starred_at, ?), hidden=0 "
                "WHERE rowid=?", (_now(), row_id))
            return row["title"]

    def set_starred(self, guids: Iterable[str], starred: bool = True) -> int:
        """Star (save for later) or unstar posts, by guid or URL.

        Starring a removed post restores it: saving something is the opposite
        of wanting it gone.
        """
        guids = [g for g in guids if g]
        if not guids:
            return 0
        placeholders = ",".join("?" * len(guids))
        with self._connect() as conn:
            match = f"(guid IN ({placeholders}) OR url IN ({placeholders}))"
            if starred:
                return conn.execute(
                    f"UPDATE posts SET starred=1, starred_at=?, hidden=0 "
                    f"WHERE starred=0 AND {match}", [_now(), *guids, *guids]).rowcount
            return conn.execute(
                f"UPDATE posts SET starred=0, starred_at=NULL "
                f"WHERE starred=1 AND {match}", [*guids, *guids]).rowcount

    def mark_unread(self, guids: Iterable[str]) -> int:
        """Put posts back to unread. Does not re-queue them for Telegram."""
        guids = [g for g in guids if g]
        if not guids:
            return 0
        placeholders = ",".join("?" * len(guids))
        with self._connect() as conn:
            return conn.execute(
                f"UPDATE posts SET read=0, read_at=NULL "
                f"WHERE read=1 AND hidden=0 AND guid IN ({placeholders})", guids).rowcount

    def get_post(self, row_id: int) -> dict | None:
        """One post with its full body, for the reader."""
        with self._connect() as conn:
            row = conn.execute(
                """SELECT p.rowid AS id, p.guid, p.title, p.url, p.author, p.published,
                          p.read, p.starred, p.hidden, p.summary, p.content, p.image, p.note,
                          s.id AS source_id, s.kind AS source_kind, s.value AS source_value
                   FROM posts p LEFT JOIN sources s ON s.id = p.source_id
                   WHERE p.rowid=?""", (row_id,)).fetchone()
        return dict(row) if row else None

    def random_unread(self, source_id: int | None = None) -> int | None:
        """Row id of a random unread post -- the "surprise me" button."""
        sql = "SELECT rowid FROM posts WHERE read=0 AND hidden=0"
        params: list = []
        if source_id is not None:
            sql += " AND source_id=?"
            params.append(source_id)
        with self._connect() as conn:
            row = conn.execute(sql + " ORDER BY RANDOM() LIMIT 1", params).fetchone()
        return row[0] if row else None

    def unread(self, limit: int = 200) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT p.guid, p.title, p.url, p.author, p.published,
                          s.kind AS source_kind, s.value AS source_value
                   FROM posts p LEFT JOIN sources s ON s.id = p.source_id
                   WHERE p.read=0 AND p.hidden=0
                   ORDER BY COALESCE(p.published, p.first_seen) DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def search(self, query: str = "", unread_only: bool = True,
               source_id: int | None = None, limit: int = 200,
               hidden: bool = False, starred: bool = False,
               topic: str | None = None) -> list[dict]:
        """Posts matching a free-text query over title, author and source.

        Empty query means "everything", so the same call backs both the default
        listing and the search box. ``hidden=True`` searches *only* the posts
        you removed, which is how they can be found and restored.
        """
        where = ["p.hidden=1" if hidden else "p.hidden=0"]
        params: list = []
        if starred and not hidden:
            where.append("p.starred=1")
        elif unread_only and not hidden:
            where.append("p.read=0")
        if source_id is not None:
            where.append("p.source_id=?")
            params.append(source_id)
        if topic == "":
            where.append("s.topic IS NULL")
        elif topic:
            where.append("s.topic=?")
            params.append(topic.strip().lower())
        if query.strip():
            # Every term must appear somewhere in the row: AND of ORs.
            for term in query.split()[:8]:
                where.append(
                    "(p.title LIKE ? ESCAPE '\\' OR p.author LIKE ? ESCAPE '\\' "
                    "OR s.value LIKE ? ESCAPE '\\' OR p.summary LIKE ? ESCAPE '\\')"
                )
                like = f"%{_escape_like(term)}%"
                params += [like, like, like, like]
        params.append(limit)
        order = ("p.starred_at DESC" if starred and not hidden
                 else "COALESCE(p.published, p.first_seen) DESC")
        sql = f"""SELECT p.rowid AS id, p.guid, p.title, p.url, p.author, p.published,
                         p.read, p.delivered, p.starred, p.summary, p.image,
                         p.content IS NOT NULL AS has_content,
                         s.id AS source_id, s.kind AS source_kind, s.value AS source_value,
                         s.topic AS topic
                  FROM posts p LEFT JOIN sources s ON s.id = p.source_id
                  WHERE {' AND '.join(where)}
                  ORDER BY {order} LIMIT ?"""
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params)]

    def source_counts(self) -> list[dict]:
        """Per-source unread totals, for the sidebar filters."""
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                """SELECT s.id, s.kind, s.value, s.topic, s.last_checked, s.failures, s.last_error,
                          SUM(CASE WHEN p.read=0 AND p.hidden=0 THEN 1 ELSE 0 END) AS unread,
                          SUM(CASE WHEN p.guid IS NOT NULL AND p.hidden=0 THEN 1 ELSE 0 END) AS total
                   FROM sources s LEFT JOIN posts p ON p.source_id = s.id
                   WHERE s.active=1
                   GROUP BY s.id ORDER BY unread DESC, s.value ASC""")]

    def pending_count(self) -> int:
        with self._connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM posts WHERE delivered=0").fetchone()[0]

    def skip_stale(self, days: int) -> int:
        """Mark undelivered posts older than ``days`` as delivered without sending.

        Done in one statement rather than post by post: the point is to drain a
        backlog instantly, not to walk it.
        """
        if days <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            return conn.execute(
                "UPDATE posts SET delivered=1 "
                "WHERE delivered=0 AND COALESCE(published, first_seen) < ?",
                (cutoff,),
            ).rowcount

    def mark_delivered_all(self) -> int:
        """Empty the delivery queue without sending. Read state is untouched."""
        with self._connect() as conn:
            return conn.execute("UPDATE posts SET delivered=1 WHERE delivered=0").rowcount

    def mark_delivered(self, guids: Iterable[str]) -> int:
        return self._flag("delivered", guids)

    def mark_read(self, guids: Iterable[str], keep_queued: bool = False) -> int:
        """Mark posts read. By default that also cancels their delivery.

        Two independent flags used to mean you could mark everything read and
        still get all of it pushed to Telegram, which is not what "read" means
        to anyone. Pass ``keep_queued=True`` for the old behaviour.
        """
        count = self._flag("read", guids)
        if not keep_queued:
            self._flag("delivered", guids)
        return count

    def _flag(self, column: str, guids: Iterable[str]) -> int:
        assert column in ("delivered", "read")  # never user input
        guids = list(guids)
        if not guids:
            return 0
        with self._connect() as conn:
            placeholders = ",".join("?" * len(guids))
            if column == "read":
                return conn.execute(
                    f"UPDATE posts SET read=1, read_at=COALESCE(read_at, ?) "
                    f"WHERE guid IN ({placeholders})", [_now(), *guids]).rowcount
            cursor = conn.execute(
                f"UPDATE posts SET {column}=1 WHERE guid IN ({placeholders})", guids
            )
            return cursor.rowcount

    def unseed_source(self, source_id: int) -> int:
        """Treat a source's posts as new again: unread and undelivered.

        Undoes the seeding that ``add_source`` applies by default, for when you
        actually wanted to read the backlog.
        """
        with self._connect() as conn:
            return conn.execute(
                "UPDATE posts SET read=0, delivered=0 WHERE source_id=? AND hidden=0",
                (source_id,)
            ).rowcount

    def source_by_id(self, source_id: int) -> Source | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, kind, value, label, active FROM sources WHERE id=?",
                (source_id,),
            ).fetchone()
        if not row:
            return None
        return Source(kind=row["kind"], value=row["value"], id=row["id"],
                      label=row["label"], active=bool(row["active"]))

    def find_source(self, kind: str, value: str) -> Source | None:
        kind, value = normalize(kind, value)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, kind, value, label, active FROM sources WHERE kind=? AND value=?",
                (kind, value),
            ).fetchone()
        if not row:
            return None
        return Source(kind=row["kind"], value=row["value"], id=row["id"],
                      label=row["label"], active=bool(row["active"]))

    def mark_all_read(self, keep_queued: bool = False) -> int:
        """Mark everything read, and by default stop it being delivered too."""
        with self._connect() as conn:
            count = conn.execute(
                "UPDATE posts SET read=1, read_at=? WHERE read=0", (_now(),)).rowcount
            if not keep_queued:
                conn.execute("UPDATE posts SET delivered=1 WHERE delivered=0")
            return count

    def prune(self, keep_days: int = 180) -> int:
        """Drop old, fully-handled posts so the database stays bounded."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat()
        with self._connect() as conn:
            deleted = conn.execute(
                "DELETE FROM posts WHERE delivered=1 AND read=1 AND hidden=0 "
                "AND starred=0 AND first_seen < ?",
                (cutoff,),
            ).rowcount
        return deleted

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)))

    def stats(self) -> dict[str, int]:
        with self._connect() as conn:
            row = conn.execute(
                """SELECT (SELECT COUNT(*) FROM sources WHERE active=1) AS sources,
                          SUM(hidden=0) AS posts,
                          SUM(read=0 AND hidden=0) AS unread,
                          SUM(delivered=0 AND hidden=0) AS pending,
                          SUM(hidden=1) AS hidden,
                          SUM(starred=1 AND hidden=0) AS starred
                   FROM posts"""
            ).fetchone()
        return {k: row[k] or 0
                for k in ("sources", "posts", "unread", "pending", "hidden", "starred")}

    def activity(self, days: int = 14) -> list[dict]:
        """Posts you read per day (UTC), oldest first, zero-filled."""
        today = datetime.now(timezone.utc).date()
        start = today - timedelta(days=days - 1)
        with self._connect() as conn:
            counts = {r[0]: r[1] for r in conn.execute(
                "SELECT substr(read_at, 1, 10) AS day, COUNT(*) FROM posts "
                "WHERE read_at >= ? GROUP BY day", (start.isoformat(),))}
        return [{"day": (start + timedelta(days=i)).isoformat(),
                 "read": counts.get((start + timedelta(days=i)).isoformat(), 0)}
                for i in range(days)]

    # -------------------------------------------------------------------- rules

    def add_rule(self, action: str, pattern: str, source_id: int | None = None) -> int:
        pattern = " ".join((pattern or "").split())
        if action not in ("mute", "require"):
            raise ValueError("A rule is either 'mute' or 'require'.")
        if not pattern or len(pattern) > 200:
            raise ValueError("A rule needs a word or phrase of up to 200 characters.")
        if action == "require" and source_id is None:
            raise ValueError("A 'require' rule belongs to one source; name it.")
        with self._connect() as conn:
            if source_id is not None and not conn.execute(
                    "SELECT 1 FROM sources WHERE id=?", (source_id,)).fetchone():
                raise ValueError(f"No source with id {source_id}.")
            existing = conn.execute(
                "SELECT id FROM rules WHERE action=? AND pattern=? AND source_id IS ?",
                (action, pattern, source_id)).fetchone()
            if existing:
                return existing[0]
            return conn.execute(
                "INSERT INTO rules (action, pattern, source_id, created_at) VALUES (?,?,?,?)",
                (action, pattern, source_id, _now())).lastrowid

    def remove_rule(self, rule_id: int) -> bool:
        with self._connect() as conn:
            return conn.execute("DELETE FROM rules WHERE id=?", (rule_id,)).rowcount > 0

    def rules(self) -> list[dict]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                """SELECT r.id, r.action, r.pattern, r.source_id,
                          s.kind AS source_kind, s.value AS source_value
                   FROM rules r LEFT JOIN sources s ON s.id = r.source_id
                   ORDER BY r.action, s.value, r.pattern""")]

    def unread_for_filtering(self) -> list[Post]:
        """Unread, unstarred posts -- what a newly added rule may sweep up."""
        with self._connect() as conn:
            rows = conn.execute(
                """SELECT guid, title, url, author, source_id, summary FROM posts
                   WHERE read=0 AND hidden=0 AND starred=0""").fetchall()
        return [Post(guid=r["guid"], title=r["title"], url=r["url"], author=r["author"],
                     source_id=r["source_id"], summary=r["summary"]) for r in rows]

    def mark_filtered(self, guids: Iterable[str]) -> int:
        """Read and undelivered-forever, without counting as *you* having read them."""
        guids = list(guids)
        if not guids:
            return 0
        placeholders = ",".join("?" * len(guids))
        with self._connect() as conn:
            return conn.execute(
                f"UPDATE posts SET read=1, delivered=1 WHERE guid IN ({placeholders})",
                guids).rowcount

    # ------------------------------------------------------------- daily plan

    def set_source_topic(self, source_id: int, topic: str | None) -> bool:
        topic = " ".join((topic or "").split()).lower()[:40] or None
        with self._connect() as conn:
            return conn.execute(
                "UPDATE sources SET topic=? WHERE id=?", (topic, source_id)).rowcount > 0

    def topics(self) -> list[str]:
        with self._connect() as conn:
            return [r[0] for r in conn.execute(
                "SELECT DISTINCT topic FROM sources WHERE active=1 AND topic IS NOT NULL "
                "ORDER BY topic")]

    def source_ids_for_topic(self, topic: str) -> set[int]:
        with self._connect() as conn:
            return {r[0] for r in conn.execute(
                "SELECT id FROM sources WHERE active=1 AND topic=?", (topic,))}

    def plan_candidates(self, limit: int = 2000) -> list[dict]:
        """Unread posts the planner may pick from, with what it scores them on.

        ``body_chars`` stands in for reading time: computing it exactly means
        parsing every stored body, and an estimate is all a ranking needs.
        """
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                """SELECT p.guid, p.source_id, p.starred, p.published, p.first_seen,
                          LENGTH(p.content) AS body_chars
                   FROM posts p JOIN sources s ON s.id = p.source_id
                   WHERE p.read=0 AND p.hidden=0 AND s.active=1
                   ORDER BY COALESCE(p.published, p.first_seen) DESC LIMIT ?""", (limit,))]

    def planned_guids(self, since_day: str) -> set[str]:
        with self._connect() as conn:
            return {r[0] for r in conn.execute("SELECT guid FROM plan WHERE day >= ?", (since_day,))}

    def save_plan(self, day: str, guids: list[str], topic: str | None,
                  changed_at: int | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                f"INSERT OR REPLACE INTO plan_days (day, changed_at) VALUES (?, COALESCE(?, {NOW_MS}))",
                (day, changed_at))
            conn.execute("DELETE FROM plan WHERE day=?", (day,))
            conn.executemany(
                "INSERT OR IGNORE INTO plan (day, guid, position, topic) VALUES (?,?,?,?)",
                [(day, g, i, topic) for i, g in enumerate(guids)])

    def replace_in_plan(self, day: str, old: str, new: str) -> bool:
        with self._connect() as conn:
            conn.execute(
                f"INSERT OR REPLACE INTO plan_days (day, changed_at) VALUES (?, {NOW_MS})", (day,))
            return conn.execute(
                "UPDATE plan SET guid=? WHERE day=? AND guid=?", (new, day, old)).rowcount > 0

    def plan_items(self, day: str) -> list[dict]:
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                """SELECT p.rowid AS id, p.guid, p.title, p.url, p.author, p.published,
                          p.read, p.delivered, p.starred, p.summary, p.image, p.note,
                          p.content IS NOT NULL AS has_content, LENGTH(p.content) AS body_chars,
                          s.id AS source_id, s.kind AS source_kind, s.value AS source_value,
                          pl.topic AS plan_topic
                   FROM plan pl JOIN posts p ON p.guid = pl.guid
                   LEFT JOIN sources s ON s.id = p.source_id
                   WHERE pl.day=? AND p.hidden=0 ORDER BY pl.position""", (day,))]

    def has_plan(self, day: str) -> bool:
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM plan WHERE day=? LIMIT 1", (day,)).fetchone() is not None

    def plan_days(self, before_or_on: str, limit: int = 400) -> list[dict]:
        """``{day, total, done}`` for each planned day, newest first."""
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                """SELECT pl.day, COUNT(*) AS total, SUM(p.read) AS done
                   FROM plan pl JOIN posts p ON p.guid = pl.guid
                   WHERE pl.day <= ? AND p.hidden=0
                   GROUP BY pl.day ORDER BY pl.day DESC LIMIT ?""", (before_or_on, limit))]

    def plan_day_for_row(self, row_id: int) -> str | None:
        """The most recent plan day a post (by row id) belongs to."""
        with self._connect() as conn:
            row = conn.execute(
                """SELECT pl.day FROM plan pl JOIN posts p ON p.guid = pl.guid
                   WHERE p.rowid=? ORDER BY pl.day DESC LIMIT 1""", (row_id,)).fetchone()
        return row[0] if row else None

    def set_note(self, row_id: int, note: str) -> bool:
        note = (note or "").strip()[:2000] or None
        with self._connect() as conn:
            return conn.execute(
                "UPDATE posts SET note=?, note_at=? WHERE rowid=?",
                (note, _now() if note else None, row_id)).rowcount > 0

    def notes(self, days: int = 7) -> list[dict]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(
                """SELECT p.rowid AS id, p.title, p.url, p.note, p.note_at,
                          s.value AS source_value, s.topic AS topic
                   FROM posts p LEFT JOIN sources s ON s.id = p.source_id
                   WHERE p.note IS NOT NULL AND p.note_at >= ?
                   ORDER BY p.note_at DESC""", (cutoff,))]

    def expire_unread(self, days: int) -> int:
        """Let unread posts older than ``days`` go: read, never delivered.

        Saved posts and today's plan are left alone. This does not count as
        you having read them, so the activity chart is unaffected.
        """
        if days <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            return conn.execute(
                """UPDATE posts SET read=1, delivered=1
                   WHERE read=0 AND hidden=0 AND starred=0
                     AND COALESCE(published, first_seen) < ?
                     AND guid NOT IN (SELECT guid FROM plan WHERE day >= ?)""",
                (cutoff, datetime.now().date().isoformat())).rowcount
