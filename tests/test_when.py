import unittest
from datetime import datetime

from jarvis import when


NOW = datetime(2026, 12, 29, 10, 0)


class WhenReviewTests(unittest.TestCase):
    def test_zero_duration_is_rejected(self):
        with self.assertRaises(when.WhenError):
            when.parse("0 minutes", NOW)

    def test_negative_numeric_duration_is_rejected(self):
        with self.assertRaises(when.WhenError):
            when.parse("-5 minutes", NOW)

    def test_this_morning_rejects_an_already_passed_time(self):
        later = datetime(2026, 12, 29, 15, 0)
        with self.assertRaises(when.WhenError):
            when.parse("this morning at 8am", later)

    def test_fractional_clock_before_attached_meridiem(self):
        cases = {
            "half past 11pm": datetime(2026, 12, 29, 23, 30),
            "quarter past 11pm": datetime(2026, 12, 29, 23, 15),
            "quarter to 12pm": datetime(2026, 12, 29, 11, 45),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(when.parse(text, NOW).at, expected)

    def test_day_month_with_every_month_name_is_split(self):
        task, moment = when.split("remind me to call mum 2 february at 5pm", NOW)
        self.assertEqual(task, "remind me to call mum")
        self.assertEqual(when.parse(moment, NOW).at, datetime(2027, 2, 2, 17))

    def test_plain_value_error_is_when_error(self):
        for text in ("0 jan", "0 february"):
            with self.subTest(text=text), self.assertRaises(when.WhenError):
                when.parse(text, NOW)
