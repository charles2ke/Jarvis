"""Reminders, lists, follow-up questions, routing, places, contacts and briefings."""

import json
import os
import subprocess
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from project_support import fake_project

from jarvis import alerts, briefing, listen, notifications, signalmessenger, translate, when
from jarvis.assistant import Assistant
from jarvis.memory import Memory
from jarvis.skills import CRISIS_RESPONSE, FALLBACK_RESPONSE
from jarvis.ticker import Ticker

TUESDAY = datetime(2026, 12, 29, 15, 0)
EVERYDAY = (
    "never-mind", "why", "correct-route", "briefing", "reminders", "contacts", "checklists",
    "calendar", "home-location", "home-assistant", "listen", "translate-phrase", "weather-forecast",
)


class EverydayTestCase(unittest.TestCase):
    def setUp(self):
        patched = mock.patch.dict(os.environ)
        patched.start()
        self.addCleanup(patched.stop)
        for name in list(os.environ):
            if name.startswith("JARVIS_") and name != "JARVIS_REQUIRE_PROJECTS":
                del os.environ[name]
        self.now = TUESDAY
        self.memory = Memory(None)
        self.jarvis = self.start(self.memory)

    def start(self, memory, **options):
        options.setdefault("web_search", "off")
        return Assistant(memory=memory, now=lambda: self.now, **options)

    def say(self, *messages):
        for message in messages:
            reply = self.jarvis.respond(message)
        return reply

    def later(self, **span):
        self.now += timedelta(**span)
        return self.jarvis.due_notices()


class WhenTests(unittest.TestCase):
    def test_times(self):
        cases = {
            "in 20 minutes": TUESDAY + timedelta(minutes=20),
            "in an hour and a half": TUESDAY + timedelta(minutes=90),
            "7am": datetime(2026, 12, 30, 7),
            "at 5:15pm": datetime(2026, 12, 29, 17, 15),
            "tomorrow at noon": datetime(2026, 12, 30, 12),
            "on friday at 15:00": datetime(2027, 1, 1, 15),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(when.parse(text, TUESDAY).at, expected)

    def test_a_time_in_two_parts(self):
        cases = {
            "tomorrow to call mum at 5pm": ("to call mum", datetime(2026, 12, 30, 17), ""),
            "at 5pm to call bob tomorrow": ("to call bob", datetime(2026, 12, 30, 17), ""),
            "every day to take my pills at 8am": ("to take my pills", datetime(2026, 12, 30, 8), "daily"),
            "every monday to put the bins out at 7pm": ("to put the bins out", datetime(2027, 1, 4, 19), "weekly"),
            "on friday to pay the rent at 9am": ("to pay the rent", datetime(2027, 1, 1, 9), ""),
            "to call mum on friday 1 january at 5pm": ("to call mum", datetime(2027, 1, 1, 17), ""),
            "to call mum 2 january at 5pm": ("to call mum", datetime(2027, 1, 2, 17), ""),
            "every monday at 9am to submit the report on friday": (
                "to submit the report on friday", datetime(2027, 1, 4, 9), "weekly"),
            "every friday to order pizza for saturday": ("to order pizza for saturday", datetime(2027, 1, 1, 9), "weekly"),
            "at 8pm to lay out clothes for tomorrow": ("to lay out clothes for tomorrow", datetime(2026, 12, 29, 20), ""),
            "on friday to email bob about 5 january": ("to email bob about 5 january", datetime(2027, 1, 1, 9), ""),
            "on monday to pay the bill due 6 january": ("to pay the bill due 6 january", datetime(2027, 1, 4, 9), ""),
            "in 5 minutes to call mum at 5pm": ("to call mum at 5pm", TUESDAY + timedelta(minutes=5), ""),
        }
        for text, (task, at, repeat) in cases.items():
            with self.subTest(text=text):
                found, moment = when.split(text, TUESDAY)
                self.assertEqual((found, when.parse(moment, TUESDAY)), (task, when.When(at, repeat)))

    def test_a_date_that_contradicts_itself(self):
        with self.assertRaisesRegex(when.WhenError, "not a Saturday"):
            when.parse("saturday 1 january 2027 at 5pm", TUESDAY)

    def test_unclear_and_impossible_times(self):
        with self.assertRaises(when.Ambiguous):
            when.parse("7", TUESDAY)
        for text in ("25:00", "13pm"):
            with self.subTest(text=text), self.assertRaises(when.WhenError):
                when.parse(text, TUESDAY)
        self.assertIsNone(when.parse("bananas", TUESDAY))


class RoutingTests(EverydayTestCase):
    def test_every_example_reaches_its_own_skill(self):
        for skill in self.jarvis.registry:
            for example in skill.examples:
                with self.subTest(skill=skill.name, example=example):
                    self.assertEqual(self.jarvis._resolve(example)[0].name, skill.name)

    def test_established_messages_keep_their_skill(self):
        cases = {
            "hello, I want to die": "crisis-support",
            "remind me that I want to kill myself": "crisis-support",
            "signal +15551234567: remind me to add milk to my to-do list": "signal-message",
            "signal +15551234567: why": "signal-message",
            "remember to buy milk": "add-note",
            "what's today?": "date",
            "add eggs to my grocery list": "grocery-list",
            "add the menu to my grocery list": "grocery-list",
            "cross milk off my grocery list": "grocery-list",
            "translate AUG GCC to protein": "science-solver",
            "weather in Paris": "weather",
            "text the police in France": "emergency-text",
            "calculate 21 * 2": "calculator",
            "set your voice to Daniel": "set-voice",
            "write a poem on my to-do list": "poetry",
            "write a haiku about my to do list": "poetry",
            "create a reminder poem": "poetry",
            "remember my city is paris": "add-note",
        }
        for text, skill in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.jarvis._resolve(text)[0].name, skill)

    def test_questions_are_not_taken_for_everyday_requests(self):
        for text in (
            "why is the sky blue?",
            "remind me who wrote Hamlet",
            "signal processing: what is it",
            "turn off suggestions",
            "what is the A list?",
            "set the table",
        ):
            with self.subTest(text=text):
                found = self.jarvis._resolve(text)
                self.assertNotIn(found and found[0].name, (*EVERYDAY, "signal-message"))

    def test_facts_and_terms_reach_the_skill_they_did_before(self):
        self.assertIn("Paris", self.say("remind me of the capital of france"))
        self.assertIn("'atlas' skill", self.say("why"))
        for text in ("signal to noise ratio: what is it?", "signal detection theory: explain"):
            with self.subTest(text=text):
                self.assertNotIn("no contact", self.say(text))
        self.assertIn("no contact called 'mom'", self.say("signal mom: I feel anxious"))

    def test_a_crisis_is_never_filed_away(self):
        for text in (
            "remind me to kill myself tomorrow",
            "add kill myself to my to-do list",
            "no, I meant I want to die",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.say(text), CRISIS_RESPONSE)
        self.assertIsNone(self.memory.get("reminders"))
        self.assertIsNone(self.memory.get("checklists"))

    def test_help_covers_every_new_skill(self):
        topics = {
            "timers": "reminders", "alarm": "reminders", "to-do": "checklists",
            "calendar": "calendar", "briefing": "briefing", "translation": "translate-phrase",
            "contact": "contacts", "location": "home-location", "smart-home": "home-assistant",
            "voice input": "listen", "forecast": "weather-forecast", "routing": "why",
            "follow-up": "never-mind",
        }
        for topic, skill in topics.items():
            with self.subTest(topic=topic):
                self.assertIn(skill, self.say(f"help {topic}"))


class FollowUpTests(EverydayTestCase):
    def test_a_missing_time_is_asked_for(self):
        self.assertEqual(self.say("set an alarm"), "For when?")
        self.assertIn("today at 15:05", self.say("in five minutes"))

    def test_an_unclear_time_is_asked_about(self):
        self.assertIn("morning or in the evening", self.say("remind me to call one shop at 5"))
        self.assertIn("today at 17:00: call one shop", self.say("in the evening"))

    def test_never_mind_cancels(self):
        self.assertEqual(self.say("set an alarm", "never mind"), "Okay, never mind.")
        self.assertIn("Nothing is waiting", self.say("never mind"))
        self.assertIsNone(self.memory.get("reminders"))

    def test_another_request_is_answered_and_the_question_dropped(self):
        reply = self.say("set an alarm", "calculate 2 + 2")
        self.assertIn("2 + 2 = 4", reply)
        self.assertIn("dropped my question: For when?", reply)
        self.assertEqual(self.say("7am"), FALLBACK_RESPONSE)

    def test_a_question_times_out(self):
        self.say("set an alarm")
        self.now += timedelta(minutes=6)
        self.assertEqual(self.say("7am"), FALLBACK_RESPONSE)

    def test_a_mention_of_time_is_not_an_answer(self):
        for question in ("set an alarm", "schedule a briefing"):
            for message, expected in (
                ("signal +15551234567: I see him every month", "I see him every month"),
                ("signal +15551234567: 7am", "Signal message for"),
                ("how many babies are born every hour?", FALLBACK_RESPONSE),
                ("what happens every year", FALLBACK_RESPONSE),
            ):
                with self.subTest(question=question, message=message):
                    self.assertIn(expected, self.say(question, message))
        self.assertIn("I can only repeat", self.say("set an alarm", "every hour"))
        self.assertEqual(self.say("no"), "Okay, never mind.")

    def test_a_crisis_ends_the_question(self):
        self.assertEqual(self.say("set a reminder", "I want to die"), CRISIS_RESPONSE)
        self.assertEqual(self.say("7am"), FALLBACK_RESPONSE)

    def test_asking_the_same_again_adds_no_note(self):
        self.assertNotIn("dropped", self.say("what's on today?", "am I free tomorrow?"))


class WhyTests(EverydayTestCase):
    def test_nothing_asked_yet(self):
        self.assertIn("not asked me anything", self.say("why"))

    def test_names_the_skill_and_the_others(self):
        reply = self.say("what is the capital of France?", "why did you answer that?")
        self.assertIn("'atlas' skill", reply)
        self.assertIn("capital of France", reply)
        self.assertIn("encyclopedia", reply)
        self.assertEqual(reply, self.say("why"))

    def test_follow_ups_and_fallbacks(self):
        self.assertIn("answer to my question 'For when?'", self.say("set an alarm", "7am", "why"))
        self.assertIn("No skill answered", self.say("flibbertigibbet", "why"))

    def test_correcting_with_a_new_message_or_a_skill(self):
        self.assertIn("2 + 2 = 4", self.say("hello", "no, I meant calculate 2 + 2"))
        first = self.say("what is the capital of France?")
        second = self.say("no, I meant encyclopedia")
        self.assertNotEqual(first, second)
        self.assertIn("'encyclopedia' skill", self.say("why"))

    def test_a_skill_that_does_not_fit_explains_itself(self):
        self.assertIn("cannot read 'hello'", self.say("hello", "no, I meant unit-conversion"))
        self.assertIn("It is 15:00", self.say("hello", "no, I meant time"))

    def test_crisis_and_signal_messages_are_not_rerouted(self):
        self.assertEqual(
            self.say("hello, I want to die", "no, I meant greeting"), CRISIS_RESPONSE
        )
        reply = self.say("signal +15551234567: hello", "no, I meant greeting")
        self.assertNotIn("Hello. I am Jarvis", reply)

    def test_polite_correction_preserves_original_signal_message_route(self):
        corrections = (
            "no, I meant signal +15551234567: one times two",
            "please no, I meant signal +15551234567: one times two",
            "I meant signal +15551234567: one times two",
            "please, I meant signal +15551234567: one times two",
        )
        for correction in corrections:
            with self.subTest(correction=correction), mock.patch.object(
                signalmessenger, "send", return_value="Sent the Signal message."
            ) as sent:
                self.say("what is 2 + 2?")
                reply = self.say(correction)
                self.assertEqual(reply, "Sent the Signal message.")
                sent.assert_called_once()
                recipient, text = sent.call_args.args[:2]
                self.assertEqual(recipient.value, "+15551234567")
                self.assertEqual(text, "one times two")


class ReminderTests(EverydayTestCase):
    def test_fires_once_when_due(self):
        self.say("remind me to email one person about 3 times 2 in 20 minutes")
        self.assertEqual(self.later(minutes=19), [])
        self.assertEqual(self.later(minutes=1), ["Reminder: email one person about 3 times 2."])
        self.assertEqual(self.later(minutes=1), [])

    def test_timers_list_and_cancel(self):
        self.say("set a pasta timer for 9 minutes", "set a 20 minute timer")
        self.assertIn("Timer: pasta — 9 minutes left", self.say("how long is left on my timer?"))
        self.assertIn("Cancelled: Timer: pasta", self.say("cancel the pasta timer"))
        self.assertEqual(self.later(minutes=20), ["Timer: time is up."])

    def test_choosing_which_to_cancel(self):
        self.say("set a tea timer for 3 minutes", "set an egg timer for 5 minutes")
        self.assertIn("Which one", self.say("cancel my timer"))
        self.assertIn("egg", self.say("2"))
        self.assertEqual(len(self.memory.get("reminders")), 1)

    def test_the_number_means_the_one_that_was_shown(self):
        for minutes, name in ((5, "ann"), (30, "bob"), (60, "cat")):
            self.say(f"remind me to call {name} in {minutes} minutes")
        self.say("cancel my reminder")
        self.now += timedelta(minutes=5) - timedelta(seconds=30)
        self.say("cancel my reminder")
        self.assertEqual(self.later(seconds=30), ["Reminder: call ann."])
        self.assertIn("call bob", self.say("2"))
        self.say("remind me to call dan in 1 minute", "cancel my reminder")
        self.later(minutes=1)
        self.assertIn("just gone off", self.say("1"))
        self.assertEqual(len(self.memory.get("reminders")), 1)

    def test_a_repeating_alarm_that_went_off_can_still_be_cancelled(self):
        self.say("set an alarm every day at 3:02pm", "set an alarm for 6pm", "cancel my alarm")
        self.assertEqual(len(self.later(minutes=3)), 1)
        self.assertIn("15:02", self.say("1"))
        self.assertEqual(len(self.memory.get("reminders")), 1)

    def test_remind_me_of_something_without_a_time(self):
        self.assertEqual(self.say("remind me of my appointment"), "For when?")
        self.assertIn("my appointment", self.say("tomorrow at 9am"))

    def test_an_endless_answer(self):
        self.assertTrue(self.say("set an alarm", "every month " * 3000))

    def test_an_alarm_for_a_day_and_an_hour(self):
        self.assertIn("morning or in the evening", self.say("set an alarm for 8 tomorrow"))
        self.assertIn("Alarm set for tomorrow at 08:00", self.say("morning"))
        self.assertIn("morning or in the evening", self.say("set an alarm tomorrow for 8"))
        self.assertIn("Alarm set for tomorrow at 07:00", self.say("set a 7am alarm for tomorrow"))
        self.assertIn("Alarm 'tea' set for", self.say("set an alarm called tea for tomorrow at 7am"))

    def test_nothing_is_lost_when_saving_or_the_briefing_fails(self):
        self.say("schedule a briefing every day at 3:30pm", "remind me to eat at 3:30pm")
        self.now += timedelta(minutes=30)
        with mock.patch.object(self.memory, "_save", side_effect=OSError(28, "No space left")):
            told = self.jarvis.due_notices()
            self.assertEqual(told[0], "Reminder: eat.")
            self.assertIn("No space left", told[1])
            with mock.patch.object(briefing, "compose", side_effect=RuntimeError("oops")):
                self.assertIn("could not prepare it (oops)", self.jarvis.due_notices()[0])
            self.assertEqual(self.jarvis.due_notices(), [])

    def test_odd_numbers_do_not_crash(self):
        self.say("set a tea timer for 3 minutes")
        for text in ("cancel reminder ²", "²-day forecast for Paris", "99999999999 day forecast for Paris",
                     "remind me to eat in 99999999999999 days", "set an alarm for 99:99"):
            with self.subTest(text=text):
                self.assertTrue(self.say(text))

    def test_repeats_move_on(self):
        self.say("remind me to take the bins out every monday at 7pm")
        self.now = datetime(2027, 1, 4, 19, 0)
        self.assertEqual(self.jarvis.due_notices(), ["Reminder: take the bins out."])
        self.assertIn("11 January 2027", self.say("show my reminders"))

    def test_snooze(self):
        self.say("set an alarm for 4pm")
        self.assertEqual(len(self.later(hours=1)), 1)
        self.say("snooze for 5 minutes")
        self.assertEqual(self.later(minutes=4), [])
        self.assertEqual(len(self.later(minutes=1)), 1)

    def test_missed_while_closed_is_told_on_the_next_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            self.start(Memory(path)).respond("remind me to call Mum in 20 minutes")
            self.now += timedelta(hours=3)
            notices = self.start(Memory(path)).due_notices()
            self.assertIn("call Mum", notices[0])
            self.assertIn("It was due today at 15:20", notices[0])
            self.assertNotIn("reminders", json.loads(path.read_text()))

    def test_without_memory_nothing_is_saved_and_that_is_said(self):
        self.assertIn("saves nothing", self.say("set a timer for 5 minutes"))

    def test_damaged_entries_are_skipped(self):
        self.memory.set("reminders", [None, {"due": "soon", "kind": "alarm"}, {"kind": "alarm"}])
        self.assertEqual(self.jarvis.due_notices(), [])

    def test_nothing_fires_while_a_reply_is_prepared(self):
        self.say("set a timer for 1 minute")
        self.now += timedelta(minutes=1)
        found = []
        with self.jarvis._lock:
            thread = threading.Thread(target=lambda: found.append(self.jarvis.due_notices()))
            thread.start()
            thread.join(5)
        self.assertEqual(found, [[]])
        self.assertEqual(len(self.jarvis.due_notices()), 1)

    def test_ticker_shows_what_is_due(self):
        shown, done = [], threading.Event()
        self.say("set a timer for 1 minute")
        self.now += timedelta(minutes=1)
        with Ticker(self.jarvis.due_notices, lambda t: (shown.append(t), done.set()), 0.01):
            self.assertTrue(done.wait(5))
        self.assertEqual(shown, ["Timer: time is up."])


class NotificationTests(EverydayTestCase):
    def test_off_by_default(self):
        runner = mock.Mock()
        self.assertFalse(notifications.send("Title", "text", {}, runner))
        runner.assert_not_called()

    def test_runs_the_program_without_a_shell(self):
        runner = mock.Mock()
        environ = {"JARVIS_NOTIFICATIONS_ENABLED": "1", "JARVIS_NOTIFY_COMMAND": "my-notify -x"}
        self.assertTrue(notifications.send("Title", "$(rm) `x`", environ, runner))
        self.assertEqual(runner.call_args[0][0], ["my-notify", "-x", "Title", "$(rm) `x`"])
        self.assertNotIn("shell", runner.call_args[1])

    def test_windows_quoted_command_preserves_arguments(self):
        argv = [r"C:\Program Files\notify.exe", "--option", r"C:\folder with spaces\\", 'a"b', ""]
        command = subprocess.list2cmdline(argv)
        self.assertEqual(notifications.split_command(command, True), argv)
        with mock.patch.object(notifications, "os", SimpleNamespace(name="nt")):
            self.assertEqual(
                notifications.build_command("Title", "Text", {"JARVIS_NOTIFY_COMMAND": command}),
                [*argv, "Title", "Text"],
            )
        with self.assertRaises(ValueError):
            notifications.split_command('"unterminated', True)

    def test_a_failure_is_said_once_and_loses_no_reminder(self):
        os.environ["JARVIS_NOTIFICATIONS_ENABLED"] = "1"
        os.environ["JARVIS_NOTIFY_COMMAND"] = "/no/such/program"
        self.say("set a timer for 1 minute", "set a timer for 2 minutes")
        first = self.later(minutes=1)
        self.assertEqual(first[0], "Timer: time is up.")
        self.assertIn("could not show a desktop notification", first[1])
        self.assertEqual(len(self.later(minutes=1)), 1)


class ChecklistTests(EverydayTestCase):
    def test_the_shopping_list_is_the_grocery_list(self):
        self.say("put milk on the shopping list", "add eggs to my grocery list")
        self.assertIn("Ticked off milk", self.say("tick off milk"))
        reply = self.say("show my shopping list")
        self.assertIn("1. [x] milk", reply)
        self.assertIn("2. [ ] eggs", reply)
        self.say("clear the ticked items")
        self.assertEqual(self.memory.get("grocery_list"), ["eggs"])

    def test_to_do_items_keep_their_words(self):
        self.say("add buy one lamp and two bulbs to my to-do list")
        self.assertIn("1. [ ] buy one lamp and two bulbs", self.say("what do I need to do?"))
        self.assertIn("0 left", self.say("tick off 1"))
        self.assertIn("1 left", self.say("untick buy one lamp"))

    def test_named_lists(self):
        self.say("add tent and stove to my camping list", "add tent to my to-do list")
        self.assertIn("Which list do you mean?", self.say("tick off tent"))
        self.assertIn("on your camping list", self.say("camping"))
        self.assertIn("- camping: 1 of 2 left", self.say("show my lists"))
        self.assertIn("gone", self.say("delete my camping list"))
        self.assertIn("You have no camping list", self.say("what's on my camping list?"))

    def test_the_list_means_the_last_one_or_is_asked_for(self):
        self.assertIn("Which list", self.say("add soap to the list"))
        self.assertIn("You have no hiking list yet", self.say("hiking"))
        self.assertIn("hiking list: soap", self.say("hiking list"))
        self.assertIn("hiking list: rope", self.say("add rope to the list"))

    def test_an_answer_that_names_no_list_makes_none(self):
        for answer in ("no", "I don't know", "yes", "calculate 2 + 2"):
            with self.subTest(answer=answer):
                self.say("add soap to the list", answer, "never mind")
                self.assertIsNone(self.memory.get("checklists"))

    def test_a_request_about_a_list_is_not_a_list_name(self):
        for request in ("show my shopping list", "delete my work list", "clear my shopping list",
                        "show my list", "show my to-do list"):
            with self.subTest(request=request):
                self.say("add milk to my list")
                self.assertNotIn("Added", self.say(request))
                self.assertIsNone(self.memory.get("checklists"))

    def test_to_do_written_as_two_words(self):
        self.assertIn("your to-do list: soap", self.say("add soap to my to do list"))
        self.assertIn("soap", self.say("show my to do list"))
        self.assertIn("verse 3 homework", self.say("write verse 3 homework on my todo list"))

    def test_an_unknown_item(self):
        self.assertIn("could not find 'unicorn'", self.say("tick off unicorn"))


class PlaceTests(EverydayTestCase):
    def test_saved_only_on_request_and_deletable(self):
        self.assertIn("do not know where you are", self.say("where am I?"))
        self.say("set my location to Nairobi")
        self.assertEqual(self.memory.get("home_location"), "Nairobi")
        self.say("forget my location")
        self.assertIsNone(self.memory.get("home_location"))

    def test_near_me_uses_it(self):
        self.jarvis = self.start(self.memory, web_search="manual")
        self.say("set my location to Nairobi")
        for message, reader in (
            ("weather near me", "weather"),
            ("hazard alerts near me", "hazards"),
            ("weather tomorrow", "forecast"),
        ):
            with self.subTest(message=message), fake_project("5-Mins", {}), mock.patch.object(
                alerts, reader, return_value="ok"
            ) as asked:
                self.assertIn("ok", self.say(message))
                self.assertEqual(asked.call_args[0][0], "Nairobi")

    def test_forecast_days(self):
        self.jarvis = self.start(self.memory, web_search="manual")
        day = TUESDAY.date()
        cases = {
            "weather in Paris tomorrow": (1, 1),
            "5-day forecast for Paris": (0, 4),
            "weather in Paris this weekend": (4, 5),
            "will it rain in Paris on Friday?": (3, 3),
        }
        for message, (first, last) in cases.items():
            with self.subTest(message=message), fake_project("5-Mins", {}), mock.patch.object(
                alerts, "forecast", return_value="ok"
            ) as asked:
                self.say(message)
                self.assertEqual(
                    asked.call_args[0],
                    ("Paris", day + timedelta(days=first), day + timedelta(days=last)),
                )


class ContactTests(EverydayTestCase):
    def test_saved_names_with_signal_terms_preserve_the_message(self):
        for name in ("Light", "John Light", "Signal Integrity"):
            with self.subTest(name=name):
                self.say(f"add contact {name} +254712345678")
                reply = self.say(f"signal {name}: the test results are positive?")
                self.assertIn("Signal message for +254712345678", reply)
                self.assertIn("the test results are positive?", reply)
        reply = self.say("signal Light: I want to kill myself")
        self.assertNotIn("Signal message for", reply)
        self.assertIn("stay safe", reply.lower())

    def test_exact_saved_name_precedes_optional_signal_prefix(self):
        self.say("add contact Light +254712345678", "add contact To Light +15551234567")
        self.assertIn(
            "Signal message for +15551234567",
            self.say("signal To Light: hello"),
        )
        self.assertIn(
            "Signal message for +254712345678",
            self.say("signal message to Light: hello"),
        )

    def test_names_work_for_signal(self):
        self.say("add contact Mom +254712345678")
        for message in ("signal mom: remind me at 5", "text my mom on signal: remind me at 5"):
            with self.subTest(message=message):
                reply = self.say(message)
                self.assertIn("Signal message for +254712345678", reply)
                self.assertIn("remind me at 5", reply)
        self.assertIn("Mom: +254712345678", self.say("show my contacts"))
        self.say("forget contact mom")
        self.assertIn("no contact called 'mom'", self.say("signal mom: hi"))

    def test_emergency_services_and_bad_numbers_are_refused(self):
        self.say("add contact police +254712345678", "add contact Bob 0712345678")
        self.assertIsNone(self.memory.get("contacts"))


class TranslateTests(EverydayTestCase):
    def test_both_directions(self):
        self.assertIn("merci", self.say("how do you say thank you in French?"))
        self.assertIn("thank you", self.say("translate gracias to English"))
        self.assertIn("guten Morgen", self.say("translate buenos dias to German"))

    def test_unknown_phrases_are_not_guessed(self):
        self.assertIn("rather not guess", self.say("translate the report to French"))

    def test_the_table_is_complete(self):
        for english, others in translate.PHRASES:
            with self.subTest(phrase=english[0]):
                self.assertEqual(set(others), set(translate.LANGUAGES))
                self.assertTrue(all(others.values()))


class ListenTests(EverydayTestCase):
    def heard(self, text, code=0):
        return mock.Mock(return_value=mock.Mock(returncode=code, stdout=text.encode()))

    def test_off_by_default(self):
        with mock.patch("subprocess.run") as run:
            self.assertIn("Voice input is off", self.say("listen"))
        run.assert_not_called()

    def test_transcribes_with_the_users_program(self):
        environ = {"JARVIS_STT_ENABLED": "1", "JARVIS_STT_COMMAND": "hear --once"}
        runner = self.heard("[BLANK_AUDIO] what is\nthe time \x1b[0m")
        self.assertEqual(listen.transcribe(environ, runner), "what is the time")
        self.assertEqual(runner.call_args[0][0], ["hear", "--once"])
        with self.assertRaises(listen.ListenError):
            listen.transcribe(environ, self.heard("", code=2))

    def test_overlength_transcript_is_not_dispatched(self):
        environ = {"JARVIS_STT_ENABLED": "1", "JARVIS_STT_COMMAND": "hear"}
        self.assertEqual(
            listen.transcribe(environ, self.heard("x" * listen.MAX_TEXT)),
            "x" * listen.MAX_TEXT,
        )
        context = SimpleNamespace(notify=None, dispatch=mock.Mock())
        match = mock.Mock()
        reply = listen.handle(
            match, context, environ, self.heard("signal Mom: " + "x" * listen.MAX_TEXT)
        )
        self.assertIn("exceeds", reply)
        context.dispatch.assert_not_called()

    def test_windows_quoted_recognizer_path(self):
        command = r'"C:\Program Files\STT\hear.exe" --once'
        environ = {"JARVIS_STT_ENABLED": "1", "JARVIS_STT_COMMAND": command}
        runner = self.heard("hello")
        with mock.patch.object(listen, "os", SimpleNamespace(name="nt")):
            self.assertEqual(listen.transcribe(environ, runner), "hello")
        self.assertEqual(runner.call_args[0][0], [r"C:\Program Files\STT\hear.exe", "--once"])

    def test_what_is_heard_is_answered(self):
        with mock.patch.object(listen, "transcribe", return_value="calculate 2 + 2"):
            self.assertEqual(self.say("listen"), "I heard: calculate 2 + 2\n2 + 2 = 4")
        with mock.patch.object(listen, "transcribe", return_value="listen"):
            self.assertEqual(self.say("listen"), "I heard: listen")

    def test_wake_word(self):
        environ = {"JARVIS_WAKE_WORD": "hey jarvis"}
        self.assertEqual(listen.after_wake_word("Hey, Jarvis! What time is it?", environ),
                         "What time is it?")
        self.assertEqual(listen.after_wake_word("hey jarvis", environ), "")
        self.assertIsNone(listen.after_wake_word("nice weather", environ))
        self.assertEqual(listen.after_wake_word("nice weather", {}), "nice weather")


class BriefingTests(EverydayTestCase):
    def test_on_demand(self):
        self.say("add call the bank to my to-do list", "remind me to eat at 6pm")
        reply = self.say("brief me")
        self.assertIn("To do: call the bank.", reply)
        self.assertIn("18:00 Reminder: eat", reply)

    def test_never_unprompted_unless_scheduled(self):
        self.say("add call the bank to my to-do list")
        self.assertEqual(self.later(days=2), [])

    def test_scheduled_once_a_day(self):
        self.assertIn("every day at 07:30", self.say("schedule a briefing every day at 7:30"))
        self.now = datetime(2026, 12, 30, 7, 30)
        self.assertEqual(len(self.jarvis.due_notices()), 1)
        self.assertEqual(self.later(minutes=5), [])
        self.assertEqual(len(self.later(days=1)), 1)
        self.say("cancel my briefing")
        self.assertEqual(self.later(days=1), [])

    def test_a_long_missed_one_is_skipped(self):
        self.say("schedule a briefing every day at 7:30")
        self.now = datetime(2026, 12, 30, 20, 0)
        self.assertEqual(self.jarvis.due_notices(), [])

    def test_only_when_something_needs_attention(self):
        self.say("schedule a briefing every day at 7:30 only if something needs attention")
        self.now = datetime(2026, 12, 30, 7, 30)
        self.assertEqual(self.jarvis.due_notices(), [])
        self.say("add call the bank to my to-do list")
        self.assertEqual(len(self.later(days=1)), 1)

    def test_weather_and_hazards_at_the_saved_place(self):
        self.memory.set("home_location", "Nairobi")
        with mock.patch.object(alerts, "weather", return_value="Weather in Nairobi: fine"), \
                mock.patch.object(alerts, "hazards", side_effect=alerts.AlertsError("no answer")):
            reply = briefing.compose(self.memory, self.now)
            self.assertIn("Weather in Nairobi: fine", reply)
            self.assertIn("Hazards: not available (no answer)", reply)
        self.assertIn("web access is off", self.say("brief me"))


if __name__ == "__main__":
    unittest.main()
