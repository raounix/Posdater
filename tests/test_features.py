"""Tests for post bodies, saved posts, filters, OPML, digests and the reader's
HTML sanitiser.

Run with:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from posdater import listener, rules, service
from posdater.feeds import Post, parse
from posdater.htmlclean import excerpt, reading_minutes, sanitize, to_text
from posdater.notify import AmbiguousDelivery, DeliveryError, format_digest, format_post
from posdater.sources import from_feed_url, infer_kind, youtube_page_url
from posdater.store import Store

MEDIUM_RSS = b"""<?xml version="1.0"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"
     xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
  <item><title>Full post</title><link>https://medium.com/p/aaa</link>
    <guid>https://medium.com/p/aaa</guid><dc:creator>Ann</dc:creator>
    <content:encoded><![CDATA[<figure><img src="https://cdn-images-1.medium.com/max/1024/a.png"/></figure>
      <p>Hello <strong>world</strong>.</p><script>alert(1)</script>
      <img src="https://medium.com/_/stat?event=post" width="1" height="1"/>]]></content:encoded>
  </item>
  <item><title>Excerpt only</title><link>https://medium.com/p/bbb</link>
    <description><![CDATA[<p>Short teaser.</p> Continue reading on Medium \xc2\xbb]]></description>
  </item>
</channel></rss>"""

YOUTUBE_ATOM = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">
  <entry><title>A video</title><link rel="alternate" href="https://www.youtube.com/watch?v=x"/>
    <id>yt:video:x</id>
    <media:group>
      <media:thumbnail url="https://i.ytimg.com/vi/x/hqdefault.jpg" width="480" height="360"/>
      <media:description>Line one &lt;b&gt;
Line two</media:description>
    </media:group>
  </entry>
</feed>"""


def tmp_store(test: unittest.TestCase) -> Store:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return Store(Path(tmp.name) / "t.sqlite3")


class TestSanitiser(unittest.TestCase):
    def test_scripts_and_handlers_are_gone(self):
        html, _ = sanitize('<p onclick="x()">hi<script>evil()</script><style>p{}</style></p>'
                           '<iframe src="https://e"><p>inside</p></iframe><img src=x onerror=alert(1)>')
        self.assertNotIn("script", html)
        self.assertNotIn("evil", html)
        self.assertNotIn("onclick", html)
        self.assertNotIn("onerror", html)
        self.assertNotIn("iframe", html)
        self.assertNotIn("inside", html)
        self.assertIn("<p>hi</p>", html)

    def test_only_http_urls_survive(self):
        html, _ = sanitize('<a href="javascript:alert(1)">a</a><a href="data:text/html,x">b</a>'
                           '<a href=" JAVASCRIPT:alert(1)">c</a><a href="https://ok.test/">d</a>')
        self.assertNotIn("javascript", html.lower())
        self.assertNotIn("data:", html)
        self.assertIn('href="https://ok.test/"', html)
        self.assertIn('rel="noopener noreferrer nofollow"', html)

    def test_relative_urls_are_resolved_against_the_post(self):
        html, image = sanitize('<img src="/img/a.png">', "https://blog.test/posts/1")
        self.assertIn('src="https://blog.test/img/a.png"', html)
        self.assertEqual(image, "https://blog.test/img/a.png")

    def test_attribute_values_are_escaped(self):
        html, _ = sanitize('<a href="https://x.test/?a=1&b=&quot;><script>">t</a>')
        self.assertNotIn("<script", html)

    def test_unclosed_tags_are_balanced(self):
        html, _ = sanitize("<p><strong>bold <em>both")
        self.assertEqual(html, "<p><strong>bold <em>both</em></strong></p>")

    def test_text_helpers(self):
        self.assertEqual(to_text("<p>a</p><p>b &amp; c</p>"), "a b & c")
        self.assertTrue(excerpt("word " * 200, 50).endswith("…"))
        self.assertEqual(reading_minutes("<p>" + "w " * 460 + "</p>"), 2)


class TestBodies(unittest.TestCase):
    def test_full_content_is_kept_and_cleaned(self):
        full, teaser = parse(MEDIUM_RSS)
        self.assertIn("<strong>world</strong>", full.content)
        self.assertNotIn("alert", full.content)
        self.assertNotIn("_/stat", full.content)       # Medium's tracking pixel
        self.assertEqual(full.image, "https://cdn-images-1.medium.com/max/1024/a.png")
        self.assertEqual(full.summary, "Hello world.")

    def test_medium_continue_reading_is_dropped_from_the_excerpt(self):
        _, teaser = parse(MEDIUM_RSS)
        self.assertEqual(teaser.summary, "Short teaser.")

    def test_youtube_description_and_thumbnail(self):
        (video,) = parse(YOUTUBE_ATOM)
        self.assertEqual(video.image, "https://i.ytimg.com/vi/x/hqdefault.jpg")
        self.assertIn("Line one &lt;b&gt;", video.content)  # plain text stays text
        self.assertIn("Line two", video.summary)

    def test_old_rows_get_their_body_without_changing_state(self):
        store = tmp_store(self)
        src = store.add_source("medium_tag", "python")
        store.ingest([Post("g", "T", "https://x.test/g", source_id=src.id)], mark_seen=True)
        fresh = store.ingest([Post("g", "T", "https://x.test/g", source_id=src.id,
                                   summary="s", content="<p>c</p>", image="https://x.test/i.png")])
        self.assertEqual(fresh, [])
        post = store.search("", unread_only=False)[0]
        self.assertEqual((post["summary"], post["has_content"], post["read"]), ("s", 1, 1))
        self.assertEqual(store.pending_count(), 0)

    def test_search_covers_the_excerpt(self):
        store = tmp_store(self)
        store.ingest([Post("g", "Title", "https://x.test/g", summary="about kubernetes")])
        self.assertEqual(len(store.search("kubernetes")), 1)

    def test_telegram_message_carries_an_escaped_excerpt(self):
        text = format_post(Post("g", "T", "https://x.test", summary="a <b> & " + "x" * 400))
        self.assertIn("<i>a &lt;b&gt; &amp;", text)
        self.assertLess(len(text), 400)


class TestStarred(unittest.TestCase):
    def setUp(self):
        self.store = tmp_store(self)
        self.src = self.store.add_source("medium_tag", "python")
        self.store.ingest([Post(f"g{i}", f"P{i}", f"https://x.test/{i}", source_id=self.src.id)
                           for i in range(3)])

    def test_star_by_guid_or_url_and_list(self):
        self.assertEqual(self.store.set_starred(["g0", "https://x.test/1"]), 2)
        self.assertEqual({p["guid"] for p in self.store.search("", starred=True)}, {"g0", "g1"})
        self.assertEqual(self.store.stats()["starred"], 2)
        self.assertEqual(self.store.set_starred(["g0"], False), 1)
        self.assertEqual(self.store.stats()["starred"], 1)

    def test_starred_posts_survive_prune(self):
        self.store.set_starred(["g0"])
        self.store.mark_all_read()
        self.store.prune(keep_days=0)
        self.assertEqual([p["guid"] for p in self.store.search("", unread_only=False)], ["g0"])

    def test_starring_a_removed_post_restores_it(self):
        self.store.hide(["g2"])
        self.store.set_starred(["g2"])
        self.assertIn("g2", [p["guid"] for p in self.store.search("", starred=True)])

    def test_mark_unread_does_not_requeue(self):
        self.store.mark_read(["g0"])
        self.assertEqual(self.store.mark_unread(["g0"]), 1)
        self.assertIn("g0", [p["guid"] for p in self.store.unread()])
        self.assertNotIn("g0", [p.guid for p in self.store.pending_delivery()])

    def test_save_button_in_telegram(self):
        answers, saved = [], []

        class Stub:
            def answer_callback(self, cid, text=""): answers.append(text)
            def mark_saved(self, chat, mid, row): saved.append(row)
            def strike_message(self, chat, mid): raise AssertionError("save must keep Mark read")

        row = self.store.pending_delivery()[0].row_id
        query = {"id": "c", "data": f"s:{row}", "message": {"message_id": 1, "chat": {"id": 2}}}
        self.assertIsNotNone(listener.handle_callback(self.store, Stub(), query))
        self.assertEqual(answers, ["Saved for later"])
        self.assertEqual(saved, [row])
        self.assertEqual(self.store.stats()["starred"], 1)
        self.assertEqual(self.store.stats()["unread"], 3)   # saving is not reading

    def test_activity_counts_only_what_you_read(self):
        self.store.ingest([Post("seen", "S", "https://x.test/s")], mark_seen=True)
        self.store.mark_read(["g0", "g1"])
        days = self.store.activity(7)
        self.assertEqual(len(days), 7)
        self.assertEqual(days[-1]["read"], 2)

    def test_random_unread(self):
        ids = {self.store.random_unread() for _ in range(20)}
        self.assertTrue(ids)
        self.store.mark_all_read()
        self.assertIsNone(self.store.random_unread())


class TestRules(unittest.TestCase):
    def setUp(self):
        self.store = tmp_store(self)
        self.ml = self.store.add_source("medium_tag", "machine-learning")
        self.py = self.store.add_source("medium_tag", "python")

    def post(self, guid, title, source):
        return Post(guid, title, f"https://x.test/{guid}", source_id=source.id)

    def test_whole_word_case_insensitive(self):
        self.assertTrue(rules.matches("AI", "What ai can do"))
        self.assertFalse(rules.matches("AI", "How to maintain code"))
        self.assertTrue(rules.matches("machine learning", "Intro to Machine Learning!"))
        self.assertTrue(rules.matches("c++", "Modern C++ tips"))

    def test_mute_and_require_on_ingest(self):
        self.store.add_rule("mute", "crypto")
        self.store.add_rule("require", "transformer", self.ml.id)
        posts = [
            self.post("a", "Crypto is back", self.py),
            self.post("b", "Python tips", self.py),
            self.post("c", "Transformers explained", self.ml),   # whole word: no match
            self.post("d", "A transformer from scratch", self.ml),
            self.post("e", "Random forests", self.ml),
        ]
        fresh = service._ingest(self.store, posts)
        self.assertEqual(sorted(p.guid for p in fresh), ["b", "d"])
        # Filtered posts are stored, read and never delivered, so a refetch
        # does not judge them new again.
        self.assertEqual(service._ingest(self.store, posts), [])
        self.assertEqual(sorted(p.guid for p in self.store.pending_delivery()), ["b", "d"])

    def test_new_rule_sweeps_unread_but_not_saved(self):
        self.store.ingest([self.post("a", "Crypto news", self.py),
                           self.post("b", "Crypto saved", self.py),
                           self.post("c", "Python", self.py)])
        self.store.set_starred(["b"])
        self.store.add_rule("mute", "crypto")
        self.assertEqual(service.apply_rules_to_unread(self.store), 1)
        self.assertEqual(sorted(p["guid"] for p in self.store.unread()), ["b", "c"])

    def test_rule_validation(self):
        with self.assertRaises(ValueError):
            self.store.add_rule("require", "x")            # needs a source
        with self.assertRaises(ValueError):
            self.store.add_rule("mute", "   ")
        with self.assertRaises(ValueError):
            self.store.add_rule("mute", "x", source_id=9999)
        first = self.store.add_rule("mute", "x")
        self.assertEqual(self.store.add_rule("mute", "x"), first)  # idempotent

    def test_unfollowing_drops_its_rules(self):
        self.store.add_rule("require", "x", self.ml.id)
        self.store.remove_source_by_id(self.ml.id)
        self.assertEqual(self.store.rules(), [])


class TestOpml(unittest.TestCase):
    def test_round_trip_and_dedupe(self):
        a = tmp_store(self)
        a.add_source("medium_tag", "python")
        a.add_source("medium_user", "@ann")
        a.add_source("youtube", "UC" + "a" * 22)
        a.add_source("rss", "https://blog.test/feed")
        text = service.export_opml(a)

        b = tmp_store(self)
        b.add_source("medium_tag", "python")
        report = service.import_opml(b, text)
        self.assertEqual(len(report.added), 3)
        self.assertEqual(report.existing, ["python"])
        self.assertEqual({(s.kind, s.value) for s in b.sources()},
                         {(s.kind, s.value) for s in a.sources()})

    def test_imported_sources_seed_on_first_fetch(self):
        store = tmp_store(self)
        service.import_opml(store, '<opml version="2.0"><body>'
                                   '<outline xmlUrl="https://medium.com/feed/tag/go"/></body></opml>',
                            backfill=False)
        (source,) = store.sources()
        self.assertEqual(store.unseeded_source_ids(), {source.id})
        backlog = [Post("old", "Old", "https://x.test/o", source_id=source.id)]
        self.assertEqual(service._ingest(store, backlog), [])
        self.assertEqual(store.pending_count(), 0)
        store.mark_seeded(source.id)
        new = [Post("new", "New", "https://x.test/n", source_id=source.id)]
        self.assertEqual(len(service._ingest(store, new)), 1)

    def test_hostile_or_broken_files_are_refused(self):
        store = tmp_store(self)
        for bad in ('<!DOCTYPE x [<!ENTITY a "aaaa">]><opml/>', "<html/>", "not xml"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                service.import_opml(store, bad)

    def test_feed_url_mapping(self):
        self.assertEqual(from_feed_url("https://medium.com/feed/tag/python"), ("medium_tag", "python"))
        self.assertEqual(from_feed_url("https://medium.com/feed/@Ann"), ("medium_user", "@ann"))
        self.assertEqual(from_feed_url("https://medium.com/feed/some-pub"), ("medium_publication", "some-pub"))
        self.assertEqual(from_feed_url("https://blog.test/rss"), ("rss", "https://blog.test/rss"))


class TestYouTubeHandles(unittest.TestCase):
    def test_handle_forms_resolve_to_a_page(self):
        for value in ("@name", "https://www.youtube.com/@name", "youtube.com/@name",
                      "https://m.youtube.com/c/name", "https://www.youtube.com/user/name"):
            with self.subTest(value=value):
                self.assertIsNotNone(youtube_page_url(value))
        self.assertIsNone(youtube_page_url("UC" + "a" * 22))
        self.assertIsNone(youtube_page_url("https://evil.test/@name"))
        self.assertEqual(infer_kind("https://www.youtube.com/@name"), "youtube")

    def test_channel_id_is_read_from_the_page(self):
        from posdater.feeds import FeedError, resolve_youtube_channel
        channel = "UC" + "b" * 22

        class Page:
            def __init__(self, body): self.body = body
            def get(self, url, **kw):
                body = self.body

                class Raw:
                    def read(self, n, decode_content=True): return body

                class Response:
                    raw = Raw()
                    def raise_for_status(self): pass
                    def close(self): pass
                return Response()

        page = f'<html><link rel="canonical" href="https://www.youtube.com/channel/{channel}">'.encode()
        self.assertEqual(resolve_youtube_channel("https://www.youtube.com/@x", Page(page)), channel)
        with self.assertRaises(FeedError):
            resolve_youtube_channel("https://www.youtube.com/@x", Page(b"<html>consent</html>"))
        with self.assertRaises(FeedError):
            resolve_youtube_channel("https://evil.test/@x", Page(page))


class TestDigest(unittest.TestCase):
    def setUp(self):
        self.store = tmp_store(self)
        self.a = self.store.add_source("medium_tag", "python")
        self.b = self.store.add_source("medium_tag", "go")
        self.store.ingest([Post(f"a{i}", f"Python post {i} " + "x" * 60, f"https://x.test/a{i}",
                                source_id=self.a.id) for i in range(40)]
                          + [Post(f"b{i}", f"Go <post> {i}", f"https://x.test/b{i}",
                                  source_id=self.b.id) for i in range(40)])

    def test_messages_fit_and_cover_every_post_once(self):
        labels = {self.a.id: "python", self.b.id: "go"}
        messages = format_digest(self.store.pending_delivery(limit=100), labels)
        self.assertGreater(len(messages), 1)
        guids = [p.guid for _, posts in messages for p in posts]
        self.assertEqual(len(guids), 80)
        self.assertEqual(len(set(guids)), 80)
        for text, _ in messages:
            self.assertLessEqual(len(text), 3600)
            self.assertNotIn("<post>", text)
        self.assertTrue(messages[0][0].startswith("📰"))
        # A message that starts mid-source repeats the source's heading.
        self.assertTrue(messages[1][0].startswith("<b>"))

    def test_digest_delivery_marks_only_what_was_sent(self):
        sent = []

        class Flaky:
            def send(self, text, reply_markup=None, preview=True):
                if sent:
                    raise DeliveryError("down")
                sent.append(text)

        report = service.deliver(self.store, Flaky(), limit=100, interval=0, digest=True)
        self.assertEqual(len(sent), 1)
        self.assertGreater(report.delivered, 0)
        self.assertEqual(self.store.pending_count(), 80 - report.delivered)
        self.assertEqual(len(report.failed_sends), 1)

    def test_uncertain_digest_is_not_resent(self):
        class Lost:
            def send(self, text, reply_markup=None, preview=True):
                raise AmbiguousDelivery("timeout")

        service.deliver(self.store, Lost(), limit=100, interval=0, digest=True)
        self.assertEqual(self.store.pending_count(), 0)


if __name__ == "__main__":
    unittest.main()
