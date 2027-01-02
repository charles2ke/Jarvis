import unittest
from datetime import datetime
from unittest import mock

from jarvis import agenda, briefing, when
from jarvis.assistant import Assistant
from jarvis.memory import Memory


def ics(*events):
    body = "".join(f"BEGIN:VEVENT\r\n{event}\r\nEND:VEVENT\r\n" for event in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{body}END:VCALENDAR\r\n"


class AgendaReviewMoreTests(unittest.TestCase):
    def test_this_and_future_override_is_reported_as_unsupported(self):
        text = ics(
            "\r\n".join(
                [
                    "UID:meeting",
                    "SUMMARY:Stand-up",
                    "DTSTART:20261201T100000",
                    "RRULE:FREQ=DAILY;COUNT=4",
                ]
            ),
            "\r\n".join(
                [
                    "UID:meeting",
                    "SUMMARY:Stand-up moved",
                    "DTSTART:20261202T110000",
                    "RECURRENCE-ID;RANGE=THISANDFUTURE:20261202T100000",
                ]
            ),
        )

        _, problems = agenda.between(
            agenda.parse(text), datetime(2026, 12, 1), datetime(2026, 12, 6)
        )

        self.assertTrue(
            any("THISANDFUTURE" in problem and "not supported" in problem for problem in problems)
        )

    def test_invalid_calendar_date_is_returned_as_a_reply(self):
        assistant = Assistant(
            memory=Memory(None),
            now=lambda: datetime(2026, 12, 30, 9, 0),
            web_search="off",
        )

        reply = assistant.respond("am I free on 0 jan?")

        # The wording of this error differs between Python versions.
        with self.assertRaises(ValueError) as invalid:
            datetime(2026, 1, 0)
        self.assertIn(str(invalid.exception), reply)


class BriefingReviewMoreTests(unittest.TestCase):
    def test_recent_daily_occurrence_is_not_skipped_after_restart(self):
        memory = Memory(None)
        memory.set(
            "briefing",
            {
                "due": "2026-12-29T07:30:00",
                "repeat": when.DAILY,
                "only_if_needed": True,
            },
        )

        claimed = briefing.claim(memory, datetime(2026, 12, 30, 8, 0))

        self.assertIs(claimed, True)
        self.assertEqual(
            memory.get("briefing")["due"],
            "2026-12-31T07:30:00",
        )

    def test_occurrence_over_three_hours_old_is_still_skipped(self):
        memory = Memory(None)
        memory.set(
            "briefing",
            {
                "due": "2026-12-29T07:30:00",
                "repeat": when.DAILY,
                "only_if_needed": True,
            },
        )

        claimed = briefing.claim(memory, datetime(2026, 12, 30, 11, 0))

        self.assertIsNone(claimed)
        self.assertEqual(
            memory.get("briefing")["due"],
            "2026-12-31T07:30:00",
        )

    def test_hazard_feed_warnings_are_kept_and_need_attention(self):
        memory = Memory(None)
        partial = (
            "No hazard alerts near Home.\n\n"
            "Some feeds did not answer, so this list may be incomplete:\n- Feed A."
        )

        with (
            mock.patch("jarvis.briefing.places.home", return_value="Home"),
            mock.patch("jarvis.briefing.alerts.weather", return_value="Weather: clear."),
            mock.patch("jarvis.briefing.alerts.hazards", return_value=partial),
        ):
            reply = briefing.compose(
                memory, datetime(2026, 12, 30, 9, 0), only_if_needed=True
            )

        self.assertIn("Some feeds did not answer", reply)
        self.assertIn("- Feed A.", reply)

    def test_unanswered_hazard_feeds_need_attention(self):
        memory = Memory(None)
        unanswered = (
            "I can't tell whether there are hazard alerts, because none of the feeds answered:\n"
            "- Feed A."
        )

        with (
            mock.patch("jarvis.briefing.places.home", return_value="Home"),
            mock.patch("jarvis.briefing.alerts.weather", return_value="Weather: clear."),
            mock.patch("jarvis.briefing.alerts.hazards", return_value=unanswered),
        ):
            reply = briefing.compose(
                memory, datetime(2026, 12, 30, 9, 0), only_if_needed=True
            )

        self.assertIn("because none of the feeds answered", reply)
        self.assertIn("- Feed A.", reply)


if __name__ == "__main__":
    unittest.main()
