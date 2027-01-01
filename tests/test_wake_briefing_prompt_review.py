import builtins
import io
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from unittest import mock

from jarvis import listen
from jarvis.assistant import Assistant
from jarvis.cli import main
from jarvis.memory import Memory


class WakeBriefingPromptReviewTests(unittest.TestCase):
    def test_punctuation_only_wake_word_never_accepts_speech(self):
        for word in ("🤖", "!!!", "..."):
            for utterance in ("turn on the lights", word, "exit"):
                with self.subTest(word=word, utterance=utterance):
                    self.assertIsNone(listen.after_wake_word(utterance, {"JARVIS_WAKE_WORD": word}))
        self.assertEqual(listen.after_wake_word("turn on the lights", {}), "turn on the lights")
        self.assertEqual(listen.after_wake_word("hey jarvis time", {"JARVIS_WAKE_WORD": "hey jarvis"}), "time")

    def test_briefing_bare_daily_and_weekdays_schedule(self):
        for expression, repeat in (("daily", "daily"), ("on weekdays", "weekdays")):
            with self.subTest(expression=expression):
                memory = Memory(None)
                assistant = Assistant(memory=memory, now=lambda: datetime(2026, 12, 29, 8),
                                      web_search="off")
                reply = assistant.respond(f"schedule a briefing {expression}")
                self.assertIn("I will brief you", reply)
                self.assertEqual(memory.get("briefing")["repeat"], repeat)
                self.assertEqual(datetime.fromisoformat(memory.get("briefing")["due"]).hour, 9)

    def test_readline_import_precedes_first_live_input(self):
        original_import = builtins.__import__
        imported = []

        def capture(name, *args, **kwargs):
            if name == "readline":
                imported.append(name)
            return original_import(name, *args, **kwargs)

        def read(_prompt):
            self.assertTrue(imported)
            return "exit"

        with (
            mock.patch("builtins.__import__", side_effect=capture),
            mock.patch("builtins.input", side_effect=read),
            mock.patch("sys.stdin.isatty", return_value=True),
            mock.patch("jarvis.cli._piped_lines", return_value=[]),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["--no-memory", "--web-search", "off"]), 0)


if __name__ == "__main__":
    unittest.main()
