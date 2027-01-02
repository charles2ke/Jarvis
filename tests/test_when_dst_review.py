import os
import time
import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jarvis import when
from jarvis.assistant import Assistant
from jarvis.memory import Memory


@unittest.skipUnless(hasattr(time, "tzset"), "local TZ changes require time.tzset")
class WhenDstReviewTests(unittest.TestCase):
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

    def restore_timezone(self):
        if self.original_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.original_tz
        time.tzset()

    def test_explicit_clock_clarification_preserves_day_across_dst_gap(self):
        memory = Memory(None)
        assistant = Assistant(
            memory=memory, now=lambda: datetime(2026, 3, 7, 10), web_search="off"
        )
        reply = assistant.respond("set an alarm for 2:30 tomorrow")
        self.assertIn("morning or in the evening", reply)
        assistant.respond("2:30pm")
        self.assertEqual(memory.get("reminders")[0]["due"], "2026-03-08T14:30:00")

    def test_fall_back_wall_time_and_elapsed_duration_still_work(self):
        moment = when.parse("1:30am today", datetime(2026, 11, 1))
        self.assertEqual(moment.at, datetime(2026, 11, 1, 1, 30))
        moment = when.parse("in 1 hour", datetime(2026, 3, 8, 1, 30))
        self.assertEqual(moment.at, datetime(2026, 3, 8, 3, 30))

    def test_named_midnight_preserves_weekly_requested_day(self):
        moment = when.parse("every friday at midnight", datetime(2027, 1, 1, 10))
        self.assertEqual(moment.at, datetime(2027, 1, 2))
        self.assertEqual(moment.repeat, when.WEEKLY_END)
        self.assertEqual(
            when.describe_repeat(moment.at, moment.repeat),
            "every Friday night at 00:00",
        )
        self.assertEqual(
            when.following(moment.at, moment.repeat, moment.at),
            datetime(2027, 1, 9),
        )

    def test_named_midnight_preserves_weekday_requested_day(self):
        moment = when.parse("every weekday at midnight", datetime(2027, 1, 1, 10))
        self.assertEqual(moment.at, datetime(2027, 1, 2))
        self.assertEqual(moment.repeat, when.WEEKDAYS_END)
        self.assertEqual(
            when.describe_repeat(moment.at, moment.repeat),
            "every weekday night at 00:00",
        )
        self.assertEqual(
            when.following(moment.at, moment.repeat, moment.at),
            datetime(2027, 1, 5),
        )

    def test_weekday_midnight_from_weekend_stays_on_weekday_boundary(self):
        saturday = datetime(2027, 1, 2, 10)
        moment = when.parse("every weekday at midnight", saturday)
        self.assertEqual(moment.at, datetime(2027, 1, 5))
        self.assertEqual(moment.repeat, when.WEEKDAYS_END)

        sunday = datetime(2027, 1, 3, 10)
        moment = when.parse("every weekday at 12 at night", sunday)
        self.assertEqual(moment.at, datetime(2027, 1, 5))
        self.assertEqual(moment.repeat, when.WEEKDAYS_END)

    def test_past_weekday_midnight_moves_to_next_eligible_weekday(self):
        cases = (
            (datetime(2027, 1, 4, 10), datetime(2027, 1, 5)),
            (datetime(2027, 1, 5, 10), datetime(2027, 1, 6)),
        )
        for now, expected in cases:
            with self.subTest(now=now):
                moment = when.parse("every weekday at 12 at night", now)
                self.assertEqual(moment.at, expected)
                self.assertEqual(moment.repeat, when.WEEKDAYS_END)


if __name__ == "__main__":
    unittest.main()
