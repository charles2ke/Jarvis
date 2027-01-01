"""Additional contracts for time and reminder review fixes."""

import os
import unittest
from datetime import datetime
from unittest import mock

from jarvis import when
from jarvis.assistant import Assistant
from jarvis.memory import Memory


NOW = datetime(2026, 12, 29, 10, 0)


class TimeReviewMoreTests(unittest.TestCase):
    def setUp(self):
        patched = mock.patch.dict(os.environ)
        patched.start()
        self.addCleanup(patched.stop)
        for name in list(os.environ):
            if name.startswith("JARVIS_") and name != "JARVIS_REQUIRE_PROJECTS":
                del os.environ[name]
        self.now = NOW
        self.memory = Memory(None)
        self.jarvis = Assistant(memory=self.memory, now=lambda: self.now, web_search="off")

    def test_overlong_split_raises_when_limit_is_given(self):
        text = "call mum " + ("x " * 100)
        with self.assertRaises(when.WhenError):
            when.split(text, NOW, 200)

    def test_overlong_direct_reminder_is_reported(self):
        text = "call mum " + ("x " * 100)
        reply = self.jarvis.respond(f"remind me to {text} in 5 minutes")
        self.assertIn("more than 200 characters", reply)
        self.assertIsNone(self.memory.get("reminders"))

    def test_overlong_follow_up_answer_is_reported(self):
        reply = self.jarvis.respond("set a reminder")
        self.assertIn("What should I remind you about?", reply)
        reply = self.jarvis.respond("call mum " + ("x " * 100))
        self.assertIn("more than 200 characters", reply)
        self.assertIsNone(self.memory.get("reminders"))

    def test_negative_spelled_duration_is_rejected(self):
        with self.assertRaises(when.WhenError):
            when.parse("in negative five minutes", NOW)

    def test_out_of_range_duration_is_reported_without_hiding_ambiguity(self):
        reply = self.jarvis.respond("set a timer for 3000000 days")
        self.assertIn("too far away", reply)
        self.assertIsNone(self.memory.get("reminders"))
        with self.assertRaises(when.Ambiguous):
            when.parse("7", NOW)

    def test_negative_duration_alarm_is_not_saved(self):
        reply = self.jarvis.respond("set an alarm in negative five minutes")
        self.assertIn("duration cannot be negative", reply)
        self.assertIsNone(self.memory.get("reminders"))

    def test_negative_numeric_timer_is_not_saved(self):
        reply = self.jarvis.respond("set a -5 minute egg timer")
        self.assertIn("duration cannot be negative", reply.lower())
        self.assertIsNone(self.memory.get("reminders"))

    def test_tomorrow_trailing_hour_is_read(self):
        with self.assertRaises(when.Ambiguous):
            when.parse("tomorrow 7", NOW)
        moment = when.parse("tomorrow 7", NOW, "am")
        self.assertEqual(moment.at, datetime(2026, 12, 30, 7))

    def test_for_prefixed_clock_and_iso_date_split(self):
        task, clock = when.split("for 5pm to call mum", NOW)
        self.assertEqual(task, "to call mum")
        self.assertIn("5pm", clock)
        task, day = when.split("remind me to call mum 2027-01-02 at 5pm", NOW)
        self.assertEqual(task, "remind me to call mum")
        self.assertIn("2027-01-02", day)

    def test_duration_prefix_sets_timer_name_and_duration(self):
        reply = self.jarvis.respond("set a 5 minute egg timer")
        self.assertIn("Timer 'egg' set for 5 minutes", reply)
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["text"], "egg")
        self.assertEqual(entry["kind"], "timer")

    def test_multiunit_duration_prefix_is_kept_whole(self):
        self.jarvis.respond("set a 1 hour 30 minute pasta timer")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["text"], "pasta")
        self.assertEqual(entry["due"], "2026-12-29T11:30:00")

    def test_duration_prefix_preserves_body_timer_name(self):
        self.jarvis.respond("set a 5 minute timer called tea")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["text"], "tea")
        self.assertEqual(entry["due"], "2026-12-29T10:05:00")

    def test_for_duration_preserves_task_text(self):
        task, expression = when.split("for 10 minutes to call mum", NOW)
        self.assertEqual(task, "to call mum")
        self.assertEqual(when.parse(expression, NOW).at, datetime(2026, 12, 29, 10, 10))
        self.jarvis.respond("set a reminder for 10 minutes to call mum")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["text"], "call mum")
        self.assertEqual(entry["due"], "2026-12-29T10:10:00")

    def test_timer_without_duration_preserves_label_for_follow_up(self):
        reply = self.jarvis.respond("set an egg timer")
        self.assertIn("For how long?", reply)
        self.jarvis.respond("5 minutes")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["text"], "egg")
        self.assertEqual(entry["due"], "2026-12-29T10:05:00")

    def test_clock_cancellation_accepts_minute_meridiem_forms(self):
        self.jarvis.respond("set an alarm at 7:30am")
        reply = self.jarvis.respond("cancel my 7:30am alarm")
        self.assertIn("Cancelled", reply)
        self.assertIsNone(self.memory.get("reminders"))

    def test_hour_only_cancellation_does_not_match_half_hour_alarm(self):
        self.jarvis.respond("set an alarm at 7:30am")
        reply = self.jarvis.respond("cancel my 7am alarm")
        self.assertIn("could not find", reply)
        self.assertEqual(len(self.memory.get("reminders")), 1)
        self.jarvis.respond("set an alarm at 7am")
        reply = self.jarvis.respond("cancel my 7am alarm")
        self.assertIn("Cancelled:", reply)
        remaining = self.memory.get("reminders")
        self.assertEqual(len(remaining), 1)
        self.assertEqual(datetime.fromisoformat(remaining[0]["due"]).minute, 30)

    def test_list_removal_does_not_cancel_an_alarm(self):
        self.jarvis.respond("set an alarm at 7am")
        self.jarvis.respond("add egg timer to my shopping list")
        self.assertIn("egg timer", self.memory.get("grocery_list"))
        self.jarvis.respond("remove egg timer from my shopping list")
        self.assertEqual(len(self.memory.get("reminders")), 1)
        self.assertNotIn("egg timer", self.memory.get("grocery_list") or [])

    def test_poetry_requests_do_not_route_to_reminders(self):
        for text in ("create a poem about my alarm", "make a haiku about the timer"):
            with self.subTest(text=text):
                resolved = self.jarvis._resolve(text)
                self.assertIsNotNone(resolved)
                self.assertNotEqual(resolved[0].name, "reminders")

    def test_poem_label_is_allowed_on_actual_alarm(self):
        reply = self.jarvis.respond("set an alarm called poem at 7am")
        self.assertIn("Alarm", reply)
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["text"], "poem")


if __name__ == "__main__":
    unittest.main()
