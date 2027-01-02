import unittest
from datetime import datetime

from jarvis import when
from jarvis.assistant import Assistant
from jarvis.memory import Memory


NOW = datetime(2026, 12, 29, 10)


class CoordinatedTimesTests(unittest.TestCase):
    def test_multiple_scheduled_times_are_not_silently_split(self):
        for text in (
            "call mum at 5pm and 6pm",
            "call mum at 5pm or at 6pm tomorrow",
            "call mum tomorrow and friday",
            "at 5pm and 6pm to call mum",
            "tomorrow or friday to call mum",
            "call mum for 8am and 8pm",
            "for 8am and 8pm to call mum",
        ):
            with self.subTest(text=text), self.assertRaisesRegex(when.WhenError, "one reminder time"):
                when.split(text, NOW)

    def test_multiple_weekday_recurrence_requests_separate_reminders(self):
        for text in (
            "call mum every monday and friday",
            "call mum every monday and every friday at 8am",
            "every monday and friday to call mum",
        ):
            with self.subTest(text=text), self.assertRaisesRegex(
                when.WhenError, "one weekday per reminder.*separate reminders"
            ):
                when.split(text, NOW)

    def test_reminder_is_not_saved_for_coordinated_times(self):
        memory = Memory(None)
        assistant = Assistant(memory=memory, now=lambda: NOW, web_search="off")
        reply = assistant.respond("remind me to call mum at 5pm and 6pm")
        self.assertIn("one reminder time", reply)
        self.assertIsNone(memory.get("reminders"))

    def test_task_days_survive_when_asked_for_a_reminder_time(self):
        memory = Memory(None)
        assistant = Assistant(memory=memory, now=lambda: NOW, web_search="off")
        self.assertIn("For when?", assistant.respond("remind me to call mum for friday and saturday"))
        assistant.respond("tomorrow at 8am")
        self.assertEqual(memory.get("reminders")[0]["text"], "call mum for friday and saturday")

    def test_task_times_and_single_combined_time_are_preserved(self):
        for text, expected in (
            ("at 8pm to discuss 5pm and 6pm", ("to discuss 5pm and 6pm", "at 8pm")),
            ("in 1 hour and 30 minutes to call mum", ("to call mum", "in 1 hour and 30 minutes")),
            ("tomorrow to call mum at 5pm", ("to call mum", "tomorrow at 5pm")),
            ("call mum for friday and saturday", ("call mum for friday and saturday", "")),
            ("call mum for friday or saturday", ("call mum for friday or saturday", "")),
            ("call mum for friday and saturday at 8am", ("call mum for friday and saturday", "at 8am")),
            ("on monday to prepare for friday and saturday", ("to prepare for friday and saturday", "on monday")),
        ):
            with self.subTest(text=text):
                self.assertEqual(when.split(text, NOW), expected)


if __name__ == "__main__":
    unittest.main()
