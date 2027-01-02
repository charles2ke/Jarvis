import unittest
from datetime import datetime

from jarvis import companion, dialogue
from jarvis.assistant import Assistant
from jarvis.memory import Memory


NOW = datetime(2026, 12, 30, 10, 0)


class ListsReviewMoreTests(unittest.TestCase):
    def setUp(self):
        self.memory = Memory(None)
        self.assistant = Assistant(memory=self.memory, now=lambda: NOW)

    def test_trailing_please_preserves_verbatim_list_text(self):
        reply = self.assistant.respond(
            "add listen to one direction to my to-do list please"
        )
        self.assertIn("listen to one direction", reply)
        entries = self.memory.get("checklists")["to-do"]
        self.assertEqual(entries[0]["text"], "listen to one direction")

    def test_showing_existing_named_list_sets_it_as_active(self):
        self.assistant.respond("make a camping list")
        self.assistant.respond("add tent to my camping list")
        self.assistant.respond("add call mum to my to-do list")
        self.assertIn("camping", self.assistant.respond("make a camping list"))
        self.assistant.respond("tick off 1")
        camping = self.memory.get("checklists")["camping"]
        todo = self.memory.get("checklists")["to-do"]
        self.assertTrue(camping[0]["done"])
        self.assertFalse(todo[0]["done"])

    def test_item_choice_follow_up_rejects_unoffered_option(self):
        self.assistant.respond("add red apples, green apples and pears to my shopping list")
        reply = self.assistant.respond("tick off apples")
        self.assertIn("Which one do you mean?", reply)
        reply = self.assistant.respond("3")
        self.assertIn("Please choose one:", reply)
        ticked = companion.ticked_groceries(self.memory)
        self.assertNotIn("pears", ticked)
        reply = self.assistant.respond("2 please")
        self.assertIn("Ticked off green apples", reply)
        self.assertIn("green apples", companion.ticked_groceries(self.memory))

    def test_item_choice_invalid_number_keeps_pending_question(self):
        self.assistant.respond("add red apples, green apples and pears to my shopping list")
        self.assistant.respond("tick off apples")
        self.assistant.respond("9")
        reply = self.assistant.respond("1")
        self.assertIn("Ticked off red apples", reply)

    def test_multi_item_edit_keeps_items_before_and_after_clarification(self):
        self.assistant.respond("add red apples, green apples, pears and milk to my shopping list")

        self.assistant.respond("tick off pears, apples and milk")
        reply = self.assistant.respond("2")

        self.assertIn("Ticked off pears, green apples, milk", reply)
        self.assertEqual(
            set(companion.ticked_groceries(self.memory)),
            {"pears", "green apples", "milk"},
        )

    def test_multi_item_edit_reasks_repeated_ambiguity_and_reports_missing(self):
        self.assistant.respond(
            "add red apples, green apples, red pears and green pears to my shopping list"
        )

        self.assistant.respond("tick off apples, pears and dragonfruit")
        reply = self.assistant.respond("1")
        self.assertIn("Which one do you mean?", reply)
        reply = self.assistant.respond("4")

        self.assertIn("Ticked off red apples, green pears", reply)
        self.assertIn("'dragonfruit'", reply)
        self.assertEqual(
            set(companion.ticked_groceries(self.memory)),
            {"red apples", "green pears"},
        )

    def test_removed_ambiguity_choice_does_not_redirect_to_current_position(self):
        self.assistant.respond("add red apples, green apples and pears to my shopping list")
        self.assistant.respond("tick off apples")
        self.memory.set(companion.GROCERY_KEY, ["green apples", "pears"])

        reply = self.assistant.respond("1")
        self.assertIn("Please choose one:", reply)
        self.assertIn("2. green apples", reply)
        reply = self.assistant.respond("2")

        self.assertIn("Ticked off green apples", reply)
        self.assertEqual(companion.ticked_groceries(self.memory), {"green apples"})

    def test_unrelated_request_with_all_choices_removed_does_not_apply_partial_edit(self):
        self.assistant.respond("add red apples, green apples and pears to my shopping list")
        self.assistant.respond("tick off pears and apples")
        self.memory.set(companion.GROCERY_KEY, ["pears"])

        reply = self.assistant.respond("show my to-do list")

        self.assertIn("to-do list is empty", reply)
        self.assertEqual(companion.ticked_groceries(self.memory), set())
        self.assertIsNone(self.memory.get_session(dialogue.PENDING_KEY))

    def test_obsolete_choices_skip_only_the_missing_item(self):
        self.assistant.respond("add red apples, green apples and pears to my shopping list")
        self.assistant.respond("tick off pears and apples")
        self.memory.set(companion.GROCERY_KEY, ["pears"])

        reply = self.assistant.respond("1")

        self.assertIn("Ticked off pears", reply)
        self.assertIn("'apples'", reply)
        self.assertEqual(companion.ticked_groceries(self.memory), {"pears"})

    def test_cross_list_choice_uses_the_original_item_identity(self):
        self.assistant.respond("add electricity bill to my to-do list")
        self.assistant.respond("make a house list")
        self.assistant.respond("add electricity bill to my house list")
        self.assistant.respond("tick off electricity")

        saved = self.memory.get("checklists")
        saved["house"] = [{"text": "electricity invoice", "done": False}]
        self.memory.set("checklists", saved)
        reply = self.assistant.respond("house")

        self.assertIn("could not find 'electricity'", reply)
        self.assertFalse(saved["to-do"][0]["done"])
        self.assertFalse(self.memory.get("checklists")["house"][0]["done"])

    def test_unrelated_request_routes_after_ambiguous_item_question(self):
        self.assistant.respond("add red apples, green apples and pears to my shopping list")
        self.assistant.respond("tick off apples")
        reply = self.assistant.respond("show my to-do list")
        self.assertIn("to-do list is empty", reply)
        self.assertIsNone(self.memory.get_session(dialogue.PENDING_KEY))

    def test_item_choice_tracks_original_entries_if_list_changes(self):
        self.assistant.respond("add red apples, green apples and pears to my shopping list")
        self.assistant.respond("tick off apples")
        self.memory.set(companion.GROCERY_KEY, ["red apples", "green apples"])
        if self.memory.get(companion.GROCERY_TICKED_KEY) is not None:
            self.memory.set(
                companion.GROCERY_TICKED_KEY,
                [
                    item for item in companion.ticked_groceries(self.memory)
                    if item in ("red apples", "green apples")
                ],
            )
        reply = self.assistant.respond("2")
        self.assertIn("Ticked off green apples", reply)

    def test_item_choice_numbers_keep_original_list_positions(self):
        self.assistant.respond(
            "add pear, red apples, milk, green apples to my shopping list"
        )
        reply = self.assistant.respond("tick off apples")
        self.assertIn("2. red apples", reply)
        self.assertIn("4. green apples", reply)
        reply = self.assistant.respond("3")
        self.assertIn("2. red apples", reply)
        self.assertIn("4. green apples", reply)
        reply = self.assistant.respond("2")
        self.assertIn("Ticked off red apples", reply)

    def test_reopening_ticked_grocery_preserves_full_list_capacity(self):
        items = [f"item {index}" for index in range(companion.MAX_GROCERIES - 1)]
        items.append("eggs")
        self.memory.set(companion.GROCERY_KEY, items)
        self.memory.set(companion.GROCERY_TICKED_KEY, ["eggs"])

        added, skipped, full = companion.add_groceries(
            self.memory, ["oranges", "eggs"]
        )

        self.assertEqual(added, ["eggs"])
        self.assertEqual(full, ["oranges"])
        self.assertEqual(skipped, [])
        self.assertEqual(companion.grocery_list(self.memory), items)
        self.assertNotIn("eggs", companion.ticked_groceries(self.memory))


if __name__ == "__main__":
    unittest.main()
