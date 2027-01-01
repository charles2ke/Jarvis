import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from jarvis import agenda
from jarvis.assistant import Assistant
from jarvis.memory import Memory

NOW = datetime(2026, 12, 29, 9, 0)  # a Tuesday


def ics(*events):
    body = "".join(f"BEGIN:VEVENT\r\n{event}\r\nEND:VEVENT\r\n" for event in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{body}END:VCALENDAR\r\n"


def event(title, start, *lines):
    return "\r\n".join([f"SUMMARY:{title}", f"DTSTART{start}", *lines])


class UtcTestCase(unittest.TestCase):
    """Times with a zone are shown on this computer's clock, so fix that clock."""

    def setUp(self):
        patched = mock.patch.dict(os.environ, {"TZ": "UTC"})
        patched.start()
        os.environ.pop("JARVIS_CALENDAR", None)
        if hasattr(time, "tzset"):
            time.tzset()
            self.addCleanup(time.tzset)
        self.addCleanup(patched.stop)

    def days(self, text, start=datetime(2026, 12, 1), days=62):
        events, problems = agenda.between(agenda.parse(text), start, start + timedelta(days=days))
        return [f"{item.start:%m-%d %H:%M}" for item in events], problems


class ParsingTests(UtcTestCase):
    def test_folded_and_escaped_text(self):
        calendar = agenda.parse(
            ics(event("Lunch\\, with\r\n  Ann", ":20261229T120000", "LOCATION:Room\\; 2",
                      "BEGIN:VALARM\r\nSUMMARY:Alarm\r\nEND:VALARM"))
        )
        self.assertEqual(calendar.entries[0].event.title, "Lunch, with Ann")
        self.assertEqual(calendar.entries[0].event.place, "Room; 2")

    def test_time_zones(self):
        text = ics(
            event("A", ";TZID=America/New_York:20261229T090000"),
            event("B", ":20261229T090000Z"),
            event("C", ";TZID=Nowhere/Land:20261229T100000"),
        )
        found, problems = self.days(text)
        self.assertEqual(found, ["12-29 09:00", "12-29 10:00", "12-29 14:00"])
        self.assertIn("Nowhere/Land", problems[0])

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_local_conversion_preserves_fall_back_fold(self):
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        first = agenda._local(datetime(2026, 11, 1, 5, 15, tzinfo=timezone.utc))
        second = agenda._local(datetime(2026, 11, 1, 6, 15, tzinfo=timezone.utc))
        self.assertEqual(first, datetime(2026, 11, 1, 1, 15))
        self.assertEqual(second, first)
        self.assertEqual((first.fold, second.fold), (0, 1))

    def test_damaged_events_are_counted(self):
        found, problems = self.days(ics(event("A", ":soon"), event("B", ":20261229")))
        self.assertEqual(found, ["12-29 00:00"])
        self.assertIn("1 event could not be read", problems[0])
        with self.assertRaises(agenda.CalendarError):
            agenda.parse("hello")

    def test_period_rdates_are_reported_and_regular_rdates_are_read(self):
        text = ics(
            event(
                "A",
                ":20261201T100000",
                "RDATE:20261202T100000",
                "RDATE;VALUE=period:20261203T100000/20261203T110000",
            )
        )

        found, problems = self.days(text, datetime(2026, 12, 1), 3)

        self.assertEqual(found, ["12-01 10:00", "12-02 10:00"])
        self.assertTrue(any("period-valued RDATE" in problem for problem in problems))

    def test_unfinished_event_at_eof_is_counted_as_damaged(self):
        text = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
            "SUMMARY:A\r\nDTSTART:20261201T100000\r\nEND:VCALENDAR\r\n"
        )

        calendar = agenda.parse(text)

        self.assertEqual(calendar.entries, [])
        self.assertIn("1 event could not be read.", calendar.problems)

    def test_a_new_event_does_not_silently_replace_an_unfinished_one(self):
        text = (
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\n"
            "BEGIN:VEVENT\r\nSUMMARY:Lost\r\nDTSTART:20261201T100000\r\n"
            "BEGIN:VEVENT\r\nSUMMARY:Kept\r\nDTSTART:20261202T100000\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n"
        )

        calendar = agenda.parse(text)

        self.assertEqual([entry.event.title for entry in calendar.entries], ["Kept"])
        self.assertIn("1 event could not be read.", calendar.problems)


    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_a_date_at_the_edge_of_the_calendar(self):
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        found, problems = self.days(ics(event("Old", ":00010101T000000Z"), event("B", ":20261229")))
        self.assertEqual(found, ["12-29 00:00"])
        self.assertIn("Old", problems[0])


class RepeatTests(UtcTestCase):
    def test_rules(self):
        cases = {
            "FREQ=DAILY;COUNT=3": ["12-01", "12-02", "12-03"],
            "FREQ=DAILY;INTERVAL=2;UNTIL=20261205T235959Z": ["12-01", "12-03", "12-05"],
            "FREQ=WEEKLY;BYDAY=TU,TH;COUNT=4": ["12-01", "12-03", "12-08", "12-10"],
            "FREQ=WEEKLY;INTERVAL=2;COUNT=3": ["12-01", "12-15", "12-29"],
            "FREQ=MONTHLY;BYDAY=2TU;COUNT=2": ["12-08", "01-12"],
            "FREQ=MONTHLY;BYMONTHDAY=-1;COUNT=2": ["12-31", "01-31"],
            "FREQ=MONTHLY;BYDAY=-1FR;COUNT=1": ["12-25"],
            "FREQ=YEARLY": ["12-01"],
        }
        for rule, expected in cases.items():
            with self.subTest(rule=rule):
                found, problems = self.days(ics(event("A", ":20261201T100000", f"RRULE:{rule}")))
                self.assertEqual(found, [f"{day} 10:00" for day in expected])
                self.assertEqual(problems, [])

    def test_an_old_yearly_event_skips_short_years(self):
        found, _ = self.days(
            ics(event("Leap", ";VALUE=DATE:20200229", "RRULE:FREQ=YEARLY")),
            datetime(2027, 1, 1), 500,
        )
        self.assertEqual(found, ["02-29 00:00"])  # 2028; 2027 has no 29 February

    def test_old_daily_recurrence_skips_irrelevant_periods(self):
        found, problems = self.days(
            ics(event("A", ":18800101T100000", "RRULE:FREQ=DAILY")),
            datetime(2026, 12, 1), 3,
        )

        self.assertEqual(found, ["12-01 10:00", "12-02 10:00", "12-03 10:00"])
        self.assertEqual(problems, [])

    def test_old_counted_recurrence_keeps_its_absolute_count(self):
        first = datetime(1880, 1, 1)
        target = datetime(2026, 12, 1)
        count = (target - first).days + 3
        found, problems = self.days(
            ics(
                event(
                    "A",
                    ":18800101T100000",
                    f"RRULE:FREQ=DAILY;COUNT={count}",
                )
            ),
            target,
            3,
        )

        self.assertEqual(found, ["12-01 10:00", "12-02 10:00", "12-03 10:00"])
        self.assertEqual(problems, [])

    def test_old_counted_long_events_still_overlap_the_requested_period(self):
        first = datetime(1880, 1, 1)
        target = datetime(2026, 12, 1)
        count = (target - first).days
        found, problems = self.days(
            ics(
                event(
                    "A",
                    ":18800101T100000",
                    "DTEND:18800104T100000",
                    f"RRULE:FREQ=DAILY;COUNT={count}",
                )
            ),
            target,
            1,
        )

        self.assertEqual(found, ["11-28 10:00", "11-29 10:00", "11-30 10:00"])
        self.assertEqual(problems, [])

    def test_zero_interval_with_count_is_reported_instead_of_raising(self):
        found, problems = self.days(
            ics(
                event(
                    "A",
                    ":20261201T100000",
                    "RRULE:FREQ=DAILY;INTERVAL=0;COUNT=3",
                )
            ),
            datetime(2026, 12, 2),
            1,
        )

        self.assertEqual(found, [])
        self.assertTrue(any("cannot work out" in problem for problem in problems))

    def test_different_dtstart_and_dtend_zones_keep_elapsed_overlap_duration(self):
        text = ics(
            event(
                "A",
                ";TZID=America/New_York:20260101T220000",
                "DTEND;TZID=America/Los_Angeles:20260105T010000",
                "RRULE:FREQ=DAILY;COUNT=4",
            )
        )

        found, problems = agenda.between(
            agenda.parse(text),
            datetime(2026, 1, 5, 8, 59),
            datetime(2026, 1, 5, 9, 0),
        )

        self.assertEqual(
            [item.start for item in found],
            [
                datetime(2026, 1, 2, 3),
                datetime(2026, 1, 3, 3),
                datetime(2026, 1, 4, 3),
                datetime(2026, 1, 5, 3),
            ],
        )
        self.assertEqual(problems, [])

    def test_overlap_lookback_uses_local_duration_across_dst(self):
        text = ics(
            event(
                "A",
                ";TZID=America/New_York:20260307T230000",
                "DTEND;TZID=America/New_York:20260310T010000",
                "RRULE:FREQ=DAILY;COUNT=4",
            )
        )

        found, problems = agenda.between(
            agenda.parse(text),
            datetime(2026, 3, 10, 4, 30),
            datetime(2026, 3, 10, 5, 30),
        )

        self.assertEqual(
            [item.start for item in found],
            [
                datetime(2026, 3, 8, 4),
                datetime(2026, 3, 9, 3),
                datetime(2026, 3, 10, 3),
            ],
        )
        self.assertEqual(problems, [])

    def test_timed_dtend_repeats_keep_elapsed_duration_across_spring_transition(self):
        text = ics(
            event(
                "A",
                ";TZID=America/New_York:20260307T013000",
                "DTEND;TZID=America/New_York:20260307T033000",
                "RRULE:FREQ=DAILY;COUNT=2",
            )
        )

        found, problems = agenda.between(
            agenda.parse(text), datetime(2026, 3, 7), datetime(2026, 3, 10)
        )

        self.assertEqual(
            [(item.start, item.end) for item in found],
            [
                (datetime(2026, 3, 7, 6, 30), datetime(2026, 3, 7, 8, 30)),
                (datetime(2026, 3, 8, 6, 30), datetime(2026, 3, 8, 8, 30)),
            ],
        )
        self.assertEqual(problems, [])

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_timed_dtend_overlap_and_end_survive_fall_back_fold(self):
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        text = ics(
            event(
                "A",
                ";TZID=America/New_York:20261031T013000",
                "DTEND;TZID=America/New_York:20261031T023000",
                "RRULE:FREQ=DAILY;COUNT=2",
            )
        )
        calendar = agenda.parse(text)

        found, problems = agenda.between(
            calendar, datetime(2026, 11, 1, 1, 45, fold=0),
            datetime(2026, 11, 1, 1, 15, fold=1),
        )

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].start, datetime(2026, 11, 1, 1, 30))
        self.assertEqual(found[0].end, datetime(2026, 11, 1, 1, 30))
        self.assertEqual(found[0].start.fold, 0)
        self.assertEqual(found[0].end.fold, 1)
        self.assertEqual(agenda.line(found[0]), "01:30–01:30 (clock goes back) A")
        self.assertEqual(problems, [])
        self.assertEqual(
            agenda.between(
                calendar, datetime(2026, 11, 1, 1, 30, fold=1),
                datetime(2026, 11, 1, 2),
            )[0],
            [],
        )

    def test_timed_dtend_lookback_covers_long_elapsed_fall_repeats(self):
        text = ics(
            event(
                "A",
                ";TZID=America/New_York:20261030T003000",
                "DTEND;TZID=America/New_York:20261102T003000",
                "RRULE:FREQ=DAILY;COUNT=4",
            )
        )

        found, problems = agenda.between(
            agenda.parse(text), datetime(2026, 11, 5, 6), datetime(2026, 11, 5, 6, 15)
        )

        self.assertEqual(
            [(item.start, item.end) for item in found],
            [(datetime(2026, 11, 2, 5, 30), datetime(2026, 11, 5, 6, 30))],
        )
        self.assertEqual(problems, [])

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_day_lines_include_an_event_ending_earlier_on_the_folded_clock(self):
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        text = ics(
            event(
                "A",
                ";TZID=America/New_York:20261031T014500",
                "DTEND;TZID=America/New_York:20261031T021500",
                "RRULE:FREQ=DAILY;COUNT=2",
            )
        )

        found, problems = agenda.between(
            agenda.parse(text), datetime(2026, 11, 1), datetime(2026, 11, 2)
        )

        self.assertEqual(len(found), 1)
        self.assertEqual((found[0].start.hour, found[0].start.minute, found[0].start.fold), (1, 45, 0))
        self.assertEqual((found[0].end.hour, found[0].end.minute, found[0].end.fold), (1, 15, 1))
        self.assertEqual(
            agenda.day_lines(found, datetime(2026, 11, 1).date()),
            ["01:45–01:15 (clock goes back) A"],
        )
        self.assertEqual(problems, [])

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_day_lines_indicate_fall_back_when_the_end_clock_is_later(self):
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        text = ics(
            event(
                "A",
                ";TZID=America/New_York:20261031T011500",
                "DTEND;TZID=America/New_York:20261031T024500",
                "RRULE:FREQ=DAILY;COUNT=2",
            )
        )

        found, problems = agenda.between(
            agenda.parse(text), datetime(2026, 11, 1), datetime(2026, 11, 2)
        )

        self.assertEqual(len(found), 1)
        self.assertEqual((found[0].start.fold, found[0].end.fold), (0, 1))
        self.assertEqual(
            agenda.day_lines(found, datetime(2026, 11, 1).date()),
            ["01:15–01:45 (clock goes back) A"],
        )
        self.assertEqual(problems, [])

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_timed_dtend_until_uses_instants_through_the_fold(self):
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        text = ics(
            event(
                "A",
                ";TZID=America/New_York:20261031T014500",
                "DTEND;TZID=America/New_York:20261031T021500",
                "RRULE:FREQ=DAILY;UNTIL=20261101T061500Z",
            )
        )

        found, problems = agenda.between(
            agenda.parse(text), datetime(2026, 11, 1), datetime(2026, 11, 2)
        )

        self.assertEqual(len(found), 1)
        self.assertEqual((found[0].start.hour, found[0].start.minute, found[0].start.fold), (1, 45, 0))
        self.assertEqual((found[0].end.hour, found[0].end.minute, found[0].end.fold), (1, 15, 1))
        self.assertEqual(problems, [])

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_timed_dtend_rdates_in_both_folds_remain_distinct(self):
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        text = ics(
            event(
                "A",
                ":20261101T053000Z",
                "DTEND:20261101T054500Z",
                "RDATE:20261101T063000Z",
            )
        )

        found, problems = agenda.between(
            agenda.parse(text), datetime(2026, 11, 1), datetime(2026, 11, 2)
        )

        self.assertEqual([(item.start.fold, item.end.fold) for item in found], [(0, 0), (1, 1)])
        self.assertEqual(problems, [])

    @unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
    def test_timed_dtend_exceptions_only_remove_the_matching_fold(self):
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        text = ics(
            event(
                "Excluded",
                ":20261101T053000Z",
                "UID:excluded",
                "DTEND:20261101T054500Z",
                "RDATE:20261101T063000Z",
                "EXDATE:20261101T063000Z",
            ),
            event(
                "Cancelled",
                ":20261101T053000Z",
                "UID:cancelled",
                "DTEND:20261101T054500Z",
                "RDATE:20261101T063000Z",
            ),
            "UID:cancelled\r\nRECURRENCE-ID:20261101T063000Z\r\nSTATUS:CANCELLED",
        )

        found, problems = agenda.between(
            agenda.parse(text), datetime(2026, 11, 1), datetime(2026, 11, 2)
        )

        self.assertEqual({(item.title, item.start.fold) for item in found}, {("Excluded", 0), ("Cancelled", 0)})
        self.assertEqual(problems, [])

    def test_floating_and_all_day_dtend_repeats_remain_wall_based(self):
        text = ics(
            event("Floating", ":20260307T013000", "DTEND:20260307T033000", "RRULE:FREQ=DAILY;COUNT=2"),
            event("Day", ";VALUE=DATE:20260307", "DTEND;VALUE=DATE:20260308", "RRULE:FREQ=DAILY;COUNT=2"),
        )

        found, problems = agenda.between(
            agenda.parse(text), datetime(2026, 3, 8), datetime(2026, 3, 9)
        )

        self.assertEqual(
            [(item.title, item.start, item.end) for item in found],
            [
                ("Day", datetime(2026, 3, 8), datetime(2026, 3, 9)),
                ("Floating", datetime(2026, 3, 8, 1, 30), datetime(2026, 3, 8, 3, 30)),
            ],
        )
        self.assertEqual(problems, [])

    def test_the_local_hour_is_kept_when_the_clocks_change(self):
        text = ics(event("A", ";TZID=Europe/Paris:20261024T100000", "RRULE:FREQ=DAILY;COUNT=2"))
        self.assertEqual(self.days(text, datetime(2026, 10, 1))[0], ["10-24 08:00", "10-25 09:00"])

    def test_exceptions_moves_and_cancellations(self):
        text = ics(
            event("A", ":20261201T100000", "UID:1", "RRULE:FREQ=DAILY;COUNT=4", "EXDATE:20261202T100000"),
            event("A moved", ":20261203T150000", "UID:1", "RECURRENCE-ID:20261203T100000"),
            event("A", ":20261204T100000", "UID:1", "RECURRENCE-ID:20261204T100000", "STATUS:CANCELLED"),
        )
        self.assertEqual(self.days(text)[0], ["12-01 10:00", "12-03 15:00"])

    def test_an_unsupported_rule_is_reported(self):
        for rule in ("FREQ=MONTHLY;BYSETPOS=1;BYDAY=MO", "FREQ=HOURLY", "FREQ=DAILY;INTERVAL=x"):
            with self.subTest(rule=rule):
                found, problems = self.days(ics(event("A", ":20261201T100000", f"RRULE:{rule}")))
                self.assertEqual(found, ["12-01 10:00"])
                self.assertIn("cannot work out", problems[0])


class CalendarSkillTests(UtcTestCase):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "my.ics"
        self.path.write_text(
            ics(
                event("Stand-up", ":20261229T093000", "DURATION:PT30M", "LOCATION:Room 2"),
                event("Holiday", ";VALUE=DATE:20261230", "DTEND;VALUE=DATE:20270102"),
                event("Dentist", ":20270105T140000", "DTEND:20270105T150000"),
            ),
            encoding="utf-8",
        )
        self.memory = Memory(None)
        self.jarvis = Assistant(memory=self.memory, now=lambda: NOW, web_search="off")

    def test_asks_for_the_file_and_then_answers(self):
        self.assertIn("Which calendar file", self.jarvis.respond("what's on today?"))
        reply = self.jarvis.respond(str(self.path))
        self.assertIn("- 09:30–10:00 Stand-up (Room 2)", reply)
        self.assertEqual(self.memory.get("calendar_file"), str(self.path))

    def test_questions(self):
        os.environ["JARVIS_CALENDAR"] = str(self.path)
        self.jarvis.respond("remind me to eat at 6pm")
        cases = {
            "what's on today?": "18:00 Reminder: eat",
            "what's on my calendar tomorrow?": "- All day: Holiday",
            "what's on on friday?": "Holiday",
            "do I have any meetings next week?": "14:00–15:00 Dentist",
            "what is my next meeting?": "Next is Stand-up (Room 2), today at 09:30.",
            "am I free on 3 January 2027?": "You look free",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertIn(expected, self.jarvis.respond(text))
        self.assertIsNone(self.memory.get("calendar_file"))

    def test_the_file_is_only_read(self):
        before = self.path.read_bytes()
        self.jarvis.respond(f"use the calendar {self.path}")
        self.jarvis.respond("what's on this week?")
        self.jarvis.respond("forget my calendar")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertIsNone(self.memory.get("calendar_file"))

    def test_a_missing_file(self):
        self.assertIn("no calendar file", self.jarvis.respond("use the calendar /no/such.ics"))
        self.assertIsNone(self.memory.get("calendar_file"))

    def test_direct_and_followup_paths_preserve_spaces_and_backslashes(self):
        special = self.path.parent / "my  calendar\\office.ics"
        special.write_text(self.path.read_text(encoding="utf-8"), encoding="utf-8")

        reply = self.jarvis.respond(f'  use the calendar  "{special}"  ')
        self.assertIn(str(special), reply)
        self.assertEqual(self.memory.get("calendar_file"), str(special))

        self.memory.clear("calendar_file")
        self.jarvis.respond("what's on today?")
        reply = self.jarvis.respond(f'  "{special}"  ')
        self.assertIn("09:30–10:00 Stand-up (Room 2)", reply)
        self.assertEqual(self.memory.get("calendar_file"), str(special))

    def test_calendar_path_accepts_trailing_polite_suffix_without_normalizing_path(self):
        special = self.path.parent / "my  calendar.ics"
        special.write_text(self.path.read_text(encoding="utf-8"), encoding="utf-8")

        reply = self.jarvis.respond(f'  use the calendar  "{special}" please  ')

        self.assertIn(str(special), reply)
        self.assertEqual(self.memory.get("calendar_file"), str(special))


if __name__ == "__main__":
    unittest.main()
