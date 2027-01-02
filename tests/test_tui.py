"""Tests for the full-screen terminal interface, ``jarvis --tui``.

Almost all of the interface is :class:`jarvis.tui.App`, which turns key names
into :class:`jarvis.tui.Frame` objects without a terminal, so most tests feed
it keys and read the frame as text. ``TerminalTests`` runs the real thing in a
pseudo-terminal.
"""

import io
import os
import re
import select
import signal
import subprocess
import sys
import threading
import time
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from jarvis import tui
from jarvis.cli import main
from jarvis.skills import Skill, build_default_registry

ROOT = Path(__file__).resolve().parents[1]
SKILLS = tuple(build_default_registry())


def run_cli(argv, stdin):
    output = io.StringIO()
    with redirect_stdout(output), mock.patch("jarvis.cli.sys.stdin", io.StringIO(stdin)):
        exit_code = main(argv)
    return exit_code, output.getvalue()


def fake_skill(name, description, *examples):
    return Skill(name, description, [re.escape(name)], lambda *args: "", examples)


FAKE_SKILLS = (
    fake_skill(
        "weather",
        "Give the current weather for a place.",
        "weather in Paris",
        "will it rain tomorrow?",
    ),
    fake_skill(
        "unit-conversion",
        "Convert between units.",
        "convert 10 km to miles",
        "convert 5 kg to pounds",
    ),
    fake_skill("emergency-call", "Call the emergency services.", "call the police in Kenya"),
)


def echo(text):
    return f"You said {text}"


class AppTestCase(unittest.TestCase):
    def app(self, respond=echo, **options):
        options.setdefault("greeting", "Jarvis online. Type 'help' to see what I can do.")
        options.setdefault("skills", SKILLS)
        options.setdefault("animate", False)
        app = tui.App(respond, **options)
        self.addCleanup(app.close)
        return app

    def ask(self, app, text):
        app.submit(text)
        self.assertTrue(app.settle(5), f"no reply to {text!r}")

    def blocked(self, reply="done"):
        """A respond function that waits for the returned event to be set."""

        release = threading.Event()
        self.addCleanup(release.set)
        return (lambda text: reply if release.wait(5) else "timed out"), release


class TextTests(unittest.TestCase):
    def test_cell_width_counts_wide_and_zero_width_characters(self):
        self.assertEqual(tui.cell_width("Jarvis"), 6)
        self.assertEqual(tui.cell_width("\u65e5\u672c"), 4)
        self.assertEqual(tui.cell_width("e\u0301"), 1)
        self.assertEqual(tui.cell_width("a\u200bb"), 2)

    def test_fit_cuts_to_the_width_with_an_ellipsis(self):
        self.assertEqual(tui.fit("Jarvis", 10), "Jarvis")
        self.assertEqual(tui.fit("personal companion", 10), "personal\u2026")
        self.assertEqual(tui.fit("\u65e5\u672c\u8a9e\u306e\u6587", 5), "\u65e5\u672c\u2026")
        self.assertEqual(tui.fit("abcdef", 4, "..."), "a...")
        self.assertEqual(tui.fit("abc", 0), "")

    def test_clean_removes_escape_sequences_and_control_characters(self):
        text = "\x1b[31mred\x1b[0m \x1b]0;title\x07ok\r\nnext\tline\x07\u202eevil"
        self.assertEqual(tui.clean(text), "red ok\nnext    lineevil")

    def test_wrap_keeps_rows_in_width_with_a_hanging_indent(self):
        line = "- calculator: Do arithmetic with numbers and brackets."
        rows = tui.wrap_segments([(line, "plain")], 20, 2)
        lines = ["".join(text for text, _ in row) for row in rows]
        self.assertEqual(
            [line.rstrip() for line in lines],
            ["- calculator: Do", "  arithmetic with", "  numbers and", "  brackets."],
        )
        self.assertTrue(all(tui.cell_width(line) <= 20 for line in lines))

    def test_wrap_splits_long_words_and_keeps_their_style(self):
        url = "https://example.com/a/very/long/path"
        rows = tui.wrap_segments([("see ", "plain"), (url, "link")], 12)
        self.assertTrue(all(sum(tui.cell_width(t) for t, _ in row) <= 12 for row in rows))
        self.assertEqual("".join(t for row in rows for t, s in row if s == "link"), url)

    def test_wrap_gives_one_row_for_an_empty_line(self):
        self.assertEqual(tui.wrap_segments([], 10), [[]])


class SuggestionTests(unittest.TestCase):
    def test_every_starter_is_an_example_of_a_suggested_skill(self):
        starters = tui.suggest(SKILLS, "", limit=len(tui.STARTERS))
        self.assertEqual([found.example for found in starters], list(tui.STARTERS))

    def test_skills_that_act_or_delete_are_never_suggested(self):
        self.assertLessEqual(tui.NOT_SUGGESTED, {skill.name for skill in SKILLS})
        for skill in SKILLS:
            for example in skill.examples:
                for text in {example, example.split()[0]}:
                    found = {s.skill for s in tui.suggest(SKILLS, text, limit=100)}
                    self.assertFalse(found & tui.NOT_SUGGESTED, text)

    def test_edit_note_is_not_suggested(self):
        found = tui.suggest(SKILLS, "change note", limit=100)
        self.assertNotIn("edit-note", [suggestion.skill for suggestion in found])
        self.assertNotIn("change note 2 to call dad", [suggestion.example for suggestion in found])

    def test_home_assistant_actions_are_not_suggested(self):
        found = tui.suggest(SKILLS, "turn off", limit=100)
        self.assertNotIn("home-assistant", [suggestion.skill for suggestion in found])
        self.assertNotIn("turn off the stairs light", [suggestion.example for suggestion in found])

    def test_voice_input_is_not_suggested(self):
        for text in ("l", "listen"):
            with self.subTest(text=text):
                found = tui.suggest(SKILLS, text, limit=100)
                self.assertNotIn("listen", [suggestion.skill for suggestion in found])

    def test_examples_that_overwrite_settings_are_not_suggested(self):
        for text, name in (
            ("add contact", "contacts"),
            ("set my location", "home-location"),
            ("schedule", "briefing"),
        ):
            with self.subTest(name=name):
                self.assertNotIn(name, [item.skill for item in tui.suggest(SKILLS, text, limit=100)])

    def test_examples_starting_with_the_text_come_first(self):
        found = tui.suggest(FAKE_SKILLS, "conv")
        self.assertEqual(
            [s.example for s in found], ["convert 10 km to miles", "convert 5 kg to pounds"]
        )

    def test_every_word_is_matched_against_names_descriptions_and_examples(self):
        found = tui.suggest(FAKE_SKILLS, "rain")
        self.assertEqual(
            [(s.skill, s.example) for s in found], [("weather", "will it rain tomorrow?")]
        )
        self.assertEqual([s.skill for s in tui.suggest(FAKE_SKILLS, "curr weath")], ["weather"])
        self.assertEqual(tui.suggest(FAKE_SKILLS, "zzz"), [])
        self.assertEqual(tui.suggest(FAKE_SKILLS, "call"), [])

    def test_skills_with_an_example_that_mentions_the_words_come_first(self):
        skills = (
            fake_skill("greeting", "Say hello and start a conversation.", "hello"),
            fake_skill("converter", "Change one unit into another.", "10 km in miles"),
            fake_skill("unit-list", "List the units I can convert.", "what units can you convert?"),
        )
        self.assertEqual(
            [s.example for s in tui.suggest(skills, "conv")],
            ["what units can you convert?", "10 km in miles", "hello"],
        )

    def test_what_was_typed_is_not_suggested_again(self):
        found = tui.suggest(FAKE_SKILLS, "Weather in Paris")
        self.assertNotIn("weather in Paris", [s.example for s in found])

    def test_real_examples_are_found_by_their_start(self):
        found = tui.suggest(SKILLS, "convert 10")
        self.assertTrue(found and found[0].example.lower().startswith("convert 10"))


class LineEditorTests(unittest.TestCase):
    def test_readline_style_editing(self):
        editor = tui.LineEditor()
        editor.insert("hello world")
        editor.left()
        editor.left()
        editor.backspace()
        self.assertEqual((editor.text, editor.cursor), ("hello wold", 8))
        editor.delete()
        self.assertEqual(editor.text, "hello wod")
        editor.home()
        editor.kill_end()
        self.assertEqual(editor.text, "")
        editor.insert("one two three")
        editor.kill_word()
        self.assertEqual(editor.text, "one two ")
        editor.kill_start()
        self.assertEqual((editor.text, editor.cursor), ("", 0))

    def test_history_comes_back_to_the_draft(self):
        editor = tui.LineEditor()
        for text in ("first", "second", "second"):
            editor.remember(text)
        self.assertEqual(editor.history, ["first", "second"])
        editor.insert("dra")
        seen = []
        for move in ("previous", "previous", "previous", "next", "next", "next"):
            getattr(editor, move)()
            seen.append(editor.text)
        self.assertEqual(seen, ["second", "first", "first", "second", "dra", "dra"])

    def test_long_text_scrolls_to_keep_the_cursor_in_view(self):
        editor = tui.LineEditor()
        editor.insert("abcdefghijklmnopqrstuvwxyz")
        self.assertEqual(editor.view(10), ("rstuvwxyz", 9))
        editor.home()
        self.assertEqual(editor.view(10), ("abcdefghij", 0))

    def test_a_pasted_block_becomes_one_line(self):
        keys = list("one") + ["enter"] + list("two") + ["tab", "x", "enter"]
        self.assertEqual(
            tui.coalesce_paste(keys), list("one") + [" "] + list("two") + [" ", "x", "enter"]
        )
        self.assertEqual(tui.coalesce_paste(["enter"]), ["enter"])
        self.assertEqual(tui.coalesce_paste(["a", "tab"]), ["a", "tab"])


class AppTests(AppTestCase):
    def test_sends_messages_and_shows_replies(self):
        app = self.app()
        self.ask(app, "calculate 21 * 2")
        text = app.frame(100, 24).text()
        self.assertIn("   you \u203a calculate 21 * 2", text)
        self.assertIn("jarvis \u203a You said calculate 21 * 2", text)
        self.assertEqual(app.editor.history, ["calculate 21 * 2"])

    def test_the_real_assistant_answers(self):
        from jarvis.assistant import Assistant
        from jarvis.memory import Memory

        assistant = Assistant(memory=Memory(None), web_search="off")
        app = self.app(assistant.respond, greeting=assistant.greet(), skills=assistant.registry)
        self.ask(app, "calculate 21 * 2")
        self.assertIn("jarvis \u203a 21 * 2 = 42", app.frame(120, 30).text())

    def test_exit_commands_and_ctrl_d_leave(self):
        for keys in (list("exit") + ["enter"], list("QUIT") + ["enter"], ["ctrl-d"]):
            app = self.app()
            for key in keys:
                app.key(key)
            self.assertFalse(app.running, keys)
        app = self.app()
        app.keys(list("ab") + ["left", "ctrl-d"])
        self.assertTrue(app.running)
        self.assertEqual(app.editor.text, "a")

    def test_up_and_down_recall_earlier_messages(self):
        app = self.app()
        self.ask(app, "first")
        self.ask(app, "second")
        app.key("up")
        self.assertEqual(app.editor.text, "second")
        for key in ("up", "down", "down"):
            app.key(key)
        self.assertEqual(app.editor.text, "")

    def test_tab_cycles_suggestions_and_escape_puts_the_text_back(self):
        app = self.app(skills=FAKE_SKILLS)
        app.keys(list("conv"))
        app.key("tab")
        self.assertEqual(app.editor.text, "convert 10 km to miles")
        self.assertIn("1/2 unit-conversion", app.frame(100, 24).text())
        seen = []
        for key in ("tab", "tab", "shift-tab"):
            app.key(key)
            seen.append(app.editor.text)
        self.assertEqual(
            seen, ["convert 5 kg to pounds", "convert 10 km to miles", "convert 5 kg to pounds"]
        )
        app.key("escape")
        self.assertEqual(app.editor.text, "conv")
        app.editor.set("zzz")
        app.key("tab")
        self.assertIn("No suggestions here", app.frame(100, 24).text())

    def test_the_wide_layout_lists_suggestions_as_you_type(self):
        app = self.app(skills=FAKE_SKILLS)
        text = app.frame(120, 24).text()
        self.assertIn("Try asking", text)
        self.assertIn("weather in Paris", text)
        app.keys(list("conv"))
        text = app.frame(120, 24).text()
        self.assertIn("Suggestions 2", text)
        self.assertIn("convert 5 kg to pounds", text)
        self.assertNotIn("weather in Paris", text)
        self.assertNotIn("Suggestions", app.frame(100, 24).text())

    def test_enter_while_answering_keeps_the_next_message(self):
        respond, release = self.blocked()
        asked = []
        app = self.app(lambda text: asked.append(text) or respond(text))
        app.submit("slow question")
        self.assertTrue(app.busy)
        self.assertIn("thinking", app.frame(100, 24).text())
        app.keys(list("next"))
        app.key("enter")
        self.assertEqual(app.editor.text, "next")
        self.assertIn("Still answering", app.frame(100, 24).text())
        release.set()
        self.assertTrue(app.settle(5))
        self.assertFalse(app.busy)
        self.assertEqual(asked, ["slow question"])
        self.assertIn("jarvis \u203a done", app.frame(100, 24).text())

    def test_ctrl_c_cancels_a_reply_that_is_on_its_way(self):
        respond, release = self.blocked("too late")
        app = self.app(respond)
        app.submit("slow question")
        app.key("ctrl-c")
        self.assertFalse(app.busy)
        self.assertIn("(cancelled)", app.frame(100, 24).text())
        release.set()
        self.assertTrue(app.settle(5))
        self.assertNotIn("too late", app.frame(100, 24).text())

    def test_cancelling_stops_the_answer_that_is_under_way(self):
        stops = []
        respond, release = self.blocked("too late")
        entered = threading.Event()
        app = self.app(lambda text: entered.set() or respond(text), stop=lambda: stops.append(1))
        app.key("ctrl-c")
        self.assertEqual(stops, [])
        app.submit("slow question")
        self.assertTrue(entered.wait(5))
        app.raise_if_cancelled()
        app.key("ctrl-c")
        self.assertEqual(stops, [1])
        with self.assertRaises(KeyboardInterrupt):
            app.raise_if_cancelled()
        app.raise_if_cancelled()
        release.set()
        self.assertTrue(app.settle(5))
        app.raise_if_cancelled()
        self.assertNotIn("too late", app.frame(100, 24).text())

    def test_closing_stops_the_answer_that_is_under_way(self):
        stops = []
        respond, release = self.blocked()
        entered = threading.Event()
        app = self.app(lambda text: entered.set() or respond(text), stop=lambda: stops.append(1))
        app.submit("slow question")
        self.assertTrue(entered.wait(5))
        app.close()
        self.assertEqual(stops, [1])
        with self.assertRaises(KeyboardInterrupt):
            app.raise_if_cancelled()

    @unittest.skipUnless(hasattr(signal, "pthread_kill"), "needs signal.pthread_kill")
    def test_ctrl_c_interrupts_a_skill_answering_on_the_main_thread(self):
        # As tui.run does: answer on the main thread, interrupt it with SIGINT.
        if threading.current_thread() is not threading.main_thread():
            self.skipTest("signals are only handled on the main thread")
        main_thread = threading.main_thread()
        slow = threading.Semaphore(0)

        def respond(text):
            if text == "slow question":
                slow.release()
                # Python code between sleeps, as in a skill: a SIGINT that lands
                # just before a blocking call is handled when that call returns.
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    time.sleep(0.01)
                return "too late"
            return f"You said {text}"

        app = self.app(
            respond,
            worker=False,
            stop=lambda: signal.pthread_kill(main_thread.ident, signal.SIGINT),
        )
        previous = signal.signal(signal.SIGINT, lambda signum, frame: app.raise_if_cancelled())
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        seconds = {}

        def person():
            try:
                app.submit("slow question")
                self.assertTrue(slow.acquire(timeout=5))
                started = time.monotonic()
                app.key("ctrl-c")
                app.submit("next question")
                if app.settle(5):
                    seconds["next"] = time.monotonic() - started
                app.submit("slow question")
                self.assertTrue(slow.acquire(timeout=5))
                seconds["closing"] = time.monotonic()
            finally:
                app.close()

        helper = threading.Thread(target=person)
        helper.start()
        app.serve()
        seconds["closed"] = time.monotonic() - seconds.get("closing", 0)
        helper.join(10)
        self.assertLess(seconds.get("next", 99), 5)
        self.assertLess(seconds["closed"], 5)
        text = app.frame(100, 24).text()
        self.assertIn("(cancelled)", text)
        self.assertIn("You said next question", text)
        self.assertNotIn("too late", text)

    def test_ctrl_c_clears_the_line_then_says_how_to_leave(self):
        app = self.app()
        app.keys(list("abc"))
        app.key("ctrl-c")
        self.assertEqual(app.editor.text, "")
        app.key("ctrl-c")
        self.assertTrue(app.running)
        self.assertIn("Press Ctrl-D or type 'exit' to leave", app.frame(100, 24).text())

    def test_a_failing_skill_is_shown_rather_than_raised(self):
        def respond(text):
            raise RuntimeError("boom")

        app = self.app(respond)
        self.ask(app, "anything")
        self.assertIn("(something went wrong: boom)", app.frame(100, 24).text())
        self.assertFalse(app.busy)

    def test_progress_notes_come_before_the_reply(self):
        def respond(text):
            app.notify("(searching Wikipedia for 'x'...)")
            return "found it"

        app = self.app(respond)
        self.ask(app, "who is x?")
        text = app.frame(100, 24).text()
        self.assertLess(text.index("searching Wikipedia"), text.index("found it"))

    def test_replies_are_spoken_and_speech_problems_shown(self):
        spoken = []
        app = self.app(speak=spoken.append)
        self.ask(app, "hello")
        self.assertEqual(spoken, ["You said hello"])
        self.assertIn("voice on", app.frame(100, 24).text())

        def broken(reply):
            raise RuntimeError("no voice")

        app = self.app(speak=broken)
        self.ask(app, "hello")
        self.assertIn("(speech unavailable: no voice)", app.frame(100, 24).text())

    def test_speech_remains_cancellable_after_reply_is_shown(self):
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        stops = []

        def speak(reply):
            entered.set()
            release.wait(5)

        app = self.app(speak=speak, stop=lambda: (stops.append(1), release.set()))
        app.submit("hello")
        self.assertTrue(entered.wait(5))
        app.poll()
        self.assertIn("You said hello", app.frame(100, 24).text())
        self.assertTrue(app.busy)
        app.key("ctrl-c")
        self.assertEqual(stops, [1])
        self.assertTrue(app.settle(5))
        self.assertFalse(app.busy)

    def test_cancelled_request_done_does_not_clear_new_pending_request(self):
        first_entered, second_entered = threading.Event(), threading.Event()
        first_release, second_release = threading.Event(), threading.Event()
        self.addCleanup(first_release.set)
        self.addCleanup(second_release.set)

        def respond(text):
            if text == "first":
                first_entered.set()
                first_release.wait(5)
            else:
                second_entered.set()
                second_release.wait(5)
            return text

        app = self.app(respond)
        app.submit("first")
        self.assertTrue(first_entered.wait(5))
        app.key("ctrl-c")
        app.submit("second")
        first_release.set()
        self.assertTrue(second_entered.wait(5))
        app.poll()
        self.assertTrue(app.busy)
        app.key("ctrl-c")
        second_release.set()
        self.assertTrue(app.settle(5))
        self.assertNotIn("jarvis \u203a second", app.frame(100, 24).text())

    def test_a_pasted_block_is_sent_once(self):
        asked = []
        app = self.app(lambda text: asked.append(text) or "ok")
        app.keys(list("line one") + ["enter"] + list("line two") + ["enter"])
        self.assertTrue(app.settle(5))
        self.assertEqual(asked, ["line one line two"])

    def test_bracketed_paste_across_reads_does_not_submit(self):
        asked = []
        app = self.app(lambda text: asked.append(text) or "ok")
        decoder = tui.KeyDecoder()
        fake = types.SimpleNamespace()
        for batch in ("\x1b[20", "0~" + "a" * 4095 + "\n", "next\tline\x1b[20", "1~"):
            app.keys(decoder.feed(fake, list(batch)))
            self.assertEqual(asked, [])
        self.assertEqual(app.editor.text, "a" * 4095 + " next line")
        app.keys(decoder.feed(fake, ["\r"]))
        self.assertTrue(app.settle(5))
        self.assertEqual(asked, ["a" * 4095 + " next line"])

    def test_a_long_reply_is_shown_from_its_question(self):
        reply = "\n".join(f"line {n}" for n in range(1, 61))
        app = self.app(lambda text: reply)
        self.ask(app, "count to sixty")
        lines = app.frame(80, 24).lines()
        self.assertIn("you \u203a count to sixty", lines[1])
        self.assertIn("\u2193 41 more \u00b7 Esc for latest", lines[21])
        app.key("escape")
        lines = app.frame(80, 24).lines()
        self.assertIn("line 60", lines[20])
        self.assertNotIn("more", lines[21])
        app.key("pageup")
        self.assertIn("\u2193 19 more", app.frame(80, 24).lines()[21])
        app.key("pagedown")
        self.assertIn("line 60", app.frame(80, 24).lines()[20])

    def test_ctrl_l_clears_the_conversation(self):
        app = self.app()
        self.ask(app, "hello")
        app.key("ctrl-l")
        self.assertTrue(app.repaint)
        self.assertNotIn("hello", app.frame(100, 24).text())
        self.assertEqual(app.editor.history, ["hello"])

    def test_replies_cannot_restyle_the_terminal(self):
        app = self.app(lambda text: "\x1b[2J\x1b]0;pwned\x07safe\x1b[31m text\x9b")
        self.ask(app, "x")
        text = app.frame(100, 24).text()
        self.assertIn("jarvis \u203a safe text", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("pwned", text)

    def test_replies_are_revealed_then_shown_in_full(self):
        now = [0.0]
        app = self.app(lambda text: "x" * 300, animate=True, clock=lambda: now[0])
        app.submit("go")
        deadline = time.monotonic() + 5
        while app.busy and time.monotonic() < deadline:
            app.poll()
            time.sleep(0.01)
        self.assertEqual(app.frame(80, 24).text().count("x"), 0)
        now[0] += 0.1
        self.assertEqual(app.frame(80, 24).text().count("x"), 150)
        self.assertEqual(app.timeout(), 0.03)
        app.key("a")
        self.assertEqual(app.frame(80, 24).text().count("x"), 300)
        self.assertTrue(app.settle(5))
        self.assertIsNone(app.timeout())

    def test_a_tiny_window_asks_to_be_made_bigger(self):
        frame = self.app().frame(20, 5)
        self.assertIn("Make the window", frame.text())
        self.assertIsNone(frame.cursor)


class FrameTests(AppTestCase):
    SIZES = [
        (width, height)
        for width in (0, 1, 29, 30, 31, 45, 64, 80, 103, 104, 105, 133, 200)
        for height in (0, 1, 6, 7, 9, 10, 11, 24, 50)
    ]

    def states(self, unicode):
        """Apps in every state worth painting."""

        wide = "" if not unicode else " \u65e5\u672c\u8a9e\u306e\u6587\u7ae0 caf\u00e9"
        reply = "\n".join(
            [
                "Here is what I can do:",
                "- calculator: Do arithmetic" + wide + " with numbers, brackets and powers.",
                "    e.g. calculate 21 * 2",
                "See https://example.com/a/really/long/address/that/does/not/fit/anywhere" + wide,
                "x" * 150,
                "",
                "1. a numbered line that goes on and on and on and on and on and on and on",
            ]
        )
        fresh = self.app(unicode=unicode)
        talking = self.app(lambda text: reply, unicode=unicode, speak=lambda reply: None)
        for _ in range(3):
            self.ask(talking, "help" + wide)
        talking.keys(list("a long line being typed" * 4 + wide))
        respond, _ = self.blocked()
        busy = self.app(respond, unicode=unicode)
        busy.submit("slow question")
        cycling = self.app(unicode=unicode)
        cycling.key("tab")
        scrolled = self.app(lambda text: reply, unicode=unicode)
        self.ask(scrolled, "help")
        scrolled.frame(80, 12)
        scrolled.key("pageup")
        return {
            "fresh": fresh,
            "talking": talking,
            "busy": busy,
            "cycling": cycling,
            "scrolled": scrolled,
        }

    def check(self, unicode):
        for name, app in self.states(unicode).items():
            for width, height in self.SIZES:
                with self.subTest(state=name, width=width, height=height):
                    frame = app.frame(width, height)
                    lines = frame.lines()
                    self.assertEqual(len(lines), height)
                    self.assertEqual({tui.cell_width(line) for line in lines} - {width}, set())
                    if frame.cursor is not None:
                        y, x = frame.cursor
                        self.assertTrue(0 <= y < height and 0 <= x < width, frame.cursor)
                    if not unicode:
                        self.assertTrue(all(line.isascii() for line in lines))

    def test_every_frame_fills_the_screen_exactly(self):
        self.check(unicode=True)

    def test_ascii_terminals_get_only_ascii(self):
        self.check(unicode=False)


class KeyNameTests(unittest.TestCase):
    def test_keys_are_named(self):
        fake = types.SimpleNamespace(KEY_UP=259, KEY_BTAB=353, KEY_RESIZE=410, KEY_PPAGE=339)
        cases = {
            "\r": "enter",
            "\t": "tab",
            "\x03": "ctrl-c",
            "\x1b": "escape",
            "\x7f": "backspace",
            "a": "a",
            "\u00e9": "\u00e9",
            "\x00": None,
            259: "up",
            353: "shift-tab",
            339: "pageup",
            410: "resize",
            999: None,
        }
        for key, name in cases.items():
            self.assertEqual(tui.key_name(fake, key), name, key)

    def test_escape_sequences_curses_did_not_decode_are_never_typed(self):
        fake = types.SimpleNamespace(KEY_UP=259)
        cases = {
            "\x1b[A": ["up"],
            "\x1bOB": ["down"],
            "\x1b[1;5C": ["right"],
            "\x1b[H\x1b[F": ["home", "end"],
            "\x1b[5~\x1b[6~\x1b[3~": ["pageup", "pagedown", "delete"],
            "\x1b[200~hi": ["h", "i"],
            "\x1b[Zab": ["shift-tab", "a", "b"],
            "\x1b[15~\x1b[Mab": ["a", "b"],
            "\x1b": ["escape"],
            "\x1bx": ["escape", "x"],
            "\x1b[": ["escape", "["],
        }
        for keys, names in cases.items():
            self.assertEqual(tui.key_names(fake, list(keys)), names, repr(keys))
        self.assertEqual(tui.key_names(fake, ["a", 259, "\x00"]), ["a", "up"])

    def test_decoder_preserves_keys_and_flushes_a_standalone_escape(self):
        fake = types.SimpleNamespace(KEY_UP=259)
        decoder = tui.KeyDecoder()
        self.assertEqual(decoder.feed(fake, ["\x1b"]), [])
        self.assertEqual(decoder.feed(fake, [], flush=True), ["escape"])
        self.assertEqual(decoder.feed(fake, list("\x1b[")), [])
        self.assertEqual(decoder.feed(fake, []), [])
        self.assertEqual(decoder.feed(fake, ["A", 259]), ["up", "up"])
        self.assertEqual(
            decoder.feed(fake, list("\x1b[200~a\x03\nb\x1b[201~")), ["a", " ", "b"]
        )


class FakeTerminal(io.StringIO):
    def isatty(self):
        return True

    def fileno(self):
        raise io.UnsupportedOperation("no file descriptor")


class AvailabilityTests(unittest.TestCase):
    def test_needs_an_interactive_terminal(self):
        reason = tui.unavailable_reason(io.StringIO(), FakeTerminal())
        self.assertEqual(reason, "it needs an interactive terminal")

    def test_dumb_terminals_are_refused(self):
        with mock.patch.dict(os.environ, {"TERM": "dumb"}):
            reason = tui.unavailable_reason(FakeTerminal(), FakeTerminal())
        self.assertIn("dumb", reason)

    def test_unknown_terminals_are_refused(self):
        with mock.patch.dict(os.environ, {"TERM": "xterm-256color"}):
            reason = tui.unavailable_reason(FakeTerminal(), FakeTerminal())
        self.assertIn("xterm-256color", reason)


class CliTests(unittest.TestCase):
    def test_one_piped_line_is_answered_without_the_interface(self):
        exit_code, output = run_cli(["--no-memory", "--tui"], stdin="calculate 2 + 2\n")
        self.assertEqual((exit_code, output.strip()), (0, "2 + 2 = 4"))

    def test_falls_back_to_the_plain_prompt_without_a_terminal(self):
        errors = io.StringIO()
        with redirect_stderr(errors):
            exit_code, output = run_cli(
                ["--no-memory", "--tui"], stdin="calculate 2 + 2\ncalculate 3 + 3\nexit\n"
            )
        self.assertEqual(exit_code, 0)
        self.assertIn("full-screen interface is not available", errors.getvalue())
        self.assertIn("jarvis> 3 + 3 = 6", output)

    def test_opens_the_interface_in_a_terminal(self):
        with (
            mock.patch("jarvis.cli._piped_lines", return_value=[]),
            mock.patch("jarvis.tui.unavailable_reason", return_value=None),
            mock.patch("jarvis.tui.run", return_value=0) as run,
        ):
            exit_code, output = run_cli(
                ["--no-memory", "--tui", "--web-search", "off", "--speak"], stdin=""
            )
        self.assertEqual((exit_code, output.strip()), (0, "jarvis> Goodbye."))
        (memory,), options = run.call_args
        self.assertIsNone(memory.path)
        self.assertEqual(options["web_search"], "off")
        self.assertTrue(options["speak"])

    def test_help_mentions_the_interface(self):
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit):
            main(["--help"])
        self.assertIn("--tui", output.getvalue())


_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()][0-9A-Za-z]|.)")


@unittest.skipUnless(os.name == "posix", "needs a POSIX pseudo-terminal")
class TerminalTests(unittest.TestCase):
    """Runs ``jarvis --tui`` in a pseudo-terminal, as a person would."""

    def setUp(self):
        try:
            import curses  # noqa: F401
            import fcntl
            import pty
            import struct
            import termios
        except ImportError as exc:  # pragma: no cover - depends on the platform
            self.skipTest(str(exc))
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 110, 0, 0))
        env = dict(os.environ, TERM="xterm-256color", PYTHONPATH=str(ROOT / "src"))
        for name in ("COLUMNS", "LINES", "NO_COLOR", "FORCE_COLOR"):
            env.pop(name, None)
        command = [sys.executable, "-m", "jarvis", "--tui", "--no-memory", "--web-search", "off"]
        self.process = subprocess.Popen(
            command, stdin=slave, stdout=slave, stderr=slave, env=env, cwd=ROOT
        )
        os.close(slave)
        self.output = bytearray()

    def tearDown(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        os.close(self.master)

    def screen_text(self):
        # Without escape sequences. curses moves the cursor over cells that
        # already show the right thing, so only look for text without spaces.
        return _ESCAPE.sub("", self.output.decode("utf-8", "replace"))

    def wait_for(self, text, timeout=20.0):
        deadline = time.monotonic() + timeout
        while text not in self.screen_text():
            left = deadline - time.monotonic()
            if left <= 0:
                self.fail(
                    f"{text!r} never appeared; the terminal showed:\n{self.screen_text()[-800:]}"
                )
            ready, _, _ = select.select([self.master], [], [], min(left, 0.2))
            if ready:
                try:
                    chunk = os.read(self.master, 65536)
                except OSError:  # the program has ended
                    chunk = b""
                if not chunk:
                    self.fail(
                        f"the program ended before {text!r} appeared:\n{self.screen_text()[-800:]}"
                    )
                self.output += chunk

    def test_a_timer_goes_off_without_a_key_press(self):
        self.wait_for("anything")
        os.write(self.master, b"set a kettle timer for 2 seconds\r")
        self.wait_for("Timer:")

    def test_asks_and_leaves_in_a_real_terminal(self):
        self.wait_for("anything")
        os.write(self.master, b"calculate 6 * 7\r")
        self.wait_for("42")
        os.write(self.master, b"exit\r")
        self.wait_for("Goodbye.")
        self.assertEqual(self.process.wait(timeout=10), 0)

    def test_bracketed_paste_spans_terminal_reads(self):
        self.wait_for("anything")
        os.write(self.master, b"\x1b[200~calculate 6 *\n")
        self.wait_for("calculate")
        os.write(self.master, b"7\x1b[201~\r")
        self.wait_for("42")
        os.write(self.master, b"exit\r")
        self.wait_for("Goodbye.")
        self.assertEqual(self.process.wait(timeout=10), 0)


if __name__ == "__main__":
    unittest.main()
