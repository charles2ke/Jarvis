"""Focused regressions for reminder review fixes."""

import os
import unittest
from datetime import datetime, timedelta
from unittest import mock

from jarvis.assistant import Assistant
from jarvis.memory import Memory


TUESDAY_MORNING = datetime(2026, 12, 29, 8, 0)


class ReminderReviewTests(unittest.TestCase):
    def setUp(self):
        patched = mock.patch.dict(os.environ)
        patched.start()
        self.addCleanup(patched.stop)
        for name in list(os.environ):
            if name.startswith("JARVIS_") and name != "JARVIS_REQUIRE_PROJECTS":
                del os.environ[name]
        self.now = TUESDAY_MORNING
        self.memory = Memory(None)
        self.jarvis = Assistant(memory=self.memory, now=lambda: self.now, web_search="off")

    def say(self, *messages):
        reply = ""
        for message in messages:
            reply = self.jarvis.respond(message)
        return reply

    def test_setting_pattern_does_not_claim_notes_or_list_items(self):
        self.say("add a note: replace the smoke alarm battery")
        self.assertNotIn("reminder", (self.memory.get("reminders") or []).__repr__())
        self.say("add a to-do: change the smoke alarm battery")
        self.assertNotIn("change the smoke alarm battery", (self.memory.get("reminders") or []).__repr__())
        self.say("add an egg timer to my shopping list")
        self.assertIsNone(self.memory.get("reminders"))

    def test_numeric_selection_honors_requested_kind(self):
        self.say("set a pasta timer for 5 minutes")
        self.say("cancel alarm 1")
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "timer")

    def test_cancelling_one_duplicate_removes_one_occurrence(self):
        self.say("set an alarm at 7am", "set an alarm at 7am")
        self.say("cancel alarm 1")
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)

    def test_identical_entries_keep_distinct_prompt_positions(self):
        self.say("set an alarm at 7am", "set an alarm at 7am")
        self.say("cancel my alarm")
        self.say("2")
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)

    def test_snooze_preserves_alarm_kind_and_text(self):
        self.say("set an alarm called tea for 9am")
        self.now += timedelta(hours=1)
        self.assertTrue(self.jarvis.due_notices())
        self.say("snooze for 5 minutes")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["kind"], "alarm")
        self.assertEqual(entry["text"], "tea")

        self.say("set an alarm for 10am")
        self.now += timedelta(minutes=55)
        self.assertIn("Alarm:", self.jarvis.due_notices()[0])

    def test_repeating_cancel_does_not_match_another_clock_time(self):
        self.now += timedelta(minutes=59)
        self.say("set an alarm every day at 9am", "set an alarm every day at 6pm")
        self.say("cancel my alarm")
        self.now += timedelta(minutes=1)
        self.assertTrue(self.jarvis.due_notices())
        self.say("1")
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["due"][11:16], "18:00")

    def test_explicit_clock_in_meridiem_followup_keeps_repetition(self):
        reply = self.say("set an alarm every weekday at 7")
        self.assertIn("morning or in the evening", reply)
        self.say("7am")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["repeat"], "weekdays")
        self.assertEqual(entry["due"][11:16], "07:00")

    def test_explicit_clock_with_minutes_keeps_repetition(self):
        reply = self.say("set an alarm every weekday at 7")
        self.assertIn("morning or in the evening", reply)
        self.say("7:30am")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["repeat"], "weekdays")
        self.assertEqual(entry["due"][11:16], "07:30")

    def test_explicit_clock_in_meridiem_followup_keeps_date(self):
        reply = self.say("set an alarm for 8 tomorrow")
        self.assertIn("morning or in the evening", reply)
        self.say("8:45pm")
        entry = self.memory.get("reminders")[0]
        self.assertFalse(entry["repeat"])
        self.assertEqual(entry["due"][:10], "2026-12-30")
        self.assertEqual(entry["due"][11:16], "20:45")


if __name__ == "__main__":
    unittest.main()
