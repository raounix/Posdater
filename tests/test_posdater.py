"""Tests for the behaviours that were previously broken.

Run with:  python3 -m unittest discover -s tests -v
No third-party test runner required.
"""

from __future__ import annotations

import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from posdater import feeds, listener, service, sources
from posdater.service import legacy_fingerprint
from posdater.feeds import Post, parse
from posdater.notify import format_post
from posdater.lock import AlreadyRunning
from posdater.notify import AmbiguousDelivery, DeliveryError
from posdater.sources import InvalidSource, Source, normalize
from posdater.store import Store

RSS = b"""<?xml version="1.0"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
  <item><title>First</title><link>https://medium.com/p/aaa</link>
        <guid>https://medium.com/p/aaa</guid>
        <pubDate>Wed, 02 Oct 2002 08:00:00 GMT</pubDate>
        <dc:creator>Ann</dc:creator></item>
  <item><title>Second</title><link>https://medium.com/p/bbb</link>
        <guid>https://medium.com/p/bbb</guid></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry><title>Video</title><link rel="alternate" href="https://youtu.be/x"/>
    <id>yt:video:x</id><published>2026-08-01T10:00:00+00:00</published>
    <author><name>Chan</name></author></entry>
</feed>"""


class TestParsing(unittest.TestCase):
    def test_rss(self):
        posts = parse(RSS)
        self.assertEqual([p.title for p in posts], ["First", "Second"])
        self.assertEqual(posts[0].guid, "https://medium.com/p/aaa")
        self.assertEqual(posts[0].author, "Ann")
        self.assertEqual(posts[0].published, "2002-10-02T08:00:00+00:00")

    def test_atom(self):
        post = parse(ATOM)[0]
        self.assertEqual(post.guid, "yt:video:x")
        self.assertEqual(post.author, "Chan")
        self.assertEqual(post.published, "2026-08-01T10:00:00+00:00")

    def test_non_http_links_are_dropped(self):
        evil = RSS.replace(b"https://medium.com/p/aaa</link>", b"javascript:alert(1)</link>")
        self.assertEqual([p.title for p in parse(evil)], ["Second"])

    def test_item_without_link_is_skipped(self):
        broken = b'<rss><channel><item><title>T</title></item></channel></rss>'
        self.assertEqual(parse(broken), [])


class TestFeedDiscovery(unittest.TestCase):
    EMPTY = b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>x</title></feed>'
    FULL = (b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">'
            b'<entry><title>A</title><link rel="alternate" href="https://x.test/a"/>'
            b'<id>1</id></entry></feed>')

    def test_entry_count_distinguishes_empty_from_absent(self):
        self.assertEqual(feeds._feed_entry_count(self.FULL), 1)
        self.assertEqual(feeds._feed_entry_count(self.EMPTY), 0)
        self.assertEqual(feeds._feed_entry_count(b"<html></html>"), -1)

    def test_github_prefers_releases_but_not_an_empty_one(self):
        paths = feeds._candidate_paths("https://github.com/owner/repo")
        atoms = [p for p in paths if p.endswith(".atom")]
        self.assertLess(atoms.index("https://github.com/owner/repo/releases.atom"),
                        atoms.index("https://github.com/owner/repo/commits.atom"))

    def test_candidates_try_both_page_relative_and_site_root(self):
        paths = feeds._candidate_paths("https://site.test/blog/")
        self.assertIn("https://site.test/blog/feed", paths)
        self.assertIn("https://site.test/feed", paths)


class TestSourceValidation(unittest.TestCase):
    def test_handle_is_normalised(self):
        self.assertEqual(normalize("medium_user", "RaoUnix"), ("medium_user", "@raounix"))

    def test_tag_is_slugified(self):
        self.assertEqual(normalize("medium_tag", "Machine Learning")[1], "machine-learning")

    def test_youtube_url_yields_channel_id(self):
        kind, value = normalize("youtube", "https://www.youtube.com/channel/UCXuqSBlHAE6Xw-yeJA0Tunw")
        self.assertEqual(value, "UCXuqSBlHAE6Xw-yeJA0Tunw")

    def test_values_cannot_reshape_the_url(self):
        for kind, value in [
            ("medium_user", "../../tag/x"), ("medium_tag", "../../etc/passwd"),
            ("medium_tag", "x?a=b"), ("rss", "file:///etc/passwd"),
            ("rss", "javascript:alert(1)"), ("medium_user", ""),
        ]:
            with self.subTest(kind=kind, value=value):
                with self.assertRaises(InvalidSource):
                    normalize(kind, value)

    def test_feed_urls(self):
        self.assertEqual(
            Source("medium_user", "@ann").feed_url, "https://medium.com/feed/@ann")
        self.assertEqual(
            Source("medium_tag", "python").feed_url, "https://medium.com/feed/tag/python")
        self.assertIn("channel_id=UC", Source("youtube", "UC" + "a" * 22).feed_url)


class TestStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name) / "t.sqlite3")
        self.tag = self.store.add_source("medium_tag", "python")
        self.other = self.store.add_source("medium_tag", "programming")

    def post(self, guid, title="T", source=None):
        return Post(guid, title, f"https://x.test/{guid}", "Ann", None,
                    source.id if source else self.tag.id)

    def test_duplicate_source_rejected(self):
        with self.assertRaises(ValueError):
            self.store.add_source("medium_tag", "Python")

    def test_same_post_from_two_sources_is_stored_once(self):
        fresh = self.store.ingest([
            self.post("g1", source=self.tag),
            self.post("g1", source=self.other),
        ])
        self.assertEqual(len(fresh), 1)

    def test_edited_title_does_not_resurrect_a_post(self):
        self.store.ingest([self.post("g1", "Original")])
        self.assertEqual(self.store.ingest([self.post("g1", "Edited")]), [])

    def test_seeding_a_source_produces_nothing_to_deliver(self):
        self.store.ingest([self.post(f"g{i}") for i in range(10)], mark_seen=True)
        self.assertEqual(self.store.pending_delivery(), [])
        self.assertEqual(self.store.unread(), [])

    def test_undelivered_posts_survive_a_partial_run(self):
        self.store.ingest([self.post("g1"), self.post("g2")])
        self.store.mark_delivered(["g1"])  # only the first send succeeded
        self.assertEqual([p.guid for p in self.store.pending_delivery()], ["g2"])

    def test_marking_read_also_cancels_delivery(self):
        """"Read" has to mean "do not push this at me" -- see mark_read."""
        self.store.ingest([self.post("g1")])
        self.store.mark_read(["g1"])
        self.assertEqual(self.store.unread(), [])
        self.assertEqual(self.store.pending_delivery(), [])

    def test_marking_read_can_keep_the_delivery_queued(self):
        self.store.ingest([self.post("g1")])
        self.store.mark_read(["g1"], keep_queued=True)
        self.assertEqual(self.store.unread(), [])
        self.assertEqual([p.guid for p in self.store.pending_delivery()], ["g1"])

    def test_mark_all_read_drains_the_queue_too(self):
        self.store.ingest([self.post("g1"), self.post("g2")])
        self.assertEqual(self.store.mark_all_read(), 2)
        self.assertEqual(self.store.stats()["pending"], 0)

    def test_skip_stale_only_touches_old_undelivered_posts(self):
        old_post = Post("old", "Old", "https://x.test/o", None,
                        "2020-01-01T00:00:00+00:00", self.tag.id)
        new_post = Post("new", "New", "https://x.test/n", None,
                        datetime.now(timezone.utc).isoformat(), self.tag.id)
        self.store.ingest([old_post, new_post])
        self.assertEqual(self.store.skip_stale(30), 1)
        self.assertEqual([p.guid for p in self.store.pending_delivery()], ["new"])
        self.assertEqual(self.store.stats()["unread"], 2)   # still readable

    def test_skip_stale_is_a_no_op_when_disabled(self):
        self.store.ingest([self.post("g1")])
        self.assertEqual(self.store.skip_stale(0), 0)
        self.assertEqual(self.store.pending_count(), 1)

    def test_mark_delivered_all_empties_the_queue(self):
        self.store.ingest([self.post(f"g{i}") for i in range(4)])
        self.assertEqual(self.store.mark_delivered_all(), 4)
        self.assertEqual(self.store.pending_count(), 0)
        self.assertEqual(self.store.stats()["unread"], 4)

    def test_unread_is_newest_first(self):
        self.store.ingest([
            Post("old", "Old", "https://x.test/o", None, "2020-01-01T00:00:00+00:00", self.tag.id),
            Post("new", "New", "https://x.test/n", None, "2026-01-01T00:00:00+00:00", self.tag.id),
        ])
        self.assertEqual([p["guid"] for p in self.store.unread()], ["new", "old"])

    def test_removing_a_source_keeps_post_history(self):
        self.store.ingest([self.post("g1")])
        self.store.remove_source_by_id(self.tag.id)
        self.assertEqual(self.store.stats()["posts"], 1)

    def test_prune_only_removes_handled_posts(self):
        self.store.ingest([self.post("g1")])
        self.assertEqual(self.store.prune(keep_days=0), 0)  # still pending
        self.store.mark_delivered(["g1"])
        self.store.mark_read(["g1"])
        self.assertEqual(self.store.prune(keep_days=0), 1)


class TestLegacyReadMarkers(unittest.TestCase):
    """Pre-2.0 installs stored md5-of-title; migration must honour it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name) / "t.sqlite3")
        self.source = self.store.add_source("medium_user", "@ann")

    def post(self, guid, title):
        return Post(guid, title, f"https://x.test/{guid}", "Ann", None, self.source.id)

    def test_markers_suppress_already_read_posts(self):
        read_before = self.post("g1", "Old post")
        self.store.set_legacy_marks(
            self.source.id, [legacy_fingerprint("Old post")])
        fresh = service._ingest(self.store, [read_before, self.post("g2", "Brand new")])
        self.assertEqual([p.guid for p in fresh], ["g2"])
        self.assertEqual([p.guid for p in self.store.pending_delivery()], ["g2"])

    def test_markers_survive_a_failed_fetch(self):
        self.store.set_legacy_marks(self.source.id, ["abc123"])
        self.assertEqual(self.store.legacy_marks(), {self.source.id: {"abc123"}})

    def test_markers_are_cleared_once_applied(self):
        self.store.set_legacy_marks(self.source.id, ["abc123"])
        self.store.clear_legacy_marks(self.source.id)
        self.assertEqual(self.store.legacy_marks(), {})

    def test_fingerprint_matches_the_old_scheme(self):
        import hashlib
        title = "Somebody's Watching: Practical Fraud Prevention"
        self.assertEqual(legacy_fingerprint(title),
                         hashlib.md5(title.encode()).hexdigest())

    def test_removing_a_source_cascades_to_its_markers(self):
        self.store.set_legacy_marks(self.source.id, ["abc123"])
        self.store.remove_source_by_id(self.source.id)
        self.assertEqual(self.store.legacy_marks(), {})


class TestRateLimiting(unittest.TestCase):
    """A throttled host must not turn one pass into half an hour of sleeping."""

    class _Resp:
        def __init__(self, status):
            self.status_code = status
            self.headers = {}

        def raise_for_status(self):
            pass

        def close(self):
            pass

    def setUp(self):
        feeds.reset_host_state()
        self._backoff = feeds.BACKOFF_BASE
        self._interval = feeds.HOST_MIN_INTERVAL
        feeds.BACKOFF_BASE = 0.001
        feeds.HOST_MIN_INTERVAL = 0.0

    def tearDown(self):
        feeds.BACKOFF_BASE = self._backoff
        feeds.HOST_MIN_INTERVAL = self._interval
        feeds.reset_host_state()

    def test_breaker_stops_hammering_a_throttled_host(self):
        calls = []

        class Getter:
            def get(inner, url, **kwargs):
                calls.append(url)
                return TestRateLimiting._Resp(429)

        skipped = 0
        for i in range(20):
            try:
                feeds._get(f"https://medium.com/feed/tag/t{i}", Getter())
            except feeds.HostRateLimited:
                skipped += 1
            except feeds.FeedError:
                pass
        self.assertEqual(len(calls), feeds.HOST_FAILURE_THRESHOLD * feeds.MAX_ATTEMPTS)
        self.assertEqual(skipped, 20 - feeds.HOST_FAILURE_THRESHOLD)

    def test_breaker_is_per_host(self):
        class Getter:
            def get(inner, url, **kwargs):
                return TestRateLimiting._Resp(429 if "medium" in url else 500)

        for i in range(5):
            with self.assertRaises(feeds.FeedError):
                feeds._get(f"https://medium.com/feed/{i}", Getter())
        self.assertTrue(feeds._circuit_open("https://medium.com/feed/x"))
        self.assertFalse(feeds._circuit_open("https://youtube.com/feeds/x"))

    def test_same_host_requests_are_spaced_out(self):
        feeds.HOST_MIN_INTERVAL = 0.05
        start = time.monotonic()
        for _ in range(3):
            with feeds._host_slot("https://medium.com/feed/x"):
                pass
        self.assertGreaterEqual(time.monotonic() - start, 0.1)

    def test_distinct_hosts_are_not_serialised(self):
        feeds.HOST_MIN_INTERVAL = 0.2
        start = time.monotonic()
        for host in ("a.test", "b.test", "c.test"):
            with feeds._host_slot(f"https://{host}/feed"):
                pass
        self.assertLess(time.monotonic() - start, 0.2)


class TestDeliveryDoesNotTouchReadState(unittest.TestCase):
    """Delivering to Telegram must never silently mark posts read."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name) / "t.sqlite3")
        self.src = self.store.add_source("medium_tag", "python")
        self.posts = [
            Post(f"g{i}", f"T{i}", f"https://x.test/{i}", None, None, self.src.id)
            for i in range(5)
        ]
        self.store.ingest(self.posts)

    def test_deliver_leaves_read_untouched(self):
        class Sink:
            def send_post(inner, post, label=None):
                pass

        self.assertEqual(self.store.stats()["unread"], 5)
        service.deliver(self.store, Sink(), limit=5, interval=0)
        self.assertEqual(self.store.stats()["pending"], 0)
        self.assertEqual(self.store.stats()["unread"], 5)

    def test_refetching_the_same_posts_leaves_read_untouched(self):
        self.store.mark_read(["g0", "g1"])
        service._ingest(self.store, self.posts)
        self.assertEqual(self.store.stats()["unread"], 3)


class TestRotation(unittest.TestCase):
    """Round-robin fetching: spread the load so one host is not burst-hit."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name) / "t.sqlite3")
        self.ids = [self.store.add_source("medium_tag", f"tag{i}").id for i in range(10)]

    def test_never_checked_sources_come_first(self):
        self.store.touch_sources(self.ids[:5])
        due = [s.value for s in self.store.sources_due(5)]
        self.assertEqual(sorted(due), sorted(f"tag{i}" for i in range(5, 10)))

    def test_rotation_covers_everything_then_wraps(self):
        seen = []
        for _ in range(5):                      # 5 passes of 2 = all 10
            batch = self.store.sources_due(2)
            seen += [s.value for s in batch]
            self.store.touch_sources(s.id for s in batch)
        self.assertEqual(sorted(seen), sorted(f"tag{i}" for i in range(10)))
        # next pass wraps back round to the oldest
        self.assertEqual([s.value for s in self.store.sources_due(2)], ["tag0", "tag1"])

    def test_a_failing_source_does_not_starve_the_queue(self):
        # touch_sources is called for attempted sources regardless of outcome
        for _ in range(3):
            batch = self.store.sources_due(1)
            self.store.touch_sources(s.id for s in batch)
        self.assertEqual([s.value for s in self.store.sources_due(1)], ["tag3"])

    def test_batch_larger_than_source_count_returns_all(self):
        self.assertEqual(len(self.store.sources_due(99)), 10)


class TestSeeding(unittest.TestCase):
    """Following a source can either swallow its backlog or hand it to you."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name) / "t.sqlite3")
        self.src = self.store.add_source("medium_tag", "software-architecture")
        self.backlog = [
            Post(f"g{i}", f"T{i}", f"https://x.test/{i}", None, None, self.src.id)
            for i in range(10)
        ]

    def test_seeded_backlog_is_invisible(self):
        self.store.ingest(self.backlog, mark_seen=True)
        self.assertEqual(self.store.stats()["unread"], 0)
        self.assertEqual(self.store.stats()["pending"], 0)

    def test_backfill_command_hands_the_backlog_back(self):
        self.store.ingest(self.backlog, mark_seen=True)
        restored = self.store.unseed_source(self.src.id)
        self.assertEqual(restored, 10)
        self.assertEqual(self.store.stats()["unread"], 10)
        self.assertEqual(self.store.stats()["pending"], 10)

    def test_unseed_only_touches_the_named_source(self):
        other = self.store.add_source("medium_tag", "python")
        self.store.ingest(self.backlog, mark_seen=True)
        self.store.ingest(
            [Post("o1", "O", "https://x.test/o", None, None, other.id)], mark_seen=True)
        self.store.unseed_source(self.src.id)
        self.assertEqual(self.store.stats()["unread"], 10)

    def test_find_source_normalises_its_lookup(self):
        self.assertEqual(
            self.store.find_source("medium_tag", "Software Architecture").id, self.src.id)
        self.assertIsNone(self.store.find_source("medium_tag", "nope"))


class TestSearch(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name) / "t.sqlite3")
        self.src = self.store.add_source("medium_tag", "security")
        self.other = self.store.add_source("medium_tag", "devops")
        self.store.ingest([
            Post("g1", "Finding IDOR in a REST API", "https://x.test/1", "Ann", None, self.src.id),
            Post("g2", "100% coverage is a lie", "https://x.test/2", "Bob", None, self.src.id),
            Post("g3", "snake_case vs camelCase", "https://x.test/3", "Ann", None, self.src.id),
            Post("g4", "Kubernetes autoscaling", "https://x.test/4", "Cid", None, self.other.id),
        ])

    def guids(self, *args, **kwargs):
        return sorted(p["guid"] for p in self.store.search(*args, **kwargs))

    def test_empty_query_returns_everything(self):
        self.assertEqual(len(self.guids("")), 4)

    def test_matches_title_author_and_source(self):
        self.assertEqual(self.guids("idor"), ["g1"])
        self.assertEqual(self.guids("ann"), ["g1", "g3"])
        self.assertEqual(self.guids("devops"), ["g4"])

    def test_all_terms_must_match(self):
        self.assertEqual(self.guids("idor rest"), ["g1"])
        self.assertEqual(self.guids("idor kubernetes"), [])

    def test_like_wildcards_are_literal(self):
        self.assertEqual(self.guids("100%"), ["g2"])
        self.assertEqual(self.guids("snake_case"), ["g3"])
        # A bare wildcard matches only rows that really contain that character,
        # instead of acting as a SQL wildcard and returning everything.
        self.assertEqual(self.guids("%"), ["g2"])
        self.assertEqual(self.guids("_"), ["g3"])
        self.assertEqual(self.guids("%%%"), [])

    def test_quote_in_query_is_data_not_sql(self):
        self.assertEqual(self.guids("' OR 1=1 --"), [])

    def test_source_filter(self):
        self.assertEqual(self.guids("", source_id=self.other.id), ["g4"])

    def test_unread_only_toggle(self):
        self.store.mark_read(["g1"])
        self.assertNotIn("g1", self.guids("", unread_only=True))
        self.assertIn("g1", self.guids("", unread_only=False))


class TestTelegramCallbacks(unittest.TestCase):
    """Tapping "Mark read" in Telegram must reach the database."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name) / "t.sqlite3")
        self.src = self.store.add_source("medium_tag", "python")
        self.store.ingest([Post("g1", "A post", "https://x.test/1", None, None, self.src.id)])
        self.answers = []
        self.edits = []
        outer = self

        class StubNotifier:
            def answer_callback(self, cid, text=""): outer.answers.append(text)
            def strike_message(self, chat, mid): outer.edits.append((chat, mid))

        self.notifier = StubNotifier()

    def row_id(self):
        return self.store.pending_delivery()[0].row_id

    def query(self, data):
        return {"id": "cb", "data": data,
                "message": {"message_id": 5, "chat": {"id": -100}}}

    def test_callback_data_fits_telegrams_64_byte_cap(self):
        post = self.store.pending_delivery()[0]
        self.assertIsNotNone(post.row_id)
        self.assertLessEqual(len(f"r:{post.row_id}".encode()), 64)

    def test_tap_marks_read_and_cancels_delivery(self):
        title = listener.handle_callback(self.store, self.notifier, self.query(f"r:{self.row_id()}"))
        self.assertEqual(title, "A post")
        self.assertEqual(self.store.stats()["unread"], 0)
        self.assertEqual(self.store.pending_count(), 0)
        self.assertEqual(self.answers, ["Marked read"])
        self.assertEqual(self.edits, [(-100, 5)])

    def test_tap_on_a_deleted_post_is_handled(self):
        self.assertIsNone(listener.handle_callback(self.store, self.notifier, self.query("r:99999")))
        self.assertIn("no longer", self.answers[0])

    def test_unrecognised_callback_data_is_ignored(self):
        for data in ("", "noop", "r:notanumber", "drop table posts"):
            with self.subTest(data=data):
                self.assertIsNone(
                    listener.handle_callback(self.store, self.notifier, self.query(data)))
        self.assertEqual(self.store.stats()["unread"], 1)

    def test_delivery_does_not_mark_read_by_itself(self):
        class Sink:
            def send_post(self, post, label=None): pass
        service.deliver(self.store, Sink(), limit=5, interval=0)
        self.assertEqual(self.store.pending_count(), 0)
        self.assertEqual(self.store.stats()["unread"], 1)


class TestNoDoubleDelivery(unittest.TestCase):
    """A post must never reach the channel twice."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name) / "t.sqlite3")
        self.src = self.store.add_source("medium_tag", "python")
        self.store.ingest([
            Post(f"g{i}", f"Post {i}", f"https://x.test/{i}", None, None, self.src.id)
            for i in range(5)
        ])
        self.sent = []
        outer = self

        class Recorder:
            def send_post(self, post, label=None):
                outer.sent.append(post.guid)

        self.notifier = Recorder()

    def test_running_twice_sends_nothing_the_second_time(self):
        service.deliver(self.store, self.notifier, limit=50, interval=0)
        count = len(self.sent)
        service.deliver(self.store, self.notifier, limit=50, interval=0)
        self.assertEqual(len(self.sent), count)

    def test_a_crash_mid_run_does_not_resend_what_went_out(self):
        outer = self

        class Crashes:
            def send_post(self, post, label=None):
                if len(outer.sent) == 2:
                    raise KeyboardInterrupt("simulated crash")
                outer.sent.append(post.guid)

        with self.assertRaises(KeyboardInterrupt):
            service.deliver(self.store, Crashes(), limit=50, interval=0)
        before = list(self.sent)
        service.deliver(self.store, self.notifier, limit=50, interval=0)
        self.assertEqual(set(before) & set(self.sent[len(before):]), set())

    def test_two_concurrent_runs_do_not_both_send(self):
        """The flag is written after the send, so the read-send window must be locked."""
        import threading
        gate = threading.Barrier(2)
        guard = threading.Lock()
        skipped = []
        outer = self

        class Slow:
            def send_post(self, post, label=None):
                with guard:
                    outer.sent.append(post.guid)

        def worker():
            gate.wait()
            try:
                service.deliver(outer.store, Slow(), limit=50, interval=0)
            except AlreadyRunning:
                skipped.append(True)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(sorted(self.sent), sorted(set(self.sent)))
        self.assertEqual(len(skipped), 1)

    def test_a_lost_reply_is_not_retried_into_a_duplicate(self):
        """Telegram got the message; only the response vanished. Retrying duplicates it."""
        calls = []

        class LostReply:
            def send_post(self, post, label=None):
                calls.append(post.guid)
                raise AmbiguousDelivery("no reply from Telegram")

        report = service.deliver(self.store, LostReply(), limit=50, interval=0)
        self.assertEqual(len(calls), 5)
        self.assertEqual(self.store.pending_count(), 0)   # never offered again
        self.assertEqual(report.delivered, 0)             # not counted as clean
        self.assertEqual(len(report.failed_sends), 5)
        self.assertTrue(all("uncertain" in msg for _, msg in report.failed_sends))

    def test_a_refused_connection_leaves_the_post_queued(self):
        class Refused:
            def send_post(self, post, label=None):
                raise DeliveryError("connection refused")

        service.deliver(self.store, Refused(), limit=50, interval=0)
        self.assertEqual(self.store.pending_count(), 5)   # will be retried


class TestHiddenPosts(unittest.TestCase):
    """A removed post must stay removed, whatever else happens afterwards."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Store(Path(self._tmp.name) / "t.sqlite3")
        self.src = self.store.add_source("medium_tag", "python")
        self.posts = [
            Post(f"g{i}", f"Post {i}", f"https://x.test/{i}", "Ann", None, self.src.id)
            for i in range(3)
        ]
        self.store.ingest(self.posts)
        self.store.hide(["g0"])

    def guids(self, rows):
        return sorted(r["guid"] if isinstance(r, dict) else r.guid for r in rows)

    def test_it_does_not_come_back_when_the_feed_is_fetched_again(self):
        fresh = service._ingest(self.store, self.posts)
        self.assertEqual(fresh, [])
        self.assertNotIn("g0", self.guids(self.store.unread()))
        self.assertNotIn("g0", self.guids(self.store.pending_delivery()))

    def test_it_is_gone_from_every_listing(self):
        self.assertNotIn("g0", self.guids(self.store.unread()))
        self.assertNotIn("g0", self.guids(self.store.search("", unread_only=True)))
        self.assertNotIn("g0", self.guids(self.store.search("", unread_only=False)))
        self.assertNotIn("g0", self.guids(self.store.search("Post 0", unread_only=False)))

    def test_it_is_never_sent_to_telegram(self):
        self.assertNotIn("g0", self.guids(self.store.pending_delivery()))

    def test_counts_leave_it_out(self):
        stats = self.store.stats()
        self.assertEqual((stats["posts"], stats["unread"], stats["hidden"]), (2, 2, 1))
        row = next(c for c in self.store.source_counts() if c["id"] == self.src.id)
        self.assertEqual((row["unread"], row["total"]), (2, 2))

    def test_re_read_on_its_source_does_not_resurrect_it(self):
        self.store.unseed_source(self.src.id)
        self.assertNotIn("g0", self.guids(self.store.unread()))
        self.assertNotIn("g0", self.guids(self.store.pending_delivery()))

    def test_prune_keeps_the_tombstone(self):
        self.store.prune(keep_days=0)
        self.assertEqual(service._ingest(self.store, self.posts[:1]), [])

    def test_it_can_be_hidden_by_url_as_well_as_guid(self):
        self.assertEqual(self.store.hide(["https://x.test/1"]), 1)
        self.assertEqual(self.store.stats()["hidden"], 2)

    def test_hidden_view_finds_it_and_unhide_restores_it(self):
        self.assertEqual(self.guids(self.store.search("", hidden=True)), ["g0"])
        self.assertEqual(self.store.unhide(["g0"]), 1)
        self.assertIn("g0", self.guids(self.store.unread()))
        # restored to the list, but not pushed back into the Telegram queue
        self.assertNotIn("g0", self.guids(self.store.pending_delivery()))

    def test_hiding_twice_or_hiding_nothing_is_harmless(self):
        self.assertEqual(self.store.hide(["g0"]), 0)
        self.assertEqual(self.store.hide([]), 0)
        self.assertEqual(self.store.hide(["no-such-guid"]), 0)


class TestFormatting(unittest.TestCase):
    def test_html_is_escaped(self):
        post = Post("g", "<b>Hi</b> & bye", "https://x.test/a?b=1&c=2", "A & B", None)
        rendered = format_post(post, "Medium tag: python")
        self.assertIn("&lt;b&gt;Hi&lt;/b&gt; &amp; bye", rendered)
        self.assertIn("a?b=1&amp;c=2", rendered)
        self.assertNotIn("<b>Hi</b>", rendered)


if __name__ == "__main__":
    unittest.main()
