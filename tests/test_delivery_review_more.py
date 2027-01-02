"""Regression coverage for prompt reminder delivery and ticker shutdown."""

import io
import re
import subprocess
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from jarvis import listen, speech, tui
from jarvis.assistant import Assistant
from jarvis.cli import main
from jarvis.memory import Memory
from jarvis.ticker import Ticker, _Lane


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


class SharedSpeechTests(unittest.TestCase):
    def setUp(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.spoken = []
        self.active = 0
        self.overlap = False
        self.lock = threading.Lock()

    def speak(self, text, **_kwargs):
        with self.lock:
            self.active += 1
            self.overlap |= self.active > 1
            self.spoken.append(text)
        if len(self.spoken) == 1:
            self.started.set()
            self.release.wait(5)
        with self.lock:
            self.active -= 1

    def assistant(self):
        ready = threading.Event()
        taken = threading.Event()

        class FakeAssistant:
            name = "Jarvis"
            registry = ()

            def __init__(self, *_args, **_kwargs):
                pass

            def greet(self):
                return "Hello."

            def respond(self, text):
                return f"Reply: {text}"

            def due_reminders(self):
                if ready.is_set() and not taken.is_set():
                    taken.set()
                    return ["Reminder: test."]
                return []

            def due_briefing(self):
                return []

            def notify_desktop(self, _text):
                return None

        return FakeAssistant, ready

    @staticmethod
    def fast_ticker(*args, **kwargs):
        return Ticker(*args, interval=0.01, **kwargs)

    def test_cli_shows_reply_and_reminder_while_speech_is_busy(self):
        assistant, ready = self.assistant()
        output = io.StringIO()
        saw_reminder = threading.Event()
        original_write = output.write

        def write(text):
            result = original_write(text)
            if "Reminder: test." in text:
                saw_reminder.set()
            return result

        output.write = write
        calls = iter(["first", "second", "exit"])

        def ask(_prompt):
            message = next(calls)
            if message == "second":
                self.assertTrue(self.started.wait(2))
                ready.set()
                self.assertTrue(saw_reminder.wait(2))
            if message == "exit":
                self.assertIn("Reply: second", output.getvalue())
                self.assertEqual(self.spoken, ["Reply: first"])
                self.release.set()
            return message

        with (
            mock.patch("jarvis.cli.Assistant", assistant),
            mock.patch("jarvis.cli.Ticker", side_effect=self.fast_ticker),
            mock.patch("jarvis.cli.speak", side_effect=self.speak),
            mock.patch("jarvis.cli.sys.stdin", mock.Mock(isatty=lambda: True)),
            mock.patch("builtins.input", side_effect=ask),
            redirect_stdout(output),
        ):
            self.assertEqual(main(["--no-memory", "--speak", "--web-search", "off"]), 0)
        self.assertEqual(self.spoken, ["Reply: first", "Reminder: test.", "Reply: second"])
        self.assertFalse(self.overlap)

    def test_tui_shows_reply_and_reminder_while_speech_is_busy(self):
        assistant, ready = self.assistant()

        def screen(_loop, app, _color):
            app.submit("first")
            self.assertTrue(app.settle(2))
            self.assertTrue(self.started.wait(2))
            ready.set()
            deadline = threading.Event()
            for _ in range(200):
                app.poll()
                if "Reminder: test." in app.frame(100, 24).text():
                    break
                deadline.wait(0.01)
            else:
                self.fail("reminder was not displayed")
            app.submit("second")
            self.assertTrue(app.settle(2))
            self.assertIn("Reply: second", app.frame(100, 24).text())
            self.assertEqual(self.spoken, ["Reply: first"])
            self.release.set()
            app.close()

        with (
            mock.patch("jarvis.tui.Assistant", assistant),
            mock.patch("jarvis.tui.Ticker", side_effect=self.fast_ticker),
            mock.patch("jarvis.tui.speech.speak", side_effect=self.speak),
            mock.patch("jarvis.tui.threading.main_thread", return_value=object()),
            mock.patch("curses.wrapper", side_effect=screen),
        ):
            self.assertEqual(tui.run(Memory(None), speak=True), 0)
        self.assertEqual(self.spoken, ["Reply: first", "Reminder: test.", "Reply: second"])
        self.assertFalse(self.overlap)

    def test_speech_errors_do_not_stop_following_items(self):
        shown, spoken = [], []

        def prepare(text):
            def deliver():
                if text == "bad":
                    raise ValueError("no voice")
                spoken.append(text)
            return deliver

        with Ticker(lambda: [], shown.append, spoken=prepare) as ticker:
            ticker.say("bad")
            ticker.say("good")
            ticker.wait_for_speech()
        self.assertEqual(spoken, ["good"])
        self.assertEqual(shown, ["(speech unavailable: no voice)"])

    def test_failed_speech_display_releases_waiters(self):
        for wait_name in ("wait_for_speech", "wait_for_speech_capacity"):
            with self.subTest(wait=wait_name):
                speaking, release, finished = (threading.Event() for _ in range(3))
                errors = []

                def deliver():
                    speaking.set()
                    release.wait(5)
                    raise ValueError("no voice")

                def show(_text):
                    raise BrokenPipeError("screen gone")

                ticker = Ticker(lambda: [], show, spoken=lambda _text: deliver)

                def wait():
                    try:
                        getattr(ticker, wait_name)()
                    except RuntimeError as exc:
                        errors.append(exc)
                    finished.set()

                with mock.patch("jarvis.ticker._MAX_WAITING", 1), mock.patch("threading.excepthook"):
                    ticker._speech_lane.thread.start()
                    ticker.say("first")
                    self.assertTrue(speaking.wait(2))
                    ticker.say("second")
                    waiter = threading.Thread(target=wait, daemon=True)
                    waiter.start()
                    try:
                        self.assertFalse(finished.wait(0.05))
                    finally:
                        release.set()
                    self.assertTrue(finished.wait(2))
                    waiter.join(2)
                    ticker._speech_lane.thread.join(2)
                self.assertIsInstance(errors[0].__cause__, BrokenPipeError)
                self.assertGreater(ticker._speech_lane.close(0), 0)

    def test_piped_replies_are_shown_and_drained_on_exit(self):
        assistant, _ = self.assistant()
        output = io.StringIO()

        def finish_input(_prompt):
            self.assertTrue(self.started.wait(2))
            self.assertIn("Reply: second", output.getvalue())
            self.assertEqual(self.spoken, ["Reply: first"])
            self.release.set()
            raise EOFError

        with (
            mock.patch("jarvis.cli.Assistant", assistant),
            mock.patch("jarvis.cli.speak", side_effect=self.speak),
            mock.patch("jarvis.cli.sys.stdin", io.StringIO("first\nsecond\n")),
            mock.patch("builtins.input", side_effect=finish_input),
            redirect_stdout(output),
        ):
            self.assertEqual(main(["--no-memory", "--speak"]), 0)
        self.assertEqual(self.spoken, ["Reply: first", "Reply: second"])

    def test_high_volume_piped_replies_do_not_exceed_the_speech_queue(self):
        reached_capacity = threading.Event()
        started = self.started

        class FakeAssistant:
            name = "Jarvis"
            registry = ()

            def __init__(self, *_args, **_kwargs):
                pass

            def greet(self):
                return "Hello."

            def respond(self, text):
                if text == "line 1":
                    started.wait(2)
                if text == "line 2":
                    reached_capacity.set()
                return f"Reply: {text}"

            def due_reminders(self):
                return []

            def due_briefing(self):
                return []

            def notify_desktop(self, _text):
                return None

        lines = "\n".join(f"line {number}" for number in range(250))
        result = []
        with (
            mock.patch("jarvis.cli.Assistant", FakeAssistant),
            mock.patch("jarvis.cli.speak", side_effect=self.speak),
            mock.patch("jarvis.ticker._MAX_WAITING", 1),
            mock.patch("jarvis.cli.sys.stdin", io.StringIO(lines)),
            redirect_stdout(io.StringIO()),
        ):
            thread = threading.Thread(target=lambda: result.append(main(["--no-memory", "--speak"])))
            thread.start()
            try:
                self.assertTrue(self.started.wait(2))
                self.assertTrue(reached_capacity.wait(2))
                self.assertTrue(thread.is_alive())
            finally:
                self.release.set()
                thread.join(5)
            self.assertFalse(thread.is_alive())

        self.assertEqual(result, [0])
        self.assertEqual(self.spoken, [f"Reply: line {number}" for number in range(250)])

    def test_piped_speech_drains_past_the_normal_shutdown_grace(self):
        assistant, _ = self.assistant()
        result = []
        input_finished = threading.Event()

        def finish_input(_prompt):
            input_finished.set()
            raise EOFError

        def short_grace(*args, **kwargs):
            return Ticker(*args, grace=0.05, **kwargs)

        def run():
            result.append(main(["--no-memory", "--speak"]))

        with (
            mock.patch("jarvis.cli.Assistant", assistant),
            mock.patch("jarvis.cli.Ticker", side_effect=short_grace),
            mock.patch("jarvis.cli.speak", side_effect=self.speak),
            mock.patch("jarvis.cli.sys.stdin", io.StringIO("first\nsecond\n")),
            mock.patch("builtins.input", side_effect=finish_input),
            redirect_stdout(io.StringIO()),
        ):
            thread = threading.Thread(target=run)
            thread.start()
            try:
                self.assertTrue(input_finished.wait(2))
                self.assertTrue(self.started.wait(2))
                thread.join(0.2)
                self.assertTrue(thread.is_alive())
            finally:
                self.release.set()
                thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertEqual(result, [0])
        self.assertEqual(self.spoken, ["Reply: first", "Reply: second"])

    def test_piped_speech_uses_settings_when_each_reply_was_queued(self):
        settings = []

        def speak(text, **kwargs):
            settings.append(kwargs["settings"])
            self.speak(text, **kwargs)

        def finish_input(_prompt):
            self.assertTrue(self.started.wait(2))
            self.release.set()
            raise EOFError

        with (
            mock.patch.dict("os.environ", {"JARVIS_TTS_VOICE": "", "JARVIS_TTS_RATE": ""}),
            mock.patch("jarvis.cli.speak", side_effect=speak),
            mock.patch("jarvis.cli.sys.stdin", io.StringIO("hello\nset your voice to Daniel\n")),
            mock.patch("builtins.input", side_effect=finish_input),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["--no-memory", "--speak", "--web-search", "off"]), 0)
        self.assertIsNone(settings[0].voice)
        self.assertEqual(settings[1].voice, "Daniel")

    def test_listen_waits_for_speech_before_using_microphone_again(self):
        assistant, _ = self.assistant()
        second_listen = threading.Event()
        result = []

        def transcribe():
            if not self.started.is_set():
                return "first"
            second_listen.set()
            return "exit"

        def run():
            result.append(main(["--no-memory", "--speak", "--listen"]))

        with (
            mock.patch("jarvis.cli.Assistant", assistant),
            mock.patch("jarvis.cli.speak", side_effect=self.speak),
            mock.patch("jarvis.listen.transcribe", side_effect=transcribe),
            mock.patch("jarvis.listen.after_wake_word", side_effect=lambda text: text),
            redirect_stdout(io.StringIO()),
        ):
            thread = threading.Thread(target=run)
            thread.start()
            try:
                self.assertTrue(self.started.wait(2))
                self.assertFalse(second_listen.wait(0.1))
            finally:
                self.release.set()
                thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertTrue(second_listen.is_set())
        self.assertEqual(result, [0])

    def test_recording_defers_reminder_speech_in_both_listen_modes(self):
        for continuous in (False, True):
            with self.subTest(continuous=continuous):
                recording = threading.Event()
                release = threading.Event()
                shown = threading.Event()
                speech_attempted = threading.Event()
                spoken = threading.Event()
                assistant, ready = self.assistant()

                class ListeningAssistant(assistant):
                    def respond(self, text):
                        if text == "listen":
                            match = re.match(listen.PATTERNS[0], text)
                            return listen.handle(match, SimpleNamespace(notify=None, dispatch=None))
                        return super().respond(text)

                def runner(*_args, **_kwargs):
                    recording.set()
                    release.wait(5)
                    return SimpleNamespace(returncode=0, stdout=b"exit" if continuous else b"hello")

                original_transcribe = listen.transcribe

                def transcribe(*_args):
                    return original_transcribe(
                        {"JARVIS_STT_ENABLED": "1", "JARVIS_STT_COMMAND": "hear"}, runner
                    )

                output = io.StringIO()
                write = output.write

                def observe(text):
                    result = write(text)
                    if "Reminder: test." in text:
                        shown.set()
                    return result

                output.write = observe
                voice = mock.Mock(text_as_argument=True)
                voice.arguments.return_value = ["speak"]
                voice.environment.return_value = {}

                def available_voice():
                    speech_attempted.set()
                    return voice

                inputs = iter(["listen", "exit"])
                result = []
                args = ["--no-memory", "--speak", "--web-search", "off"]
                if continuous:
                    args.append("--listen")

                with (
                    mock.patch("jarvis.cli.Assistant", ListeningAssistant),
                    mock.patch("jarvis.cli.Ticker", side_effect=self.fast_ticker),
                    mock.patch("jarvis.listen.transcribe", side_effect=transcribe),
                    mock.patch("jarvis.speech.available_voice", side_effect=available_voice),
                    mock.patch("jarvis.speech.subprocess.run", side_effect=lambda *a, **k: spoken.set()),
                    mock.patch("jarvis.cli.sys.stdin", mock.Mock(isatty=lambda: True)),
                    mock.patch("builtins.input", side_effect=lambda _: next(inputs)),
                    redirect_stdout(output),
                ):
                    thread = threading.Thread(target=lambda: result.append(main(args)), daemon=True)
                    thread.start()
                    try:
                        self.assertTrue(recording.wait(2))
                        ready.set()
                        self.assertTrue(shown.wait(2))
                        self.assertTrue(speech_attempted.wait(2))
                        self.assertFalse(spoken.wait(0.1))
                    finally:
                        release.set()
                        thread.join(3)
                    self.assertFalse(thread.is_alive())
                self.assertEqual(result, [0])
                self.assertTrue(spoken.is_set())

    def test_one_shot_recording_waits_for_active_speech(self):
        speaking = threading.Event()
        release = threading.Event()
        attempting = threading.Event()
        recording = threading.Event()
        assistant, ready = self.assistant()

        class ListeningAssistant(assistant):
            def respond(self, text):
                if text == "listen":
                    match = re.match(listen.PATTERNS[0], text)
                    return listen.handle(match, SimpleNamespace(notify=None, dispatch=None))
                return super().respond(text)

        def say(*_args, **_kwargs):
            speaking.set()
            release.wait(5)

        def runner(*_args, **_kwargs):
            recording.set()
            return SimpleNamespace(returncode=0, stdout=b"hello")

        original_transcribe = listen.transcribe

        def transcribe(*_args):
            attempting.set()
            return original_transcribe(
                {"JARVIS_STT_ENABLED": "1", "JARVIS_STT_COMMAND": "hear"}, runner
            )

        def ask(_prompt):
            if not ready.is_set():
                ready.set()
                if not speaking.wait(2):
                    raise AssertionError("reminder speech did not start")
                return "listen"
            return "exit"

        voice = mock.Mock(text_as_argument=True)
        voice.arguments.return_value = ["speak"]
        voice.environment.return_value = {}
        result = []
        with (
            mock.patch("jarvis.cli.Assistant", ListeningAssistant),
            mock.patch("jarvis.cli.Ticker", side_effect=self.fast_ticker),
            mock.patch("jarvis.listen.transcribe", side_effect=transcribe),
            mock.patch("jarvis.speech.available_voice", return_value=voice),
            mock.patch("jarvis.speech.subprocess.run", side_effect=say),
            mock.patch("jarvis.cli.sys.stdin", mock.Mock(isatty=lambda: True)),
            mock.patch("builtins.input", side_effect=ask),
            redirect_stdout(io.StringIO()),
        ):
            thread = threading.Thread(
                target=lambda: result.append(main(["--no-memory", "--speak", "--web-search", "off"])),
                daemon=True,
            )
            thread.start()
            try:
                self.assertTrue(speaking.wait(2))
                self.assertTrue(attempting.wait(2))
                self.assertFalse(recording.wait(0.1))
            finally:
                release.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertTrue(recording.is_set())
        self.assertEqual(result, [0])

    def test_one_shot_waits_for_speech_queued_before_worker_starts(self):
        queued = threading.Event()
        start_worker = threading.Event()
        speaking = threading.Event()
        finish_speech = threading.Event()
        attempting = threading.Event()
        recording = threading.Event()
        assistant, ready = self.assistant()
        original_serve = _Lane._serve
        original_offer = _Lane.offer
        original_transcribe = listen.transcribe

        class ListeningAssistant(assistant):
            def respond(self, text):
                if text == "listen":
                    match = re.match(listen.PATTERNS[0], text)
                    return listen.handle(match, SimpleNamespace(notify=None, dispatch=None))
                return super().respond(text)

        def serve(lane):
            if lane.thread.name == "jarvis-speech":
                start_worker.wait(5)
            original_serve(lane)

        def offer(lane, item):
            accepted = original_offer(lane, item)
            if accepted and lane.thread.name == "jarvis-speech":
                queued.set()
            return accepted

        def transcribe(*_args):
            attempting.set()

            def runner(*_args, **_kwargs):
                recording.set()
                return SimpleNamespace(returncode=0, stdout=b"hello")

            return original_transcribe(
                {"JARVIS_STT_ENABLED": "1", "JARVIS_STT_COMMAND": "hear"}, runner
            )

        def say(*_args, **_kwargs):
            speaking.set()
            finish_speech.wait(5)

        def ask(_prompt):
            if not ready.is_set():
                ready.set()
                if not queued.wait(2):
                    raise AssertionError("reminder speech was not queued")
                return "listen"
            return "exit"

        voice = mock.Mock(text_as_argument=True)
        voice.arguments.return_value = ["speak"]
        voice.environment.return_value = {}
        output = io.StringIO()
        result = []
        with (
            mock.patch("jarvis.cli.Assistant", ListeningAssistant),
            mock.patch("jarvis.cli.Ticker", side_effect=self.fast_ticker),
            mock.patch.object(_Lane, "_serve", new=serve),
            mock.patch.object(_Lane, "offer", new=offer),
            mock.patch("jarvis.listen.transcribe", side_effect=transcribe),
            mock.patch("jarvis.speech.available_voice", return_value=voice),
            mock.patch("jarvis.speech.subprocess.run", side_effect=say),
            mock.patch("jarvis.cli.sys.stdin", mock.Mock(isatty=lambda: True)),
            mock.patch("builtins.input", side_effect=ask),
            redirect_stdout(output),
        ):
            thread = threading.Thread(
                target=lambda: result.append(main(["--no-memory", "--speak", "--web-search", "off"])),
                daemon=True,
            )
            thread.start()
            try:
                self.assertTrue(attempting.wait(2))
                self.assertIn("Reminder: test.", output.getvalue())
                self.assertFalse(recording.wait(0.1))
                start_worker.set()
                self.assertTrue(speaking.wait(2))
                self.assertFalse(recording.wait(0.1))
            finally:
                start_worker.set()
                finish_speech.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())
        self.assertTrue(recording.is_set())
        self.assertEqual(result, [0])

    def test_recording_failure_releases_audio_for_speech(self):
        def fail(*_args, **_kwargs):
            raise subprocess.TimeoutExpired("hear", 1)

        self.assertEqual(
            listen.transcribe({"JARVIS_STT_ENABLED": "1", "JARVIS_STT_COMMAND": "hear"}, fail),
            "",
        )
        voice = mock.Mock(text_as_argument=True)
        voice.arguments.return_value = ["speak"]
        voice.environment.return_value = {}
        with (
            mock.patch("jarvis.speech.available_voice", return_value=voice),
            mock.patch("jarvis.speech.subprocess.run") as run,
        ):
            speech.speak("hello")
        run.assert_called_once()

    def test_discarded_and_rejected_speech_do_not_block_recording(self):
        shown = []
        ticker = Ticker(lambda: [], shown.append, spoken=lambda _text: lambda: None)
        with mock.patch("jarvis.ticker._MAX_WAITING", 1):
            ticker.say("waiting")
            ticker.say("rejected")
            self.assertEqual(ticker._speech_lane.close(0), 1)
            ticker.say("closed")
        self.assertEqual(len(shown), 2)

        finished = threading.Event()

        def record():
            listen.transcribe(
                {"JARVIS_STT_ENABLED": "1", "JARVIS_STT_COMMAND": "hear"},
                lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout=b"hello"),
            )
            finished.set()

        thread = threading.Thread(target=record, daemon=True)
        thread.start()
        self.assertTrue(finished.wait(2))
        thread.join(2)

    def test_failed_speech_worker_releases_pending_reservations(self):
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        shown = []

        def prepare(text):
            def deliver():
                if text == "bad":
                    started.set()
                    release.wait(5)
                    raise ValueError("no voice")
            return deliver

        def show(text):
            if "speech unavailable" in text:
                raise BrokenPipeError("screen gone")
            shown.append(text)

        ticker = Ticker(lambda: [], show, spoken=prepare)
        with mock.patch("threading.excepthook"):
            ticker._speech_lane.thread.start()
            try:
                ticker.say("bad")
                self.assertTrue(started.wait(2))
                ticker.say("waiting")
            finally:
                release.set()
                ticker._speech_lane.thread.join(2)
            self.assertFalse(ticker._speech_lane.thread.is_alive())
        ticker.say("after failure")
        self.assertEqual(len(shown), 1)

        def record():
            listen.transcribe(
                {"JARVIS_STT_ENABLED": "1", "JARVIS_STT_COMMAND": "hear"},
                lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stdout=b"hello"),
            )
            finished.set()

        thread = threading.Thread(target=record, daemon=True)
        thread.start()
        self.assertTrue(finished.wait(2))
        thread.join(2)
        self.assertEqual(ticker._speech_lane.close(0), 2)

    def test_abandoned_busy_speech_does_not_leak_or_overlap_recording(self):
        task_started = threading.Event()
        continue_task = threading.Event()
        recording = threading.Event()
        finish_recording = threading.Event()
        speech_attempted = threading.Event()
        spoken = threading.Event()

        def deliver():
            task_started.set()
            continue_task.wait(5)
            speech.speak("hello")

        def runner(*_args, **_kwargs):
            recording.set()
            finish_recording.wait(5)
            return SimpleNamespace(returncode=0, stdout=b"hello")

        def record():
            listen.transcribe(
                {"JARVIS_STT_ENABLED": "1", "JARVIS_STT_COMMAND": "hear"}, runner
            )

        voice = mock.Mock(text_as_argument=True)
        voice.arguments.return_value = ["speak"]
        voice.environment.return_value = {}

        def available_voice():
            speech_attempted.set()
            return voice

        ticker = Ticker(lambda: [], lambda _text: None, spoken=lambda _text: deliver)
        thread = threading.Thread(target=record, daemon=True)
        with (
            mock.patch("jarvis.speech.available_voice", side_effect=available_voice),
            mock.patch("jarvis.speech.subprocess.run", side_effect=lambda *a, **k: spoken.set()),
        ):
            ticker._speech_lane.thread.start()
            try:
                ticker.say("hello")
                self.assertTrue(task_started.wait(2))
                ticker.say("waiting")
                self.assertEqual(ticker._speech_lane.close(0), 2)
                thread.start()
                self.assertTrue(recording.wait(2))
                continue_task.set()
                self.assertTrue(speech_attempted.wait(2))
                self.assertFalse(spoken.wait(0.1))
            finally:
                continue_task.set()
                finish_recording.set()
                if thread.ident is not None:
                    thread.join(2)
                ticker._speech_lane.thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertFalse(ticker._speech_lane.thread.is_alive())
        self.assertTrue(spoken.is_set())

    def test_speech_shutdown_reports_and_discards_unfinished_queue(self):
        shown = []

        def prepare(text):
            return lambda: self.speak(text)

        ticker = Ticker(lambda: [], shown.append, spoken=prepare, grace=0.05)
        with ticker:
            ticker.say("first")
            self.assertTrue(self.started.wait(2))
            ticker.say("second")
        self.assertIn("did not wait for: 2", shown[0])
        self.release.set()
        ticker._speech_lane.thread.join(2)
        self.assertEqual(self.spoken, ["first"])
        self.assertEqual(len(shown), 1)

    def test_cli_and_tui_report_speech_errors(self):
        assistant, _ = self.assistant()
        output = io.StringIO()
        speaking = threading.Event()

        def screen(_loop, app, _color):
            app.submit("first")
            self.assertTrue(app.settle(2))
            self.assertTrue(speaking.wait(2))
            app.close()
            self.release.set()

        def delayed_error(*_args, **_kwargs):
            speaking.set()
            self.release.wait(2)
            raise ValueError("broken voice")

        with (
            mock.patch("jarvis.cli.Assistant", assistant),
            mock.patch("jarvis.cli.speak", side_effect=ValueError("broken voice")),
            mock.patch("jarvis.cli.sys.stdin", io.StringIO("first\nexit\n")),
            redirect_stdout(output),
        ):
            self.assertEqual(main(["--no-memory", "--speak"]), 0)
        self.assertIn("(speech unavailable: broken voice)", output.getvalue())

        output = io.StringIO()
        with (
            mock.patch("jarvis.tui.Assistant", assistant),
            mock.patch("jarvis.tui.speech.speak", side_effect=delayed_error),
            mock.patch("jarvis.tui.threading.main_thread", return_value=object()),
            mock.patch("curses.wrapper", side_effect=screen),
            redirect_stdout(output),
        ):
            self.assertEqual(tui.run(Memory(None), speak=True), 0)
        self.assertIn("(speech unavailable: broken voice)", output.getvalue())


if __name__ == "__main__":
    unittest.main()
