"""Regression coverage for prompt reminder delivery and ticker shutdown."""

import io
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from unittest import mock

from jarvis import tui
from jarvis.assistant import Assistant
from jarvis.cli import main
from jarvis.memory import Memory
from jarvis.ticker import Ticker


class TickerDeliveryReviewTests(unittest.TestCase):
    def test_shutdown_waits_for_an_in_flight_notice_to_be_shown(self):
        started = threading.Event()
        release = threading.Event()
        shown = threading.Event()

        def show(_: str) -> None:
            started.set()
            release.wait()
            shown.set()

        ticker = Ticker(lambda: ["Reminder: call Mum."], show, 0.01)
        release_later = threading.Timer(2.1, release.set)
        release_later.daemon = True
        release_later.start()

        with ticker:
            self.assertTrue(started.wait(1))

        self.assertTrue(shown.is_set())
        release_later.join()

    def test_tui_flushes_a_notice_queued_after_the_screen_closes(self):
        class FakeAssistant:
            registry = ()
            name = "Friday"

            def __init__(self, *_: object, **__: object) -> None:
                pass

            def greet(self) -> str:
                return ""

            def respond(self, _: str) -> str:
                return ""

            def due_reminders(self):
                return []

            def due_briefing(self):
                return []

            def notify_desktop(self, _: str) -> None:
                return None

        class FakeTicker:
            def __init__(self, _check, show, **_: object) -> None:
                self._show = show

            def __enter__(self):
                return self

            def __exit__(self, *_: object) -> None:
                self._show("Reminder: call Mum.")

        output = io.StringIO()
        with (
            mock.patch("jarvis.tui.Assistant", FakeAssistant),
            mock.patch("jarvis.tui.Ticker", FakeTicker),
            mock.patch("jarvis.tui.threading.main_thread", return_value=object()),
            mock.patch("jarvis.tui._can_encode", return_value=True),
            mock.patch("curses.wrapper", side_effect=lambda _loop, app, _color: app.close()),
            redirect_stdout(output),
        ):
            self.assertEqual(tui.run(Memory(None)), 0)

        self.assertIn("Friday: Reminder: call Mum.", output.getvalue())


NOW = datetime(2026, 12, 29, 15, 0)


def due(*texts):
    return [
        {"kind": "reminder", "text": text, "due": NOW.isoformat(), "repeat": ""} for text in texts
    ]


class PromptDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.memory = Memory(None)
        self.jarvis = Assistant(memory=self.memory, now=lambda: NOW, web_search="off")
        self.release = threading.Event()
        self.addCleanup(self.release.set)

    def block(self, *_: object, **__: object) -> str:
        self.release.wait(10)
        return "Briefing: ready"

    def test_a_slow_desktop_notification_does_not_delay_the_screen(self):
        self.memory.set("reminders", due("one", "two"))
        shown, both = [], threading.Event()

        def show(text):
            shown.append(text)
            if len(shown) == 2:
                both.set()

        with mock.patch("jarvis.notifications.send", side_effect=self.block) as send:
            with Ticker(
                self.jarvis.due_reminders, show, 0.01, copies=(self.jarvis.notify_desktop,)
            ):
                self.assertTrue(both.wait(5))
                self.assertFalse(self.release.is_set())
                self.release.set()
        self.assertEqual(shown, ["Reminder: one.", "Reminder: two."])
        self.assertEqual([call.args[1] for call in send.call_args_list], ["one.", "two."])

    def test_a_slow_briefing_delays_no_reminder_and_survives_shutdown(self):
        self.memory.set(
            "briefing", {"due": NOW.isoformat(), "repeat": "daily", "only_if_needed": False}
        )
        composing, reminded, shown = threading.Event(), threading.Event(), []

        def compose(*args, **kwargs):
            composing.set()
            return self.block()

        with mock.patch("jarvis.briefing.compose", side_effect=compose) as composed:
            with Ticker(
                self.jarvis.due_reminders,
                lambda text: (shown.append(text), reminded.set()),
                0.01,
                slow_check=self.jarvis.due_briefing,
            ):
                self.assertTrue(composing.wait(5))
                self.memory.set("reminders", due("eat"))
                self.assertTrue(reminded.wait(5))
                self.assertEqual(shown, ["Reminder: eat."])
                self.release.set()
        self.assertEqual(shown, ["Reminder: eat.", "Briefing: ready"])
        composed.assert_called_once()

    def test_shutdown_leaves_a_stuck_copy_and_says_so(self):
        copied, shown = [], []
        started, finished = threading.Event(), threading.Event()

        def copy(text):
            copied.append(text)
            started.set()
            self.block()
            finished.set()
            return "too late"

        ticker = Ticker(lambda: [], shown.append, 0.01, copies=(copy,), grace=0.05)
        with mock.patch("jarvis.ticker._MAX_WAITING", 1):
            with ticker:
                ticker.send_copies("one")
                self.assertTrue(started.wait(5))
                ticker.send_copies("two")
                ticker.send_copies("three")
            self.assertFalse(finished.is_set())
        self.assertEqual(len(shown), 2)
        self.assertIn("did not pass that one on", shown[0])
        self.assertIn("did not wait for: 2.", shown[1])
        self.release.set()
        ticker._lanes[0].thread.join(5)
        self.assertFalse(ticker._lanes[0].thread.is_alive())
        self.assertEqual(copied, ["one"])
        self.assertEqual(len(shown), 2)

    def test_shutdown_finishes_copies_within_the_grace(self):
        copied, shown = [], []
        ticker = Ticker(
            lambda: [], shown.append, 0.01, copies=(lambda text: copied.append(text),)
        )
        with ticker:
            ticker.send_copies("one")
            ticker.send_copies("two")
        self.assertEqual(copied, ["one", "two"])
        self.assertEqual(shown, [])

    def test_a_briefing_stays_due_until_waiting_reminders_are_told(self):
        saved = {"due": NOW.isoformat(), "repeat": "daily", "only_if_needed": False}
        self.memory.set("briefing", saved)
        self.memory.set("reminders", due("eat"))
        self.assertEqual(self.jarvis.due_briefing(), [])
        self.assertEqual(self.memory.get("briefing"), saved)
        self.assertEqual(self.jarvis.due_reminders(), ["Reminder: eat."])
        self.assertTrue(self.jarvis.due_briefing()[0].startswith("Briefing:"))

    def test_a_reminder_already_taken_is_shown_before_a_briefing(self):
        taken, prepared, shown = threading.Event(), threading.Event(), []

        def check():
            if taken.is_set():
                return []
            taken.set()
            prepared.wait(5)
            threading.Event().wait(0.1)  # Gives a briefing the chance to overtake.
            return ["Reminder: eat."]

        def slow_check():
            if prepared.is_set() or not taken.wait(5):
                return []
            prepared.set()
            return ["Briefing: ready"]

        with Ticker(check, shown.append, 0.01, slow_check=slow_check):
            self.assertTrue(prepared.wait(5))
        self.assertEqual(shown, ["Reminder: eat.", "Briefing: ready"])

    def test_the_prompt_does_not_wait_for_a_missed_reminders_notification(self):
        entry = {"kind": "reminder", "text": "eat", "due": "2020-01-01T10:00:00", "repeat": ""}
        self.memory.set("reminders", [entry])
        output, before_prompt = io.StringIO(), []

        def ask(_prompt):
            before_prompt.append((output.getvalue(), self.release.is_set()))
            self.release.set()
            return "exit"

        with (
            mock.patch("jarvis.cli.Memory", return_value=self.memory),
            mock.patch("jarvis.notifications.send", side_effect=self.block) as send,
            mock.patch("jarvis.cli.sys.stdin", mock.Mock(isatty=lambda: True)),
            mock.patch("builtins.input", side_effect=ask),
            redirect_stdout(output),
        ):
            self.assertEqual(main(["--no-memory", "--web-search", "off"]), 0)
        self.assertIn("Reminder: eat.", before_prompt[0][0])
        self.assertFalse(before_prompt[0][1])
        send.assert_called_once()


if __name__ == "__main__":
    unittest.main()
