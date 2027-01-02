import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from jarvis import agenda, briefing
from jarvis.assistant import Assistant
from jarvis.memory import Memory


NOW = datetime(2026, 12, 29, 9, 0)


def ics(*events):
    body = "".join(f"BEGIN:VEVENT\r\n{event}\r\nEND:VEVENT\r\n" for event in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{body}END:VCALENDAR\r\n"


def event(title, start, *lines):
    return "\r\n".join([f"SUMMARY:{title}", f"DTSTART{start}", *lines])


class AgendaBriefingReviewTests(unittest.TestCase):
    def setUp(self):
        patched = mock.patch.dict(os.environ, {"TZ": "UTC"})
        patched.start()
        os.environ.pop("JARVIS_CALENDAR", None)
        if hasattr(__import__("time"), "tzset"):
            __import__("time").tzset()
        def restore_timezone():
            patched.stop()
            if hasattr(__import__("time"), "tzset"):
                __import__("time").tzset()
        self.addCleanup(restore_timezone)

    def days(self, text, start=NOW, days=62):
        found, problems = agenda.between(
            agenda.parse(text), start, start + timedelta(days=days)
        )
        return [f"{item.start:%m-%d %H:%M}" for item in found], problems

    def test_cancelled_override_without_dtstart_is_preserved(self):
        text = ics(
            event("A", ":20261201T100000", "UID:1", "RRULE:FREQ=DAILY;COUNT=4"),
            "\r\n".join([
                "UID:1",
                "RECURRENCE-ID:20261203T100000",
                "STATUS:CANCELLED",
                "SUMMARY:A cancelled",
            ]),
        )
        self.assertEqual(
            self.days(text, datetime(2026, 12, 1), 10)[0],
            ["12-01 10:00", "12-02 10:00", "12-04 10:00"],
        )

    def test_daily_negative_month_day_matches_end_relative_day(self):
        text = ics(
            event("A", ":20261231T100000", "RRULE:FREQ=DAILY;BYMONTHDAY=-1;COUNT=3")
        )
        found, problems = self.days(text, datetime(2026, 12, 31), 75)
        self.assertEqual(found, ["12-31 10:00", "01-31 10:00", "02-28 10:00"])
        self.assertEqual(problems, [])

    def test_yearly_month_day_without_month_expands_across_all_months(self):
        text = ics(
            event("A", ":20261201T100000", "RRULE:FREQ=YEARLY;BYMONTHDAY=1;COUNT=3")
        )
        found, problems = self.days(text, datetime(2026, 12, 1), 100)
        self.assertEqual(found, ["12-01 10:00", "01-01 10:00", "02-01 10:00"])
        self.assertEqual(problems, [])

    def test_distinct_calendar_uids_are_not_deduplicated(self):
        text = ics(
            event("Meeting", ":20261229T100000", "UID:room-a", "LOCATION:Room A"),
            event("Meeting", ":20261229T100000", "UID:room-b", "LOCATION:Room B"),
        )
        found, problems = agenda.between(
            agenda.parse(text),
            datetime(2026, 12, 29),
            datetime(2026, 12, 30),
        )
        self.assertEqual([item.place for item in found], ["Room A", "Room B"])
        self.assertEqual(problems, [])

    def test_synthetic_identity_does_not_collide_with_a_literal_uid(self):
        text = ics(
            event("Meeting", ":20261229T100000", "LOCATION:Room A"),
            event("Meeting", ":20261229T100000", "UID:entry:0", "LOCATION:Room B"),
        )
        found, problems = agenda.between(
            agenda.parse(text),
            datetime(2026, 12, 29),
            datetime(2026, 12, 30),
        )
        self.assertEqual([item.place for item in found], ["Room A", "Room B"])
        self.assertEqual(problems, [])

    def test_evening_briefing_qualifier_is_kept_directly_and_in_follow_up(self):
        memory = Memory(None)
        jarvis = Assistant(memory=memory, now=lambda: NOW, web_search="off")
        jarvis.respond("schedule an evening briefing every day at 7")
        entry = memory.get("briefing")
        self.assertEqual(datetime.fromisoformat(entry["due"]).hour, 19)

        memory = Memory(None)
        jarvis = Assistant(memory=memory, now=lambda: NOW, web_search="off")
        jarvis.respond("schedule an evening briefing")
        jarvis.respond("7 in the morning")
        entry = memory.get("briefing")
        self.assertEqual(datetime.fromisoformat(entry["due"]).hour, 7)

        memory = Memory(None)
        jarvis = Assistant(memory=memory, now=lambda: NOW, web_search="off")
        jarvis.respond("schedule an evening briefing")
        jarvis.respond("7")
        entry = memory.get("briefing")
        self.assertEqual(datetime.fromisoformat(entry["due"]).hour, 19)

        memory = Memory(None)
        jarvis = Assistant(memory=memory, now=lambda: NOW, web_search="off")
        jarvis.respond("schedule an evening briefing")
        jarvis.respond("7, only if something needs attention")
        entry = memory.get("briefing")
        self.assertEqual(datetime.fromisoformat(entry["due"]).hour, 19)
        self.assertTrue(entry["only_if_needed"])

    def test_calendar_warnings_are_reported_as_needing_attention(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "calendar.ics"
        path.write_text(
            ics(event("A", ":20261228T100000", "RRULE:FREQ=HOURLY")),
            encoding="utf-8",
        )
        memory = Memory(None)
        memory.set("calendar_file", str(path))
        reply = briefing.compose(memory, NOW, web=False, only_if_needed=True)
        self.assertIn("calendar data is incomplete", reply)
        self.assertIn("cannot work out", reply)
        self.assertNotIn("nothing today", reply)

    def test_incomplete_calendar_does_not_claim_availability(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "calendar.ics"
        path.write_text(
            ics(event("A", ":20261228T100000", "RRULE:FREQ=HOURLY")),
            encoding="utf-8",
        )
        memory = Memory(None)
        memory.set("calendar_file", str(path))
        jarvis = Assistant(memory=memory, now=lambda: NOW, web_search="off")
        reply = jarvis.respond("am I free today?")
        self.assertIn("can't tell whether you are free", reply)
        self.assertIn("cannot work out", reply)
        self.assertNotIn("You look free", reply)
        jarvis.respond("remind me to eat at 6pm")
        reply = jarvis.respond("am I free today?")
        self.assertIn("can't tell whether you are free", reply)
        self.assertIn("Reminder: eat", reply)

    def test_unsupported_period_rdate_and_unfinished_event_prevent_free_claim(self):
        texts = {
            "period RDATE": ics(
                event(
                    "A",
                    ":20261229T100000",
                    "RDATE;VALUE=PERIOD:20261230T100000/20261230T110000",
                )
            ),
            "unfinished VEVENT": (
                "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
                "SUMMARY:A\r\nDTSTART:20261229T100000\r\nEND:VCALENDAR\r\n"
            ),
        }
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        memory = Memory(None)
        jarvis = Assistant(memory=memory, now=lambda: NOW, web_search="off")

        for label, text in texts.items():
            with self.subTest(case=label):
                path = Path(folder.name) / f"{label}.ics"
                path.write_text(text, encoding="utf-8")
                memory.set("calendar_file", str(path))

                for question in ("am I free today?", "am I free tomorrow?"):
                    reply = jarvis.respond(question)
                    self.assertIn("can't tell whether you are free", reply)
                    self.assertNotIn("You look free", reply)


if __name__ == "__main__":
    unittest.main()
