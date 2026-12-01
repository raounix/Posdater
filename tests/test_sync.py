"""Tests for syncing with the Android app (server side of the protocol).

Run with:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import tempfile
import time
import unittest
from datetime import date
from pathlib import Path

from posdater import plan, sync
from posdater.feeds import Post
from posdater.store import Store


def ms() -> int:
    return int(time.time() * 1000)


class SyncCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "t.sqlite3")
        self.src = self.store.add_source("medium_tag", "python")
        self.store.ingest([Post(f"g{i}", f"Post {i}", f"https://x.test/{i}", source_id=self.src.id)
                           for i in range(3)])

    def post(self, guid, **state):
        base = {"guid": guid, "title": f"T {guid}", "url": f"https://x.test/{guid}",
                "source": "medium_tag:python", "read": False, "starred": False,
                "hidden": False, "note": None, "changed": ms()}
        return {**base, **state}

    def row(self, guid):
        with self.store._connect() as conn:
            return conn.execute("SELECT rowid, * FROM posts WHERE guid=?", (guid,)).fetchone()


class TestSigning(SyncCase):
    def test_signed_requests_only(self):
        body = b'{"since":0}'
        t = str(ms())
        good = sync.sign(sync.pairing_code(self.store), t, body)
        self.assertIsNone(sync.verify(self.store, t, good, body))
        self.assertIn("wrong", sync.verify(self.store, t, good, body + b" "))
        self.assertIn("wrong", sync.verify(self.store, t, sync.sign("AAAA-BBBB", t, body), body))
        old = str(ms() - 11 * 60 * 1000)
        self.assertIn("clock", sync.verify(self.store, old, sync.sign(sync.secret(self.store), old, body), body))
        self.assertEqual(sync.verify(self.store, None, None, body), "missing signature")

    def test_code_survives_typing(self):
        code = sync.pairing_code(self.store)
        typed = code.lower().replace("-", " ").replace("O", "0").replace("o", "0")
        t = str(ms())
        self.assertIsNone(sync.verify(self.store, t, sync.sign(typed, t, b""), b""))

    def test_regenerate_changes_the_code(self):
        first = sync.pairing_code(self.store)
        self.assertNotEqual(sync.regenerate(self.store), first)


class TestPosts(SyncCase):
    def test_first_sync_sends_everything_and_read_is_sticky(self):
        self.store.mark_read(["g0"])
        out = sync.handle(self.store, {"since": 0, "posts": [self.post("g0", read=False, changed=1)]})
        self.assertEqual(self.row("g0")["read"], 1)       # a stale "unread" does not undo reading
        sent = {p["guid"]: p for p in out["posts"]}
        self.assertTrue(sent["g0"]["read"])
        self.assertEqual(set(sent), {"g0", "g1", "g2"})
        self.assertGreater(out["cursor"], 0)

    def test_read_on_the_phone_reads_here_and_stops_telegram(self):
        sync.handle(self.store, {"since": 0, "posts": [self.post("g1", read=True)]})
        self.assertEqual((self.row("g1")["read"], self.row("g1")["delivered"]), (1, 1))

    def test_newer_star_and_note_win(self):
        self.store.set_starred(["g2"])
        sync.handle(self.store, {"posts": [self.post("g2", starred=False, note="a lesson", changed=ms() + 1000)]})
        self.assertEqual((self.row("g2")["starred"], self.row("g2")["note"]), (0, "a lesson"))
        sync.handle(self.store, {"posts": [self.post("g2", starred=True, note=None, changed=1)]})
        self.assertEqual((self.row("g2")["starred"], self.row("g2")["note"]), (0, "a lesson"))

    def test_unknown_posts(self):
        sync.handle(self.store, {"posts": [
            self.post("new-unread"), self.post("new-read", read=True),
            self.post("new-starred", read=True, starred=True), self.post("bad", url="javascript:x"),
        ]})
        self.assertIsNotNone(self.row("new-unread"))
        self.assertEqual(self.row("new-unread")["delivered"], 1)
        self.assertIsNone(self.row("new-read"))
        self.assertEqual(self.row("new-starred")["starred"], 1)
        self.assertIsNone(self.row("bad"))

    def test_applied_changes_are_not_echoed_as_new_local_edits(self):
        with self.store._connect() as conn:
            conn.execute("UPDATE posts SET changed_at = 1")   # as after the upgrade
        t = ms() - 5000
        sync.handle(self.store, {"posts": [self.post("g0", starred=True, changed=t)]})
        self.assertEqual(self.row("g0")["starred"], 1)
        self.assertEqual(self.row("g0")["changed_at"], t)
        # ...but a local edit afterwards is stamped and goes out
        self.store.set_note(self.row("g0")["rowid"], "mine")
        out = sync.handle(self.store, {"since": t + 1})
        self.assertIn("g0", [p["guid"] for p in out["posts"]])

    def test_only_changes_since_the_cursor_go_out(self):
        first = sync.handle(self.store, {"since": 0})
        with self.store._connect() as conn:
            conn.execute("UPDATE posts SET changed_at = 1")
        self.store.mark_read(["g1"])
        out = sync.handle(self.store, {"since": first["cursor"]})
        self.assertEqual([p["guid"] for p in out["posts"]], ["g1"])


class TestSourcesAndRules(SyncCase):
    def test_source_from_phone_is_followed_and_seeded_on_first_fetch(self):
        sync.handle(self.store, {"sources": [{"kind": "medium_tag", "value": "go", "topic": "Backend", "changed": ms()}]})
        src = self.store.find_source("medium_tag", "go")
        self.assertIsNotNone(src)
        self.assertIn(src.id, self.store.unseeded_source_ids())
        self.assertIn("backend", self.store.topics())

    def test_unfollow_travels_both_ways(self):
        before = ms()
        self.store.remove_source_by_id(self.src.id)
        out = sync.handle(self.store, {"since": before - 1000})
        self.assertIn({"kind": "medium_tag", "value": "python", "removed": True}, [
            {k: s[k] for k in ("kind", "value", "removed")} for s in out["sources"]])
        # the phone, not having synced yet, still lists it: it must not come back
        sync.handle(self.store, {"sources": [{"kind": "medium_tag", "value": "python", "changed": before - 10}]})
        self.assertIsNone(self.store.find_source("medium_tag", "python"))
        # the phone unfollowing something removes it here
        other = self.store.add_source("medium_tag", "rust")
        sync.handle(self.store, {"sources": [{"kind": "medium_tag", "value": "rust", "removed": True, "changed": ms() + 10}]})
        self.assertIsNone(self.store.source_by_id(other.id))

    def test_invalid_source_values_are_ignored(self):
        sync.handle(self.store, {"sources": [{"kind": "medium_user", "value": "@../../x", "changed": ms()},
                                             {"kind": "rss", "value": "javascript:alert(1)", "changed": ms()}]})
        self.assertEqual(len(self.store.sources()), 1)

    def test_topic_change_wins_when_newer(self):
        sync.handle(self.store, {"sources": [{"kind": "medium_tag", "value": "python", "topic": "lang", "changed": ms() + 5}]})
        self.assertEqual(self.store.topics(), ["lang"])

    def test_rules_sync_and_removal(self):
        sync.handle(self.store, {"rules": [{"action": "require", "pattern": "async", "source": "medium_tag:python", "changed": ms()},
                                           {"action": "mute", "pattern": "crypto", "changed": ms()}]})
        self.assertEqual(sorted(r["pattern"] for r in self.store.rules()), ["async", "crypto"])
        rule = next(r for r in self.store.rules() if r["pattern"] == "crypto")
        t = ms()
        self.store.remove_rule(rule["id"])
        out = sync.handle(self.store, {"since": t - 1000})
        self.assertIn({"action": "mute", "pattern": "crypto", "source": None, "removed": True},
                      [{k: r[k] for k in ("action", "pattern", "source", "removed")} for r in out["rules"]])


class TestPlansAndSettings(SyncCase):
    def test_auto_plans_tie_and_the_desktop_keeps_its_own(self):
        today = date.today()
        mine = plan.build(self.store, today)
        with self.store._connect() as conn:
            stamp = conn.execute("SELECT changed_at FROM plan_days WHERE day=?", (today.isoformat(),)).fetchone()[0]
        phone_plan = {"day": today.isoformat(), "guids": ["g2"], "changed": stamp}
        sync.handle(self.store, {"plans": [phone_plan]})
        self.assertEqual([i["guid"] for i in plan.status(self.store, today)["items"]], [i["guid"] for i in mine["items"]])
        # a deliberate rebuild on the phone wins
        sync.handle(self.store, {"plans": [{**phone_plan, "changed": ms()}]})
        self.assertEqual([i["guid"] for i in plan.status(self.store, today)["items"]], ["g2"])

    def test_plan_posts_travel_with_the_plan(self):
        today = date.today().isoformat()
        self.store.save_plan(today, ["g0"], None)
        with self.store._connect() as conn:
            conn.execute("UPDATE posts SET changed_at=1")
        out = sync.handle(self.store, {"since": 5})
        self.assertEqual(out["plans"][0]["guids"], ["g0"])
        self.assertEqual([p["guid"] for p in out["posts"]], ["g0"])

    def test_settings_use_weekday_names(self):
        sync.handle(self.store, {"settings": {"changed": ms() + 1000, "plan": {
            "size": 5, "max_minutes": 15, "expire_days": 7, "schedule": {"saturday": "security", "monday": "js"}}}})
        s = plan.load_settings(self.store)
        self.assertEqual((s.size, s.schedule.get("5"), s.schedule.get("0")), (5, "security", "js"))
        out = sync.handle(self.store, {"since": 0})
        self.assertEqual(out["settings"]["plan"]["schedule"], {"monday": "js", "saturday": "security"})
        # older settings from the phone do not overwrite
        sync.handle(self.store, {"settings": {"changed": 5, "plan": {"size": 1}}})
        self.assertEqual(plan.load_settings(self.store).size, 5)


class TestTopicSearch(SyncCase):
    def test_filter_by_topic(self):
        go = self.store.add_source("medium_tag", "go")
        self.store.ingest([Post("go1", "Go post", "https://x.test/go1", source_id=go.id)])
        self.store.set_source_topic(self.src.id, "python")
        self.assertEqual({p["guid"] for p in self.store.search("", topic="python")}, {"g0", "g1", "g2"})
        self.assertEqual({p["guid"] for p in self.store.search("", topic="")}, {"go1"})


if __name__ == "__main__":
    unittest.main()
