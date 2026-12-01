"""Sync with the Android app over the local network.

One request does a whole sync. The phone sends everything it changed since
its last sync, and gets back everything the desktop changed since then::

    POST /api/sync/v1
    X-Posdater-Time: <epoch ms>
    X-Posdater-Signature: hex(HMAC-SHA256(secret, f"{time}\\n{body}"))

    {"since": <cursor>, "sources": [...], "rules": [...], "posts": [...],
     "plans": [...], "settings": {...}}

The response has the same shape plus a new ``cursor``.

**Pairing.** The secret is a random code the desktop shows once
(``main.py sync-info``, or the web UI's *Phone sync* tab) and you type into
the phone. Requests are signed with it rather than carrying it, so it never
crosses the network, and a captured request cannot be replayed after the
ten-minute window.

**Merging.**

* *read* is sticky: a post read on either side is read on both. ("Mark
  unread" stays local -- a rare action, and the alternative would let a
  stale phone undo a week of reading on the desktop.)
* *starred*, *hidden*, *note*, a source's *topic*, plan settings and a day's
  plan: the newer change wins.
* Unfollowing a source or removing a filter travels as a tombstone, so the
  other side removes it too instead of syncing it back.
* A post the other side does not have is copied over unless it is only
  "read" -- a read post you never saw there is not worth storing.

Timestamps come from each device's clock (epoch ms); both are normally NTP
synchronised, and a little skew only decides ties between edits made
within seconds of each other on two devices.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import socket
import time
from datetime import datetime, timezone

from . import plan
from .sources import InvalidSource, normalize
from .store import NOW_MS, Store

SECRET_KEY = "sync_secret"
LAST_SYNC_KEY = "last_phone_sync"
SETTINGS_CHANGED_KEY = "plan_settings_changed"
MAX_SKEW_MS = 10 * 60 * 1000
MAX_POSTS_OUT = 20_000
WEEKDAY_NAMES = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def now_ms() -> int:
    return int(time.time() * 1000)


# ------------------------------------------------------------------- pairing


def _normalise_code(code: str) -> str:
    # Base32 has no 0, 1 or 8; someone typing the code will read them in.
    cleaned = "".join(ch for ch in code.upper() if ch.isalnum())
    return cleaned.translate(str.maketrans("018", "OIB"))


def secret(store: Store) -> str:
    """The pairing secret, created on first use."""
    value = store.get_meta(SECRET_KEY)
    if not value:
        value = base64.b32encode(secrets.token_bytes(10)).decode().rstrip("=")
        store.set_meta(SECRET_KEY, value)
    return value


def regenerate(store: Store) -> str:
    """New code; every paired phone has to enter it again."""
    store.set_meta(SECRET_KEY, base64.b32encode(secrets.token_bytes(10)).decode().rstrip("="))
    return pairing_code(store)


def pairing_code(store: Store) -> str:
    code = secret(store)
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def sign(code: str, time_ms: int | str, body: bytes) -> str:
    key = _normalise_code(code).encode()
    return hmac.new(key, f"{time_ms}\n".encode() + body, hashlib.sha256).hexdigest()


def verify(store: Store, time_header: str | None, signature: str | None, body: bytes) -> str | None:
    """None if the request is genuine, else why not."""
    if not time_header or not signature:
        return "missing signature"
    try:
        sent = int(time_header)
    except ValueError:
        return "bad timestamp"
    if abs(now_ms() - sent) > MAX_SKEW_MS:
        return "clock differs by more than 10 minutes -- check the time on both devices"
    if not hmac.compare_digest(sign(secret(store), time_header, body), signature.lower()):
        return "wrong pairing code"
    return None


def lan_addresses() -> list[str]:
    """This machine's addresses other devices on the network can reach."""
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is sent; it only picks a route
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = info[4][0]
            if addr not in found and not addr.startswith("127."):
                found.append(addr)
    except OSError:
        pass
    return found


# --------------------------------------------------------------------- merge


def _source_key(kind: str | None, value: str | None) -> str | None:
    return f"{kind}:{value}" if kind and value else None


def _parse_source_key(key: str | None) -> tuple[str, str] | None:
    if not key or ":" not in key:
        return None
    kind, value = key.split(":", 1)
    try:
        return normalize(kind, value)
    except InvalidSource:
        return None


def handle(store: Store, payload: dict) -> dict:
    """Apply what the phone sent; return what changed here since ``since``."""
    # The cursor is set a little in the past: SQLite's clock (julianday) and
    # Python's round differently, and a change stamped in the same
    # millisecond must not fall between two syncs. Re-sending a change is
    # harmless -- applying it twice is a no-op.
    cursor = now_ms() - 2000
    since = int(payload.get("since") or 0)
    stats = {"sources": 0, "rules": 0, "posts": 0, "plans": 0, "settings": 0}
    with store._connect() as conn:
        stats["sources"] = _apply_sources(conn, payload.get("sources") or [])
        stats["rules"] = _apply_rules(conn, payload.get("rules") or [])
        stats["posts"] = _apply_posts(conn, payload.get("posts") or [])
        stats["plans"] = _apply_plans(conn, payload.get("plans") or [])
    stats["settings"] = _apply_settings(store, payload.get("settings"))

    with store._connect() as conn:
        out = {
            "cursor": cursor,
            "sources": _collect_sources(conn, since),
            "rules": _collect_rules(conn, since),
            "plans": _collect_plans(conn, since),
        }
        out["posts"] = _collect_posts(conn, since, {g for p in out["plans"] for g in p["guids"]})
    out["settings"] = _collect_settings(store, since)
    out["applied"] = stats
    store.set_meta(LAST_SYNC_KEY, datetime.now(timezone.utc).isoformat())
    return out


def _apply_sources(conn, items: list[dict]) -> int:
    applied = 0
    for item in items:
        parsed = _parse_source_key(f"{item.get('kind')}:{item.get('value')}")
        if not parsed:
            continue
        kind, value = parsed
        changed = int(item.get("changed") or 0)
        row = conn.execute(
            "SELECT id, topic, changed_at FROM sources WHERE kind=? AND value=?", (kind, value)).fetchone()
        if item.get("removed"):
            if row and (row["changed_at"] or 0) <= changed:
                conn.execute("DELETE FROM sources WHERE id=?", (row["id"],))
                conn.execute("UPDATE tombstones SET changed_at=? WHERE kind='source' AND key=?",
                             (changed, f"{kind}:{value}"))
                applied += 1
            continue
        topic = (item.get("topic") or "").strip().lower()[:40] or None
        if row is None:
            tomb = conn.execute("SELECT changed_at FROM tombstones WHERE kind='source' AND key=?",
                                (f"{kind}:{value}",)).fetchone()
            if tomb and tomb["changed_at"] >= changed:
                continue  # unfollowed here after the phone last touched it
            # seeded=0: the first fetch here records its backlog as seen,
            # exactly as for a source you follow by hand.
            conn.execute(
                "INSERT INTO sources (kind, value, added_at, active, seeded, topic, changed_at) "
                "VALUES (?,?,?,1,0,?,?)",
                (kind, value, datetime.now(timezone.utc).isoformat(), topic, changed))
            applied += 1
        elif changed > (row["changed_at"] or 0) and topic != row["topic"]:
            conn.execute("UPDATE sources SET topic=?, changed_at=? WHERE id=?", (topic, changed, row["id"]))
            applied += 1
    return applied


def _rule_key(action: str, pattern: str, source: str | None) -> str:
    return f"{action}|{pattern}|{source or ''}"


def _apply_rules(conn, items: list[dict]) -> int:
    applied = 0
    for item in items:
        action, pattern = item.get("action"), " ".join((item.get("pattern") or "").split())
        if action not in ("mute", "require") or not pattern or len(pattern) > 200:
            continue
        source = item.get("source")
        source_id = None
        if source:
            parsed = _parse_source_key(source)
            row = parsed and conn.execute("SELECT id FROM sources WHERE kind=? AND value=?", parsed).fetchone()
            if not row:
                continue
            source_id = row["id"]
        changed = int(item.get("changed") or 0)
        key = _rule_key(action, pattern, source)
        existing = conn.execute(
            "SELECT id, changed_at FROM rules WHERE action=? AND pattern=? AND source_id IS ?",
            (action, pattern, source_id)).fetchone()
        if item.get("removed"):
            if existing and (existing["changed_at"] or 0) <= changed:
                conn.execute("DELETE FROM rules WHERE id=?", (existing["id"],))
                conn.execute("UPDATE tombstones SET changed_at=? WHERE kind='rule' AND key=?", (changed, key))
                applied += 1
            continue
        if existing:
            continue
        tomb = conn.execute("SELECT changed_at FROM tombstones WHERE kind='rule' AND key=?", (key,)).fetchone()
        if tomb and tomb["changed_at"] >= changed:
            continue
        conn.execute(
            "INSERT INTO rules (action, pattern, source_id, created_at, changed_at) VALUES (?,?,?,?,?)",
            (action, pattern, source_id, datetime.now(timezone.utc).isoformat(), changed))
        conn.execute("DELETE FROM tombstones WHERE kind='rule' AND key=?", (key,))
        applied += 1
    return applied


def _apply_posts(conn, items: list[dict]) -> int:
    applied = 0
    now_iso = datetime.now(timezone.utc).isoformat()
    for item in items:
        guid = item.get("guid")
        if not guid or not isinstance(guid, str):
            continue
        read, starred, hidden = bool(item.get("read")), bool(item.get("starred")), bool(item.get("hidden"))
        note = (item.get("note") or "").strip()[:2000] or None
        changed = int(item.get("changed") or 0)
        # When it was read on the phone; None if only marked seen. Never
        # "now", or a week of phone reading would land on today's chart.
        read_at = _iso_or_none(item.get("read_at"))
        row = conn.execute(
            "SELECT rowid, read, starred, hidden, note, changed_at FROM posts WHERE guid=?", (guid,)).fetchone()
        if row is None:
            if read and not (starred or hidden or note):
                continue
            title, url = item.get("title"), item.get("url")
            if not title or not url or not str(url).startswith(("http://", "https://")):
                continue
            parsed = _parse_source_key(item.get("source"))
            src = parsed and conn.execute("SELECT id FROM sources WHERE kind=? AND value=?", parsed).fetchone()
            # delivered=1: a post that arrives by sync was already news on the
            # phone; it is not pushed to Telegram on top.
            conn.execute(
                """INSERT OR IGNORE INTO posts (guid, title, url, author, published, source_id, first_seen,
                       delivered, read, hidden, summary, image, starred, starred_at, note, note_at,
                       read_at, changed_at)
                   VALUES (?,?,?,?,?,?,?,1,?,?,?,?,?,?,?,?,?,?)""",
                (guid, str(title)[:500], url, item.get("author"), item.get("published"),
                 src["id"] if src else None, now_iso, int(read or hidden), int(hidden),
                 item.get("summary"), item.get("image"), int(starred), now_iso if starred else None,
                 note, now_iso if note else None, read_at if read else None, changed))
            applied += 1
            continue

        local_changed = row["changed_at"] or 0
        new_read = int(row["read"] or read)
        if changed > local_changed:
            new_starred, new_hidden, new_note = int(starred), int(hidden), note
        elif changed == local_changed:
            new_starred, new_hidden = int(row["starred"] or starred), int(row["hidden"] or hidden)
            new_note = row["note"] or note
        else:
            new_starred, new_hidden, new_note = row["starred"], row["hidden"], row["note"]
        if new_hidden:
            new_read = 1
        if (new_read, new_starred, new_hidden, new_note) == (row["read"], row["starred"], row["hidden"], row["note"]):
            continue
        conn.execute(
            """UPDATE posts SET read=?, starred=?, hidden=?, note=?,
                   delivered = CASE WHEN ? THEN 1 ELSE delivered END,
                   read_at = CASE WHEN ? THEN COALESCE(read_at, ?) ELSE read_at END,
                   starred_at = CASE WHEN ? THEN COALESCE(starred_at, ?) ELSE NULL END,
                   note_at = CASE WHEN ? IS NOT NULL THEN COALESCE(note_at, ?) ELSE NULL END,
                   changed_at = ?
               WHERE rowid=?""",
            (new_read, new_starred, new_hidden, new_note, new_read, new_read, read_at,
             new_starred, now_iso, new_note, now_iso, max(local_changed, changed), row["rowid"]))
        applied += 1
    return applied


def _iso_or_none(value) -> str | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def _apply_plans(conn, items: list[dict]) -> int:
    applied = 0
    for item in items:
        day, guids = item.get("day"), item.get("guids") or []
        changed = int(item.get("changed") or 0)
        try:
            datetime.strptime(day or "", "%Y-%m-%d")
        except ValueError:
            continue
        local = conn.execute("SELECT changed_at FROM plan_days WHERE day=?", (day,)).fetchone()
        if local and local["changed_at"] >= changed:
            continue
        present = [g for g in guids[:20] if isinstance(g, str) and conn.execute(
            "SELECT 1 FROM posts WHERE guid=?", (g,)).fetchone()]
        if not present:
            continue
        conn.execute("INSERT OR REPLACE INTO plan_days (day, changed_at) VALUES (?,?)", (day, changed))
        conn.execute("DELETE FROM plan WHERE day=?", (day,))
        conn.executemany("INSERT OR IGNORE INTO plan (day, guid, position, topic) VALUES (?,?,?,?)",
                         [(day, g, i, item.get("topic")) for i, g in enumerate(present)])
        applied += 1
    return applied


def _apply_settings(store: Store, item: dict | None) -> int:
    if not item or not isinstance(item.get("plan"), dict):
        return 0
    changed = int(item.get("changed") or 0)
    if changed <= int(store.get_meta(SETTINGS_CHANGED_KEY) or 0):
        return 0
    data = item["plan"]
    schedule = {str(i): (data.get("schedule") or {}).get(name) for i, name in enumerate(WEEKDAY_NAMES)}
    try:
        plan.save_settings(store, size=data.get("size"), max_minutes=data.get("max_minutes"),
                           expire_days=data.get("expire_days"), schedule=schedule)
    except (ValueError, TypeError):
        return 0
    store.set_meta(SETTINGS_CHANGED_KEY, str(changed))
    return 1


# ------------------------------------------------------------------- collect


def _collect_sources(conn, since: int) -> list[dict]:
    out = [{"kind": r["kind"], "value": r["value"], "topic": r["topic"], "removed": False,
            "changed": r["changed_at"] or 0}
           for r in conn.execute("SELECT kind, value, topic, changed_at FROM sources "
                                 "WHERE active=1 AND COALESCE(changed_at, 0) > ?", (since,))]
    for r in conn.execute("SELECT key, changed_at FROM tombstones WHERE kind='source' AND changed_at > ?", (since,)):
        kind, value = r["key"].split(":", 1)
        out.append({"kind": kind, "value": value, "removed": True, "changed": r["changed_at"]})
    return out


def _collect_rules(conn, since: int) -> list[dict]:
    out = [{"action": r["action"], "pattern": r["pattern"], "source": _source_key(r["kind"], r["value"]),
            "removed": False, "changed": r["changed_at"] or 0}
           for r in conn.execute(
               """SELECT r.action, r.pattern, r.changed_at, s.kind, s.value FROM rules r
                  LEFT JOIN sources s ON s.id = r.source_id WHERE COALESCE(r.changed_at, 0) > ?""", (since,))]
    for r in conn.execute("SELECT key, changed_at FROM tombstones WHERE kind='rule' AND changed_at > ?", (since,)):
        action, pattern, source = r["key"].split("|", 2)
        if source == "?":
            continue
        out.append({"action": action, "pattern": pattern, "source": source or None,
                    "removed": True, "changed": r["changed_at"]})
    return out


def _post_dict(r) -> dict:
    return {"guid": r["guid"], "title": r["title"], "url": r["url"], "author": r["author"],
            "published": r["published"], "source": _source_key(r["kind"], r["value"]),
            "summary": r["summary"], "image": r["image"], "read": bool(r["read"]),
            "starred": bool(r["starred"]), "hidden": bool(r["hidden"]), "note": r["note"],
            "read_at": r["read_at"], "changed": r["changed_at"] or 0}


_POST_SQL = """SELECT p.guid, p.title, p.url, p.author, p.published, p.summary, p.image, p.read,
                      p.starred, p.hidden, p.note, p.changed_at, s.kind, s.value, p.read_at
               FROM posts p LEFT JOIN sources s ON s.id = p.source_id"""


def _collect_posts(conn, since: int, also: set[str]) -> list[dict]:
    rows = conn.execute(f"{_POST_SQL} WHERE COALESCE(p.changed_at, 0) > ? "
                        f"ORDER BY p.changed_at DESC LIMIT ?", (since, MAX_POSTS_OUT)).fetchall()
    out = [_post_dict(r) for r in rows]
    have = {p["guid"] for p in out}
    for guid in also - have:  # posts a synced plan points at must travel with it
        r = conn.execute(f"{_POST_SQL} WHERE p.guid=?", (guid,)).fetchone()
        if r:
            out.append(_post_dict(r))
    return out


def _collect_plans(conn, since: int) -> list[dict]:
    out = []
    for d in conn.execute("SELECT day, changed_at FROM plan_days WHERE changed_at > ? ORDER BY day DESC LIMIT 14",
                          (since,)):
        rows = conn.execute("SELECT guid, topic FROM plan WHERE day=? ORDER BY position", (d["day"],)).fetchall()
        if rows:
            out.append({"day": d["day"], "guids": [r["guid"] for r in rows], "topic": rows[0]["topic"],
                        "changed": d["changed_at"]})
    return out


def _collect_settings(store: Store, since: int) -> dict | None:
    changed = int(store.get_meta(SETTINGS_CHANGED_KEY) or 0)
    if changed <= since:
        return None
    s = plan.load_settings(store)
    return {"changed": changed, "plan": {
        "size": s.size, "max_minutes": s.max_minutes, "expire_days": s.expire_days,
        "schedule": {WEEKDAY_NAMES[int(k)]: v for k, v in s.schedule.items() if v and k.isdigit() and int(k) < 7},
    }}


def encode(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
