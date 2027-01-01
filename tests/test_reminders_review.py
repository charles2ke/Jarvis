"""Focused regressions for reminder review fixes."""

import os
import unittest
from datetime import datetime, timedelta
from unittest import mock

from jarvis import reminders, when
from jarvis.assistant import Assistant
from jarvis.memory import Memory


TUESDAY_MORNING = datetime(2026, 12, 29, 8, 0)


class ReminderReviewTests(unittest.TestCase):
    def setUp(self):
        patched = mock.patch.dict(os.environ)
        patched.start()
        self.addCleanup(patched.stop)
        for name in list(os.environ):
            if name.startswith("JARVIS_") and name != "JARVIS_REQUIRE_PROJECTS":
                del os.environ[name]
        self.now = TUESDAY_MORNING
        self.memory = Memory(None)
        self.jarvis = Assistant(memory=self.memory, now=lambda: self.now, web_search="off")

    def say(self, *messages):
        reply = ""
        for message in messages:
            reply = self.jarvis.respond(message)
        return reply

    def test_setting_pattern_does_not_claim_notes_or_list_items(self):
        self.say("add a note: replace the smoke alarm battery")
        self.assertNotIn("reminder", (self.memory.get("reminders") or []).__repr__())
        self.say("add a to-do: change the smoke alarm battery")
        self.assertNotIn("change the smoke alarm battery", (self.memory.get("reminders") or []).__repr__())
        self.say("add an egg timer to my shopping list")
        self.assertIsNone(self.memory.get("reminders"))

    def test_numeric_selection_honors_requested_kind(self):
        self.say("set a pasta timer for 5 minutes")
        self.say("cancel alarm 1")
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "timer")

    def test_numeric_selection_preserves_global_numbering_across_kinds(self):
        self.say("set a pasta timer for 5 minutes")
        self.say("set an alarm at 7am")
        self.say("set an alarm at 8am")
        self.say("cancel alarm 2")
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 2)
        self.assertEqual(datetime.fromisoformat(entries[1]["due"]).hour, 8)

    def test_bulk_clock_label_cancels_only_matching_alarms(self):
        self.say("set an alarm at 7am")
        self.say("set an alarm at 7:30am")
        self.say("set an alarm at 8am")
        reply = self.say("cancel all 7am alarms")
        self.assertIn("Cancelled:", reply)
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(datetime.fromisoformat(entry["due"]).hour != 7
                            or datetime.fromisoformat(entry["due"]).minute != 0
                            for entry in entries))

    def test_cancel_clock_does_not_reverse_hour_and_minute(self):
        self.say("set an alarm at 02:01")
        reply = self.say("cancel my 01:02 alarm")
        self.assertNotIn("Cancelled:", reply)
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["due"][11:16], "02:01")

    def test_cancel_clock_with_label_does_not_reverse_hour_and_minute(self):
        self.say("set an alarm called tea at 02:01")
        self.say("set an alarm called tea at 01:02")
        reply = self.say("cancel my tea 01:02 alarm")
        self.assertIn("Cancelled:", reply)
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["due"][11:16], "02:01")

    def test_exact_clock_like_label_takes_precedence_over_due_time(self):
        self.say("set an alarm called 7am at 8pm")
        self.say("set an alarm at 7am")
        self.say("cancel my 7am alarm")
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["due"][11:16], "07:00")

    def test_bulk_text_label_cancels_only_matching_timers(self):
        self.say("set a 5 minute tea timer")
        self.say("set a 10 minute coffee timer")
        reply = self.say("cancel all tea timers")
        self.assertIn("Cancelled:", reply)
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["text"], "coffee")

    def test_snooze_ambiguous_clock_is_clarified(self):
        self.say("set an alarm at 9am")
        self.now += timedelta(hours=1)
        self.assertTrue(self.jarvis.due_notices())
        reply = self.say("snooze for 7")
        self.assertIn("morning or in the evening", reply)
        self.say("7pm")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["kind"], "alarm")
        self.assertEqual(entry["due"][11:16], "19:00")

    def test_dismiss_fired_alarm_preserves_repeat_and_consumes_notice(self):
        for action in ("stop", "dismiss", "turn  off"):
            with self.subTest(action=action):
                now = [TUESDAY_MORNING]
                memory = Memory(None)
                jarvis = Assistant(memory=memory, now=lambda: now[0], web_search="off")
                jarvis.respond("set an alarm every day at 9am")
                now[0] += timedelta(hours=1)
                self.assertTrue(jarvis.due_notices())
                before = memory.get("reminders")
                self.assertIn("Dismissed: Alarm", jarvis.respond(f"{action} the alarm"))
                self.assertEqual(memory.get("reminders"), before)
                self.assertIn("nothing to snooze", jarvis.respond("snooze"))

    def test_stop_fired_timer_preserves_other_running_timer(self):
        self.say("set a tea timer for 1 minute", "set an egg timer for 5 minutes")
        self.now += timedelta(minutes=1)
        self.assertEqual(self.jarvis.due_notices(), ["Timer: tea."])
        self.assertIn("Dismissed: Timer: tea", self.say("stop the timer"))
        self.assertEqual([entry["text"] for entry in self.memory.get("reminders")], ["egg"])

    def test_dismiss_older_kind_preserves_latest_for_snooze(self):
        self.say("set a tea timer for 1 minute", "set an alarm at 8:02am")
        self.now += timedelta(minutes=1)
        self.assertEqual(self.jarvis.due_notices(), ["Timer: tea."])
        self.now += timedelta(minutes=1)
        self.assertTrue(self.jarvis.due_notices())
        self.assertIn("Dismissed: Timer: tea", self.say("stop the timer"))
        self.assertIn("Alarm", self.say("snooze for 5 minutes"))
        self.assertIn("nothing to snooze", self.say("snooze"))

    def test_firing_multiple_kinds_keeps_each_dismissible(self):
        self.say("set a tea timer for 1 minute", "set an alarm at 8:01am")
        self.now += timedelta(minutes=1)
        self.assertEqual(len(self.jarvis.due_notices()), 2)
        self.assertIn("Dismissed: Timer: tea", self.say("dismiss the timer"))
        self.assertIn("Dismissed: Alarm", self.say("dismiss the alarm"))
        self.assertIn("nothing to snooze", self.say("snooze"))

    def test_snooze_consumes_only_its_notice(self):
        self.say("set a tea timer for 1 minute", "set an alarm at 8:02am")
        self.now += timedelta(minutes=1)
        self.jarvis.due_notices()
        self.now += timedelta(minutes=1)
        self.jarvis.due_notices()
        self.assertIn("Alarm", self.say("snooze"))
        self.assertIn("Dismissed: Timer: tea", self.say("stop the timer"))
        self.assertIn("Cancelled:", self.say("stop the alarm"))

    def test_new_same_kind_schedule_invalidates_only_dismissal_notice(self):
        self.say("set a tea timer for 1 minute")
        self.now += timedelta(minutes=1)
        self.jarvis.due_notices()
        self.say("set an alarm at 9am")
        self.say("set an egg timer for 5 minutes")
        self.assertIn("Cancelled:", self.say("stop the timer"))
        self.assertIn("Timer 'tea'", self.say("snooze"))

    def test_snooze_clarification_does_not_consume_newer_same_kind_notice(self):
        self.say("set a tea timer for 1 minute", "set an egg timer for 2 minutes")
        self.now += timedelta(minutes=1)
        self.jarvis.due_notices()
        self.assertIn("morning or in the evening", self.say("snooze until 7"))
        self.now += timedelta(minutes=1)
        self.jarvis.due_notices()
        self.assertIn("Timer 'tea'", self.say("evening"))
        self.assertIn("Dismissed: Timer: egg", self.say("stop the timer"))
        self.assertIn("nothing to snooze", self.say("snooze"))

    def test_new_schedule_preserves_other_kind_notice(self):
        self.say("set a tea timer for 1 minute", "set an alarm at 8:02am")
        self.now += timedelta(minutes=1)
        self.jarvis.due_notices()
        self.now += timedelta(minutes=1)
        self.jarvis.due_notices()
        self.say("set an egg timer for 5 minutes")
        self.assertIn("Dismissed: Alarm", self.say("stop the alarm"))
        self.assertIn("Cancelled:", self.say("stop the timer"))

    def test_polite_suffix_may_be_a_real_cancellation_label(self):
        self.say("set a tea timer for 1 minute", "set a please timer for 5 minutes")
        self.now += timedelta(minutes=1)
        self.jarvis.due_notices()
        self.assertIn("Cancelled:", self.say("stop the timer please"))
        self.assertIsNone(self.memory.get("reminders"))
        self.assertIn("Dismissed: Timer: tea", self.say("stop the timer"))

    def test_explicit_and_unmatched_cancellations_remain_cancellations(self):
        for command in ("cancel the timer", "stop the egg timer", "stop all timers", "stop timers"):
            with self.subTest(command=command):
                now = [TUESDAY_MORNING]
                memory = Memory(None)
                jarvis = Assistant(memory=memory, now=lambda: now[0], web_search="off")
                jarvis.respond("set a tea timer for 1 minute")
                jarvis.respond("set an egg timer for 5 minutes")
                now[0] += timedelta(minutes=1)
                self.assertEqual(jarvis.due_notices(), ["Timer: tea."])
                self.assertIn("Cancelled:", jarvis.respond(command))
                self.assertIsNone(memory.get("reminders"))
        self.say("set a tea timer for 1 minute", "set an alarm at 9am")
        self.now += timedelta(minutes=1)
        self.assertTrue(self.jarvis.due_notices())
        self.assertIn("Cancelled:", self.say("stop the alarm"))

    def test_snooze_until_clock_is_not_passed_with_until_prefix(self):
        self.say("set an alarm at 9am")
        self.now += timedelta(hours=1)
        self.assertTrue(self.jarvis.due_notices())
        reply = self.say("snooze until 7pm")
        self.assertIn("Alarm", reply)
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["due"][11:16], "19:00")

    def test_snooze_clarification_keeps_original_fired_entry(self):
        for answer in ("evening", "7pm", "in 10 minutes"):
            with self.subTest(answer=answer):
                memory = Memory(None)
                jarvis = Assistant(memory=memory, now=lambda: self.now, web_search="off")
                jarvis.respond("set a tea timer for 1 minute")
                jarvis.respond("set an egg timer for 2 minutes")
                self.now += timedelta(minutes=1)
                self.assertEqual(jarvis.due_notices(), ["Timer: tea."])
                self.assertIn("morning or in the evening", jarvis.respond("snooze until 7"))
                self.now += timedelta(minutes=1)
                self.assertEqual(jarvis.due_notices(), ["Timer: egg."])
                self.assertIn("Timer 'tea'", jarvis.respond(answer))
                self.assertIn("Timer 'egg'", jarvis.respond("snooze for 5 minutes"))
                self.assertEqual(
                    {entry["text"] for entry in memory.get("reminders")}, {"tea", "egg"}
                )

    def test_snooze_clarification_preserves_tomorrow(self):
        for answer, hour in (("morning", 7), ("evening", 19)):
            with self.subTest(answer=answer):
                memory = Memory(None)
                jarvis = Assistant(memory=memory, now=lambda: self.now, web_search="off")
                jarvis.respond("set a tea timer for 1 minute")
                self.now += timedelta(minutes=1)
                jarvis.due_notices()
                self.assertIn("morning or in the evening", jarvis.respond("snooze until 7 tomorrow"))
                jarvis.respond(answer)
                due = datetime.fromisoformat(memory.get("reminders")[0]["due"])
                self.assertEqual(due.date(), (self.now + timedelta(days=1)).date())
                self.assertEqual(due.hour, hour)

    def test_cancelling_one_duplicate_removes_one_occurrence(self):
        self.say("set an alarm at 7am", "set an alarm at 7am")
        self.say("cancel alarm 1")
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)

    def test_identical_entries_keep_distinct_prompt_positions(self):
        self.say("set an alarm at 7am", "set an alarm at 7am")
        self.say("cancel my alarm")
        self.say("2")
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)

    def test_cancel_followup_rejects_unoffered_choice_and_keeps_question(self):
        self.say("set an alarm at 7am")
        self.say("set an alarm at 8am")
        self.say("set a pasta timer for 5 minutes")
        reply = self.say("cancel my alarm")
        self.assertIn("Which one should I cancel?", reply)
        reply = self.say("1")
        self.assertIn("Please choose one:", reply)
        self.assertEqual(len(self.memory.get("reminders")), 3)
        reply = self.say("2")
        self.assertIn("Cancelled:", reply)
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(entry["kind"] == "alarm" or entry["text"] == "pasta"
                            for entry in entries))

    def test_firing_tea_keeps_egg_at_its_snapshot_position(self):
        self.say("set a tea timer for 3 minutes")
        self.say("set an egg timer for 5 minutes")
        self.say("set a pasta timer for 7 minutes")
        reply = self.say("cancel my timer")
        self.assertIn("Which one should I cancel?", reply)
        self.now += timedelta(minutes=3)
        self.assertEqual(self.jarvis.due_notices(), ["Timer: tea."])
        reply = self.say("2")
        self.assertIn("Cancelled: Timer: egg", reply)
        entries = self.memory.get("reminders")
        self.assertEqual([entry["text"] for entry in entries], ["pasta"])

    def test_direct_numeric_cancel_keeps_list_identity_after_delivery(self):
        self.say("set a tea timer for 3 minutes")
        self.say("set an egg timer for 5 minutes")
        self.say("set a pasta timer for 7 minutes")
        listed = self.say("list timers")
        self.assertIn("2. Timer: egg", listed)

        self.now += timedelta(minutes=3)
        self.assertEqual(self.jarvis.due_reminders(), ["Timer: tea."])
        reply = self.say("cancel timer 2")

        self.assertIn("Cancelled: Timer: egg", reply)
        entries = self.memory.get("reminders")
        self.assertEqual([entry["text"] for entry in entries], ["pasta"])

    def test_direct_numeric_cancel_does_not_use_an_unshown_number(self):
        self.say("set a tea timer for 3 minutes")
        self.say("list timers")
        self.say("set an egg timer for 5 minutes")
        self.assertNotIn("Cancelled:", self.say("cancel timer 2"))
        self.assertEqual({entry["text"] for entry in self.memory.get("reminders")}, {"tea", "egg"})

    def test_reprompt_after_tea_fires_keeps_original_choice_numbers(self):
        self.say("set a tea timer for 3 minutes")
        self.say("set an egg timer for 5 minutes")
        self.say("set a pasta timer for 7 minutes")
        self.say("cancel my timer")
        self.now += timedelta(minutes=3)
        self.assertEqual(self.jarvis.due_notices(), ["Timer: tea."])
        reply = self.say("bedtime")
        self.assertIn("2. Timer: egg", reply)
        self.assertIn("3. Timer: pasta", reply)
        self.assertNotIn("1. Timer:", reply)

    def test_end_repeat_choices_keep_their_occurrence_identity(self):
        due = datetime(2026, 12, 29, 23, 30)
        weekdays_end = when.WEEKDAYS_END
        weekly_end = when.WEEKLY_END
        shown = {"kind": "alarm", "text": "night", "due": due, "repeat": weekdays_end}
        after_midnight_occurrence = {**shown, "due": due + timedelta(days=1)}
        self.assertTrue(reminders._same_choice(after_midnight_occurrence, shown))

        shown["repeat"] = weekly_end
        following_week = {**shown, "due": due + timedelta(days=7)}
        wrong_weekday = {**shown, "due": due + timedelta(days=1)}
        self.assertTrue(reminders._same_choice(following_week, shown))
        self.assertFalse(reminders._same_choice(wrong_weekday, shown))

    def test_cancel_text_followup_rejects_bedtime_when_not_offered(self):
        self.say("set an alarm called tea at 7am")
        self.say("set an alarm called work at 8am")
        reply = self.say("cancel my alarm")
        self.assertIn("Which one should I cancel?", reply)
        entries = self.memory.get("reminders")
        entries.append({
            "kind": "alarm",
            "text": "bedtime",
            "due": "2026-12-29T22:00:00",
            "repeat": "",
        })
        self.memory.set("reminders", entries)
        reply = self.say("bedtime")
        self.assertIn("Please choose one:", reply)
        self.assertEqual(len(self.memory.get("reminders")), 3)

    def test_cancel_text_followup_accepts_bedtime_when_offered(self):
        self.say("set an alarm called tea at 7am")
        self.say("set an alarm called bedtime at 10pm")
        reply = self.say("cancel my alarm")
        self.assertIn("Which one should I cancel?", reply)
        reply = self.say("bedtime")
        self.assertIn("Cancelled:", reply)
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["text"], "tea")

    def test_snooze_preserves_alarm_kind_and_text(self):
        self.say("set an alarm called tea for 9am")
        self.now += timedelta(hours=1)
        self.assertTrue(self.jarvis.due_notices())
        self.say("snooze for 5 minutes")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["kind"], "alarm")
        self.assertEqual(entry["text"], "tea")

        self.say("set an alarm for 10am")
        self.now += timedelta(minutes=55)
        self.assertIn("Alarm:", self.jarvis.due_notices()[0])

    def test_repeating_cancel_does_not_match_another_clock_time(self):
        self.now += timedelta(minutes=59)
        self.say("set an alarm every day at 9am", "set an alarm every day at 6pm")
        self.say("cancel my alarm")
        self.now += timedelta(minutes=1)
        self.assertTrue(self.jarvis.due_notices())
        self.say("1")
        entries = self.memory.get("reminders")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["due"][11:16], "18:00")

    def test_explicit_clock_in_meridiem_followup_keeps_repetition(self):
        reply = self.say("set an alarm every weekday at 7")
        self.assertIn("morning or in the evening", reply)
        self.say("7am")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["repeat"], "weekdays")
        self.assertEqual(entry["due"][11:16], "07:00")

    def test_explicit_clock_with_minutes_keeps_repetition(self):
        reply = self.say("set an alarm every weekday at 7")
        self.assertIn("morning or in the evening", reply)
        self.say("7:30am")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["repeat"], "weekdays")
        self.assertEqual(entry["due"][11:16], "07:30")

    def test_bare_timer_amount_asks_for_a_duration_unit(self):
        for amount, minutes in (("5", 5), ("five", 5), ("13", 13), ("23", 23)):
            for follow_up in (False, True):
                with self.subTest(amount=amount, follow_up=follow_up):
                    memory = Memory(None)
                    jarvis = Assistant(memory=memory, now=lambda: self.now, web_search="off")
                    if follow_up:
                        self.assertIn("For how long?", jarvis.respond("set a timer"))
                        reply = jarvis.respond(amount)
                    else:
                        reply = jarvis.respond(f"set a timer for {amount}")
                    self.assertIn("unit", reply.lower())
                    self.assertIsNone(memory.get("reminders"))
                    jarvis.respond("minutes")
                    entry = memory.get("reminders")[0]
                    self.assertEqual(entry["kind"], "timer")
                    due = self.now + timedelta(minutes=minutes)
                    self.assertEqual(entry["due"], due.isoformat())

    def test_alarm_label_clock_joins_body_date(self):
        self.say("set a 7am work alarm for tomorrow")
        entry = self.memory.get("reminders")[0]
        self.assertEqual(entry["text"], "work")
        self.assertEqual(entry["due"], "2026-12-30T07:00:00")

    def test_alarm_label_and_body_conflicting_times_are_not_silently_dropped(self):
        reply = self.say("set a 7am work alarm for 8pm tomorrow")
        self.assertIn("one reminder time at a time", reply)
        self.assertIsNone(self.memory.get("reminders"))

    def test_clock_clarification_replaces_complete_clock_expression(self):
        examples = (
            ("set an alarm every weekday at 7.30", "7:30am", "07:30", "weekdays"),
            ("set an alarm half past 7 tomorrow", "7:30pm", "19:30", ""),
            ("set an alarm at 8 o'clock", "8am", "08:00", ""),
        )
        for command, answer, clock, repeat in examples:
            with self.subTest(command=command):
                memory = Memory(None)
                jarvis = Assistant(memory=memory, now=lambda: self.now, web_search="off")
                self.assertIn("morning or in the evening", jarvis.respond(command))
                jarvis.respond(answer)
                entry = memory.get("reminders")[0]
                self.assertEqual(entry["due"][11:16], clock)
                self.assertEqual(entry["repeat"], repeat)
                if "tomorrow" in command:
                    self.assertEqual(entry["due"][:10], "2026-12-30")

    def test_clock_replacement_matches_smart_apostrophe_supported_by_parser(self):
        expression = "8 o’clock tomorrow"
        with self.assertRaises(when.Ambiguous):
            when.parse(expression, self.now)
        self.assertEqual(
            reminders._replace_clock(expression, "8:30am", self.now),
            "8:30am tomorrow",
        )
        self.assertIsNone(when.parse("8amish tomorrow", self.now))
        self.assertEqual(reminders._replace_clock("8amish tomorrow", "8:30am", self.now), "")

    def test_reminder_text_followup_rejects_overlength_text(self):
        self.say("set a reminder for 10 minutes")
        reply = self.say("call " + ("mum " * 50))
        self.assertIn("more than 200 characters", reply)
        self.assertIsNone(self.memory.get("reminders"))

    def test_explicit_clock_in_meridiem_followup_keeps_date(self):
        reply = self.say("set an alarm for 8 tomorrow")
        self.assertIn("morning or in the evening", reply)
        self.say("8:45pm")
        entry = self.memory.get("reminders")[0]
        self.assertFalse(entry["repeat"])
        self.assertEqual(entry["due"][:10], "2026-12-30")
        self.assertEqual(entry["due"][11:16], "20:45")


if __name__ == "__main__":
    unittest.main()
