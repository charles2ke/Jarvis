"""Absolute reminder deadlines around local daylight-saving transitions."""

import os
import time
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jarvis.assistant import Assistant
from jarvis.memory import Memory


@unittest.skipUnless(hasattr(time, "tzset"), "local TZ changes require time.tzset")
class ReminderDaylightSavingTests(unittest.TestCase):
    def setUp(self):
        self.original_tz = os.environ.get("TZ")
        try:
            ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            self.skipTest("America/New_York timezone data is unavailable")
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        self.addCleanup(self.restore_timezone)
        if datetime(2026, 1, 1).astimezone().utcoffset() != -timedelta(hours=5):
            self.skipTest("the local timezone database cannot resolve America/New_York")
        self.now = datetime(2026, 3, 8, 1, 30)
        self.memory = Memory(None)
        self.jarvis = self.assistant(self.memory)

    def restore_timezone(self):
        if self.original_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.original_tz
        time.tzset()

    def assistant(self, memory):
        return Assistant(memory=memory, now=lambda: self.now, web_search="off")

    def test_relative_deadline_is_elapsed_time_and_survives_reload(self):
        self.jarvis.respond("set a tea timer for 1 hour")
        saved = self.memory.get("reminders")
        self.assertEqual(saved[0]["deadline"], "2026-03-08T07:30:00+00:00")
        reloaded = Memory(None)
        reloaded.set("reminders", saved)
        self.jarvis = self.assistant(reloaded)

        self.now = datetime(2026, 3, 8, 3, 29)
        self.assertEqual(self.jarvis.due_notices(), [])
        self.assertIn("1 minute left", self.jarvis.respond("show my timers"))
        self.now = datetime(2026, 3, 8, 3, 30)
        self.assertEqual(self.jarvis.due_notices(), ["Timer: tea."])

    def test_snooze_uses_elapsed_time_across_the_clock_jump(self):
        self.now = datetime(2026, 3, 8, 1, 45)
        self.jarvis.respond("set a timer for 10 minutes")
        self.now = datetime(2026, 3, 8, 1, 55)
        self.assertEqual(self.jarvis.due_notices(), ["Timer: time is up."])
        self.jarvis.respond("snooze")
        self.assertEqual(
            self.memory.get("reminders")[0]["deadline"],
            "2026-03-08T07:05:00+00:00",
        )

        self.now = datetime(2026, 3, 8, 3, 4)
        self.assertEqual(self.jarvis.due_notices(), [])
        self.now = datetime(2026, 3, 8, 3, 5)
        self.assertEqual(self.jarvis.due_notices(), ["Timer: time is up."])

    def test_daily_wall_clock_recurrence_keeps_its_local_time(self):
        self.now = datetime(2026, 3, 7, 1, 0)
        self.jarvis.respond("set an alarm every day at 1:30am")
        self.assertNotIn("deadline", self.memory.get("reminders")[0])
        self.now = datetime(2026, 3, 7, 1, 30)
        self.assertEqual(len(self.jarvis.due_notices()), 1)

        self.now = datetime(2026, 3, 8, 1, 30)
        self.assertEqual(len(self.jarvis.due_notices()), 1)
        next_alarm = self.memory.get("reminders")[0]
        self.assertEqual(next_alarm["due"], "2026-03-09T01:30:00")
        self.assertNotIn("deadline", next_alarm)
        self.assertIn("next tomorrow at 01:30", self.jarvis.respond("show my alarms"))

    def test_relative_deadline_distinguishes_the_fall_back_fold(self):
        self.now = datetime(2026, 11, 1, 1, 30, fold=0)
        self.jarvis.respond("set a timer for 1 hour")
        saved = self.memory.get("reminders")[0]
        self.assertEqual(saved["deadline"], "2026-11-01T06:30:00+00:00")

        self.now = datetime(2026, 11, 1, 1, 30, fold=1)
        self.assertEqual(self.jarvis.due_notices(), ["Timer: time is up."])

    def test_clock_timer_uses_an_absolute_deadline_after_setting(self):
        self.now = datetime(2026, 11, 1, 0, 30)
        self.jarvis.respond("set a timer for 1:30am")
        self.assertEqual(
            self.memory.get("reminders")[0]["deadline"],
            "2026-11-01T05:30:00+00:00",
        )
        self.now = datetime(2026, 11, 1, 1, 30, fold=0)
        self.assertEqual(self.jarvis.due_notices(), ["Timer: time is up."])

    def test_aware_now_uses_the_established_local_wall_clock_convention(self):
        self.now = datetime(2026, 3, 8, 1, 30, tzinfo=timezone.utc)
        self.jarvis.respond("set a timer for 1 hour")
        self.assertIn("1 hour left", self.jarvis.respond("show my timers"))
        self.assertEqual(self.jarvis.due_notices(), [])
        self.now = datetime(2026, 3, 8, 3, 30, tzinfo=timezone.utc)
        self.assertEqual(self.jarvis.due_notices(), ["Timer: time is up."])

    def test_fall_back_alarm_stays_wall_clock_based_and_fires_once(self):
        self.now = datetime(2026, 11, 1, 0, 30)
        self.jarvis.respond("set an alarm every day at 1:30am")
        self.assertNotIn("deadline", self.memory.get("reminders")[0])

        self.now = datetime(2026, 11, 1, 1, 30, fold=0)
        self.assertEqual(len(self.jarvis.due_notices()), 1)
        self.now = datetime(2026, 11, 1, 1, 30, fold=1)
        self.assertEqual(self.jarvis.due_notices(), [])

    def test_fall_back_snooze_can_target_the_second_fold(self):
        self.now = datetime(2026, 11, 1, 0, 30)
        self.jarvis.respond("set an alarm every day at 1:30am")
        self.now = datetime(2026, 11, 1, 1, 30, fold=0)
        self.assertEqual(len(self.jarvis.due_notices()), 1)
        self.jarvis.respond("snooze for 1 hour")
        snoozed = next(
            (entry for entry in self.memory.get("reminders") if "deadline" in entry),
            None,
        )
        self.assertIsNotNone(snoozed)
        self.assertEqual(
            snoozed.get("deadline"),
            "2026-11-01T06:30:00+00:00",
        )

        self.now = datetime(2026, 11, 1, 1, 29, fold=1)
        self.assertEqual(self.jarvis.due_notices(), [])
        self.now = datetime(2026, 11, 1, 1, 30, fold=1)
        self.assertEqual(len(self.jarvis.due_notices()), 1)


if __name__ == "__main__":
    unittest.main()
