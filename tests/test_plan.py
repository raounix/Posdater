"""Tests for the daily reading plan.

Run with:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from posdater import listener, plan
from posdater.feeds import Post
from posdater.store import Store

TUESDAY = date(2026, 12, 1)            # weekday() == 1
FULL_BODY = "<p>" + "word " * 1500 + "</p>"   # ~7 minutes
HUGE_BODY = "<p>" + "word " * 12000 + "</p>"  # ~55 minutes


def iso(days_ago: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()


class PlanCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "t.sqlite3")
        self.sec1 = self.store.add_source("medium_tag", "bug-bounty")
        self.sec2 = self.store.add_source("medium_tag", "hackerone")
        self.js = self.store.add_source("medium_tag", "javascript")
        self.store.set_source_topic(self.sec1.id, "Security")
        self.store.set_source_topic(self.sec2.id, "security")
        self.store.set_source_topic(self.js.id, "javascript")

    def add(self, guid, source, days_ago=1.0, content=FULL_BODY):
        self.store.ingest([Post(guid, f"Post {guid}", f"https://x.test/{guid}",
                                published=iso(days_ago), source_id=source.id, content=content)])

    def guids(self, status):
        return [i["guid"] for i in status["items"]]


class TestPicking(PlanCase):
    def test_topics_are_normalised(self):
        self.assertEqual(self.store.topics(), ["javascript", "security"])

    def test_the_days_topic_and_one_post_per_source(self):
        for i in range(3):
            self.add(f"s1-{i}", self.sec1, days_ago=i)
            self.add(f"s2-{i}", self.sec2, days_ago=i)
            self.add(f"js-{i}", self.js, days_ago=0)
        plan.save_settings(self.store, size=2, schedule={"1": "security"})
        status = plan.build(self.store, TUESDAY)
        self.assertEqual(status["topic"], "security")
        self.assertEqual(sorted(self.guids(status)), ["s1-0", "s2-0"])

    def test_saved_first_then_fits_a_break_then_newest(self):
        self.add("old-saved", self.js, days_ago=20)
        self.add("huge", self.js, days_ago=0, content=HUGE_BODY)
        self.add("teaser", self.js, days_ago=0, content="<p>short</p>")
        self.add("fits", self.js, days_ago=2)
        self.store.set_starred(["old-saved"])
        plan.save_settings(self.store, size=4)
        self.assertEqual(self.guids(plan.build(self.store, TUESDAY)),
                         ["old-saved", "fits", "teaser", "huge"])

    def test_a_dry_topic_is_filled_from_anywhere(self):
        self.add("s", self.sec1)
        self.add("j1", self.js)
        self.add("j2", self.js)
        plan.save_settings(self.store, size=3, schedule={"1": "security"})
        status = plan.build(self.store, TUESDAY)
        self.assertEqual(self.guids(status)[0], "s")
        self.assertEqual(len(status["items"]), 3)

    def test_nothing_unread_means_no_plan(self):
        status = plan.build(self.store, TUESDAY)
        self.assertEqual((status["total"], status["complete"]), (0, False))
        self.assertFalse(self.store.has_plan(TUESDAY.isoformat()))


class TestPlanLifecycle(PlanCase):
    def setUp(self):
        super().setUp()
        for i in range(6):
            self.add(f"p{i}", self.js, days_ago=i)

    def test_build_is_stable_through_the_day(self):
        first = self.guids(plan.build(self.store, TUESDAY))
        self.add("brand-new", self.js, days_ago=0)
        self.assertEqual(self.guids(plan.build(self.store, TUESDAY)), first)

    def test_reading_ticks_it_off(self):
        status = plan.build(self.store, TUESDAY)
        self.store.mark_read([status["items"][0]["guid"]])
        status = plan.status(self.store, TUESDAY)
        self.assertEqual((status["done"], status["total"], status["complete"]), (1, 3, False))
        self.store.mark_read(self.guids(status))
        self.assertTrue(plan.status(self.store, TUESDAY)["complete"])

    def test_rebuild_keeps_what_was_read_and_picks_new_ones(self):
        first = self.guids(plan.build(self.store, TUESDAY))
        self.store.mark_read([first[0]])
        second = self.guids(plan.build(self.store, TUESDAY, rebuild=True))
        self.assertEqual(second[0], first[0])
        self.assertEqual(len(second), 3)
        self.assertFalse(set(second[1:]) & set(first[1:]))

    def test_replace_swaps_one(self):
        first = self.guids(plan.build(self.store, TUESDAY))
        after = self.guids(plan.replace(self.store, first[1], TUESDAY))
        self.assertEqual((after[0], after[2]), (first[0], first[2]))
        self.assertNotIn(after[1], first)
        with self.assertRaises(ValueError):
            plan.replace(self.store, "not-planned", TUESDAY)

    def test_yesterdays_skipped_posts_are_not_offered_again(self):
        monday = TUESDAY - timedelta(days=1)
        yesterday = self.guids(plan.build(self.store, monday))
        today = self.guids(plan.build(self.store, TUESDAY))
        self.assertFalse(set(yesterday) & set(today))


class TestStreak(PlanCase):
    def finish(self, day, guid):
        self.add(guid, self.js)
        self.store.save_plan(day.isoformat(), [guid], None)
        self.store.mark_read([guid])

    def test_counts_finished_days_and_skips_days_without_a_plan(self):
        self.finish(TUESDAY - timedelta(days=4), "a")
        self.finish(TUESDAY - timedelta(days=2), "b")   # day -3 had no plan: not a break
        self.finish(TUESDAY - timedelta(days=1), "c")
        self.add("today", self.js)
        self.store.save_plan(TUESDAY.isoformat(), ["today"], None)
        self.assertEqual(plan.streak(self.store, TUESDAY), 3)    # today in progress
        self.store.mark_read(["today"])
        self.assertEqual(plan.streak(self.store, TUESDAY), 4)

    def test_an_unfinished_day_breaks_it(self):
        self.finish(TUESDAY - timedelta(days=3), "a")
        self.add("missed", self.js)
        self.store.save_plan((TUESDAY - timedelta(days=2)).isoformat(), ["missed"], None)
        self.finish(TUESDAY - timedelta(days=1), "c")
        self.assertEqual(plan.streak(self.store, TUESDAY), 1)


class TestExpiryAndNotes(PlanCase):
    def test_old_unread_goes_but_saved_and_todays_plan_stay(self):
        self.add("old", self.js, days_ago=30)
        self.add("old-saved", self.js, days_ago=30)
        self.add("old-planned", self.js, days_ago=30)
        self.add("fresh", self.js, days_ago=1)
        self.store.set_starred(["old-saved"])
        self.store.save_plan(datetime.now().date().isoformat(), ["old-planned"], None)
        self.assertEqual(self.store.expire_unread(14), 1)
        unread = {p["guid"] for p in self.store.unread()}
        self.assertEqual(unread, {"old-saved", "old-planned", "fresh"})
        self.assertEqual(self.store.pending_count(), 3)
        self.assertEqual(sum(d["read"] for d in self.store.activity(7)), 0)  # not "you read it"

    def test_notes(self):
        self.add("n", self.js)
        row = plan.build(self.store, TUESDAY)["items"][0]["id"]
        self.assertTrue(self.store.set_note(row, "  a lesson  "))
        (note,) = self.store.notes(7)
        self.assertEqual((note["note"], note["topic"]), ("a lesson", "javascript"))
        self.store.set_note(row, "")
        self.assertEqual(self.store.notes(7), [])

    def test_settings_are_validated_and_persisted(self):
        with self.assertRaises(ValueError):
            plan.save_settings(self.store, size=0)
        with self.assertRaises(ValueError):
            plan.save_settings(self.store, schedule={"9": "x"})
        plan.save_settings(self.store, size=5, schedule={"0": "  Security "})
        loaded = plan.load_settings(self.store)
        self.assertEqual((loaded.size, loaded.topic_for(TUESDAY - timedelta(days=1))), (5, "security"))


class TestTelegram(PlanCase):
    def setUp(self):
        super().setUp()
        for i in range(3):
            self.add(f"p{i}", self.js)
        self.status = plan.build(self.store, datetime.now().date())

    def test_messages(self):
        text = plan.morning_message(self.status)
        self.assertIn("Today's reading", text)
        self.assertEqual(text.count("https://x.test/"), 3)
        self.store.mark_read(["p0", "p1", "p2"])
        done = plan.status(self.store)
        self.assertIsNone(plan.reminder_message(done))
        self.assertEqual(plan.keyboard(done)["inline_keyboard"][0][0]["callback_data"], "noop")

    def test_keyboard_fits_telegram_limits(self):
        for button in plan.keyboard(self.status)["inline_keyboard"][0]:
            self.assertLessEqual(len(button["callback_data"].encode()), 64)

    def test_tap_marks_read_and_redraws_the_row(self):
        calls = {"answers": [], "keyboards": []}

        class Stub:
            def answer_callback(self, cid, text=""): calls["answers"].append(text)
            def set_keyboard(self, chat, mid, markup): calls["keyboards"].append(markup)

        first = self.status["items"][0]
        query = {"id": "c", "data": f"p:{first['id']}",
                 "message": {"message_id": 1, "chat": {"id": 2}}}
        self.assertIsNotNone(listener.handle_callback(self.store, Stub(), query))
        self.assertEqual(calls["answers"], ["1 of 3 read"])
        row = calls["keyboards"][0]["inline_keyboard"][0]
        self.assertEqual([b["text"] for b in row], ["✅ 1", "✓ 2", "✓ 3"])


if __name__ == "__main__":
    unittest.main()
