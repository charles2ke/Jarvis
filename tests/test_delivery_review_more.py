"""Regression coverage for reminder delivery during ticker shutdown."""

import io
import threading
import unittest
from contextlib import redirect_stdout
from unittest import mock

from jarvis import tui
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

            def due_notices(self):
                return []

        class FakeTicker:
            def __init__(self, _check, show) -> None:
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


if __name__ == "__main__":
    unittest.main()
