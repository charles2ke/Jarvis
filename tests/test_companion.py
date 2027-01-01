import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from jarvis import companion
from jarvis.assistant import Assistant
from jarvis.memory import Memory
from jarvis.skills import Skill, SkillRegistry

EVENING = datetime(2026, 12, 26, 19, 0)


def make_assistant(memory=None, now=EVENING) -> Assistant:
    return Assistant(memory=memory if memory is not None else Memory(None), now=lambda: now)


def skill_for(assistant: Assistant, text: str):
    resolved = assistant._resolve(text)
    return resolved[0].name if resolved else None


class RenameTests(unittest.TestCase):
    def setUp(self):
        self.assistant = make_assistant()

    def test_rename_and_reset(self):
        for phrase in ("call yourself friday", "rename yourself to Friday",
                       "change your name to Friday", "your name is now Friday",
                       "can I call you Friday?", "Jarvis, call yourself Friday please"):
            with self.subTest(phrase=phrase):
                self.assistant.memory.clear()
                reply = self.assistant.respond(phrase)
                self.assertIn("From now on I am Friday", reply)
                self.assertEqual(self.assistant.name, "Friday")
        self.assertIn("Jarvis again", self.assistant.respond("reset your name"))
        self.assertEqual(self.assistant.name, "Jarvis")
        self.assertIn("already called Jarvis", self.assistant.respond("reset your name"))

    def test_new_name_shows_up_in_greetings_and_about(self):
        self.assistant.respond("call yourself Friday")
        self.assertTrue(self.assistant.greet().startswith("Friday online."))
        self.assertIn("I am Friday", self.assistant.respond("hello"))
        about = self.assistant.respond("what's your name?")
        self.assertIn("I am Friday", about)
        self.assertIn("original name is Jarvis", about)
        self.assertIn("You named me Friday", self.assistant.respond("what did I name you?"))

    def test_answers_to_its_new_wake_word(self):
        self.assistant.respond("call yourself Friday")
        self.assertEqual(self.assistant.respond("hey Friday, what time is it?"), "It is 19:00.")
        self.assertEqual(self.assistant.respond("Friday: what time is it?"), "It is 19:00.")
        self.assertIn("I am Friday", self.assistant.respond("who are you, Friday?"))
        for question in (
            "how do you work, Friday?",
            "tell me about yourself, Friday?",
        ):
            with self.subTest(question=question):
                self.assertEqual(skill_for(self.assistant, question), "about-jarvis")
        self.assertEqual(skill_for(self.assistant, "tell me a joke, Friday"), "joke")
        joke = "tell me a joke, Friday"
        self.assertIn("cache", self.assistant.respond(joke))
        self.assertEqual(self.assistant.history[-1][0], joke)
        # A bare name with no comma is left alone, so "Friday workout" still works.
        self.assertEqual(companion.strip_wake_name("Friday workout", self.assistant.memory), "Friday workout")

    def test_trailing_wake_candidate_does_not_override_a_nonconversation_match(self):
        self.assistant.respond("call yourself Friday")
        registry = SkillRegistry(
            (
                Skill(
                    "free-text",
                    "Accept a free-text request.",
                    [r"^tell me a joke, Friday\?$"],
                    lambda match, context: "free text",
                ),
                Skill(
                    "joke",
                    "Tell a joke.",
                    [r"^tell me a joke\?$"],
                    lambda match, context: "joke",
                ),
            )
        )
        assistant = Assistant(registry=registry, memory=self.assistant.memory)
        self.assertEqual(
            assistant._resolve("tell me a joke, Friday?")[0].name,
            "free-text",
        )

    def test_rejects_unusable_names(self):
        self.assertIsNone(companion.clean_name("me"))
        self.assertIsNone(companion.clean_name("x" * 40))
        self.assertIsNone(companion.clean_name("<b>!"))
        self.assertEqual(companion.clean_name("R2D2"), "R2D2")
        self.assertEqual(companion.clean_name("mister jolly"), "Mister Jolly")
        self.assertEqual(companion.clean_name("Agrippa from now on"), "Agrippa")

    def test_naming_it_jarvis_resets(self):
        self.assistant.respond("call yourself Friday")
        self.assertIn("original name", self.assistant.respond("call yourself Jarvis"))
        self.assertIsNone(self.assistant.memory.get(companion.NAME_KEY))

    def test_name_persists_to_memory_file(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            make_assistant(Memory(path)).respond("call yourself Agrippa")
            self.assertEqual(json.loads(path.read_text())[companion.NAME_KEY], "Agrippa")
            self.assertEqual(make_assistant(Memory(path)).name, "Agrippa")


class AvatarTests(unittest.TestCase):
    def setUp(self):
        self.assistant = make_assistant()

    def test_show_avatar(self):
        for phrase in ("show your avatar", "what do you look like?", "avatar", "customise yourself"):
            with self.subTest(phrase=phrase):
                self.assertEqual(skill_for(self.assistant, phrase), "avatar")
        reply = self.assistant.respond("show your avatar")
        self.assertIn(companion.draw_avatar(), reply)
        self.assertIn("a navy companion, looking happy", reply)

    def test_customise_colour_outfit_and_expression(self):
        self.assistant.respond("make your avatar blue")
        self.assistant.respond("wear a top hat")
        reply = self.assistant.respond("look sleepy")
        self.assertEqual(
            companion.avatar_settings(self.assistant.memory),
            {"colour": "blue", "outfit": "top hat", "expression": "sleepy"},
        )
        self.assertIn(companion.draw_avatar("blue", "top hat", "sleepy"), reply)
        self.assistant.respond("dress up as a king")
        self.assertEqual(companion.avatar_settings(self.assistant.memory)["outfit"], "crown")
        self.assistant.respond("change your outfit to toga")
        self.assertEqual(companion.avatar_settings(self.assistant.memory)["outfit"], "toga and laurel wreath")
        self.assistant.respond("take off your hat")
        self.assertEqual(companion.avatar_settings(self.assistant.memory)["outfit"], "none")
        self.assistant.respond("show me a surprised face")
        self.assertEqual(companion.avatar_settings(self.assistant.memory)["expression"], "surprised")
        self.assertIn("cannot be that colour", self.assistant.respond("change your avatar colour to plaid"))
        self.assistant.respond("reset your avatar")
        self.assertEqual(companion.avatar_settings(self.assistant.memory), companion.DEFAULT_AVATAR)

    def test_redesign_cycles_through_presets(self):
        self.assistant.respond("redesign your avatar")
        self.assertEqual(companion.avatar_settings(self.assistant.memory), companion.PRESETS[0])
        self.assistant.respond("give yourself a makeover")
        self.assertEqual(companion.avatar_settings(self.assistant.memory), companion.PRESETS[1])

    def test_every_look_draws_ascii(self):
        for outfit in companion.OUTFITS:
            for expression in companion.EXPRESSIONS:
                art = companion.draw_avatar("navy", outfit, expression)
                self.assertTrue(art.isascii())
                self.assertIn(".-=====-.", art)
                self.assertIn("(O)", art)

    def test_options(self):
        reply = self.assistant.respond("avatar options")
        for word in ("top hat", "rainbow", "sleepy"):
            self.assertIn(word, reply)


class PersonalityAndProactivityTests(unittest.TestCase):
    def setUp(self):
        self.assistant = make_assistant()

    def test_personality_changes_greeting(self):
        self.assertIn("Personality set to playful", self.assistant.respond("be more playful"))
        self.assertIn(companion.PERSONALITIES["playful"][0], self.assistant.respond("hello"))
        self.assistant.respond("set your personality to professional")
        self.assertEqual(companion.personality_of(self.assistant.memory), "formal")
        self.assertIn("formal", self.assistant.respond("what's your personality?"))
        self.assistant.respond("reset your personality")
        self.assertEqual(
            self.assistant.respond("hello"),
            "Hello. I am Jarvis, your personal AI companion. How can I help?",
        )

    def test_proactivity_levels(self):
        self.assertEqual(companion.proactivity_of(self.assistant.memory), "medium")
        self.assistant.respond("be more proactive")
        self.assertEqual(companion.proactivity_of(self.assistant.memory), "high")
        self.assistant.respond("be more proactive")
        self.assertEqual(companion.proactivity_of(self.assistant.memory), "high")
        self.assistant.respond("set your proactivity to low")
        self.assertEqual(companion.proactivity_of(self.assistant.memory), "low")
        self.assistant.respond("stop making suggestions")
        self.assertEqual(companion.proactivity_of(self.assistant.memory), "off")
        self.assertIn("proactivity is off", self.assistant.respond("how proactive are you?"))

    def test_greeting_offers_suggestions_by_proactivity(self):
        self.assistant.respond("add eggs to my grocery list")
        self.assistant.respond("Sam is vegetarian")
        self.assertEqual(self.assistant.greet().count("Suggestion:"), 2)
        self.assistant.respond("set your proactivity to low")
        self.assertEqual(self.assistant.greet().count("Suggestion:"), 1)
        self.assistant.respond("set your proactivity to off")
        self.assertNotIn("Suggestion:", self.assistant.greet())

    def test_fresh_greeting_is_unchanged(self):
        self.assertNotIn("Suggestion:", self.assistant.greet())


class FoodTests(unittest.TestCase):
    def setUp(self):
        self.assistant = make_assistant()

    def test_dietary_restrictions(self):
        self.assertIn("Sam is vegetarian", self.assistant.respond("Sam is vegetarian"))
        self.assistant.respond("my friend Alex is allergic to nuts and shellfish")
        self.assistant.respond("Priya's vegan and gluten-free")
        self.assistant.respond("I am lactose intolerant")
        self.assistant.respond("remember that Jo can't eat gluten")
        stored = companion.dietary_restrictions(self.assistant.memory)
        self.assertEqual(stored["alex"]["diets"], ["nut-free", "shellfish-free"])
        self.assertEqual(stored["priya"]["diets"], ["vegan", "gluten-free"])
        self.assertEqual(stored["me"]["diets"], ["dairy-free"])
        self.assertEqual(stored["jo"]["diets"], ["gluten-free"])
        listing = self.assistant.respond("list dietary restrictions")
        self.assertTrue(listing.splitlines()[1].startswith("- You are dairy-free"))
        self.assertIn("chickpea and spinach curry", self.assistant.respond("what can Priya eat?"))
        self.assertIn("Alex is nut-free", self.assistant.respond("what are Alex's dietary restrictions?"))
        self.assertIn("no longer remember Jo", self.assistant.respond("forget Jo's diet"))
        self.assertNotIn("jo", companion.dietary_restrictions(self.assistant.memory))

    def test_dinner_party_respects_every_guest(self):
        self.assistant.respond("Sam is vegetarian")
        self.assistant.respond("Priya is vegan and gluten-free")
        reply = self.assistant.respond("plan a dinner party for Sam and Priya on Saturday at 7pm")
        self.assertIn("Dinner party menu for Sam and Priya on Saturday at 7pm", reply)
        self.assertIn("Starter: roasted tomato soup", reply)
        self.assertIn("Main: chickpea and spinach curry", reply)
        self.assertIn("Dessert: fruit salad with mint", reply)
        self.assertIn('"Hi Sam and Priya!', reply)
        for name in self.assistant.memory.get_session(companion.MENU_SESSION_KEY):
            recipe = companion.find_recipe(name)
            self.assertTrue(companion._recipe_fits(recipe, ["vegan", "gluten-free"]), name)
        added = self.assistant.respond("add the menu to my grocery list")
        self.assertIn("chickpeas", added)
        self.assertIn("chickpeas", companion.grocery_list(self.assistant.memory))

    def test_dinner_party_without_restrictions(self):
        reply = self.assistant.respond("plan a dinner party for Sam")
        self.assertIn("Sam: no restrictions I know of", reply)
        self.assertIn("Main: lemon herb roast chicken", reply)

    def test_dinner_party_time_only_keeps_guest_restrictions(self):
        self.assistant.respond("Sam is vegan")
        for guests in ("Sam", "Sam and Alex"):
            with self.subTest(guests=guests):
                reply = self.assistant.respond(f"plan a dinner party for {guests} at 7pm")
                self.assertIn(f"Dinner party menu for {guests} at 7pm", reply)
                self.assertIn("Sam is vegan", reply)
                self.assertIn("Main: chickpea and spinach curry", reply)
                self.assertNotIn("roast chicken", reply)

    def test_grocery_list_limit_distinguishes_duplicates(self):
        items = [f"item {i}" for i in range(companion.MAX_GROCERIES - 1)]
        self.assistant.memory.set(companion.GROCERY_KEY, items)
        reply = self.assistant.respond("add eggs, item 0 and milk to my grocery list")
        self.assertIn("Added eggs", reply)
        self.assertIn("Already on it: item 0.", reply)
        self.assertIn("Not added because the grocery list is full: milk.", reply)
        self.assertNotIn("milk", companion.grocery_list(self.assistant.memory))
        self.assertEqual(len(companion.grocery_list(self.assistant.memory)), companion.MAX_GROCERIES)

    def test_recipe_and_menu_report_grocery_limit(self):
        self.assistant.memory.set(companion.GROCERY_KEY, ["flour"] + [
            f"item {i}" for i in range(companion.MAX_GROCERIES - 1)
        ])
        for command in ("turn the pancakes recipe into a grocery list",
                        "add the menu to my grocery list"):
            with self.subTest(command=command):
                if "menu" in command:
                    self.assistant.respond("plan a dinner party for Sam")
                reply = self.assistant.respond(command)
                self.assertIn("Not added because the grocery list is full:", reply)
                if "pancakes" in command:
                    self.assertIn("Already on it: flour.", reply)
                self.assertEqual(
                    len(companion.grocery_list(self.assistant.memory)),
                    companion.MAX_GROCERIES,
                )

    def test_grocery_list(self):
        self.assertIn("empty", self.assistant.respond("show my grocery list"))
        self.assistant.respond("add eggs, milk and bread to my shopping list")
        self.assertIn("Already on it: eggs", self.assistant.respond("add eggs to my grocery list"))
        self.assistant.respond("remove milk from my grocery list")
        self.assertEqual(companion.grocery_list(self.assistant.memory), ["eggs", "bread"])
        self.assistant.respond("turn the pancakes recipe into a grocery list")
        self.assertIn("baking powder", companion.grocery_list(self.assistant.memory))
        self.assertIn("1. eggs", self.assistant.respond("what's on my grocery list?"))
        self.assistant.respond("clear my grocery list")
        self.assertEqual(companion.grocery_list(self.assistant.memory), [])

    def test_successful_grocery_additions_set_shopping_as_active(self):
        self.assistant.respond("make a camping list")
        self.assistant.respond("add tent to my camping list")

        self.assistant.respond("add eggs to my grocery list")
        self.assertEqual(
            self.assistant.memory.get_session(companion.LAST_LIST_KEY),
            "shopping",
        )

        self.assistant.respond("make a camping list")
        self.assistant.respond("add oranges to my grocery list")
        self.assertEqual(
            self.assistant.memory.get_session(companion.LAST_LIST_KEY),
            "shopping",
        )

        self.assistant.respond("turn the pancakes recipe into a grocery list")
        self.assertEqual(
            self.assistant.memory.get_session(companion.LAST_LIST_KEY),
            "shopping",
        )

        self.assistant.respond("make a camping list")
        self.assistant.memory.set_session(companion.MENU_SESSION_KEY, ["pancakes"])
        self.assistant.respond("clear my grocery list")
        self.assistant.respond("add the menu to my grocery list")
        self.assertEqual(
            self.assistant.memory.get_session(companion.LAST_LIST_KEY),
            "shopping",
        )

    def test_following_bare_add_goes_to_shopping(self):
        self.assistant.respond("add call mum to my to-do list")
        self.assistant.respond("put milk on the shopping list")
        self.assistant.respond("add bread to the list")
        self.assertIn("bread", companion.grocery_list(self.assistant.memory))

    def test_grocery_failure_paths_do_not_change_active_list(self):
        self.assistant.respond("make a camping list")
        self.assistant.respond("add tent to my camping list")

        self.assistant.respond("clear my grocery list")
        self.assertEqual(
            self.assistant.memory.get_session(companion.LAST_LIST_KEY),
            "camping",
        )

        self.assistant.respond("turn the unicorn stew recipe into a grocery list")
        self.assertEqual(
            self.assistant.memory.get_session(companion.LAST_LIST_KEY),
            "camping",
        )

        self.assistant.respond("add the menu to my grocery list")
        self.assertEqual(
            self.assistant.memory.get_session(companion.LAST_LIST_KEY),
            "camping",
        )

    def test_recipes(self):
        self.assertIn("arborio rice", self.assistant.respond("recipe for mushroom risotto"))
        self.assertIn("Fluffy pancakes", self.assistant.respond("how do I make pancakes?"))
        self.assertIn("Fluffy pancakes", self.assistant.respond("pancake recipe"))
        vegan = self.assistant.respond("vegan recipes")
        self.assertIn("chickpea and spinach curry", vegan)
        self.assertNotIn("roast chicken", vegan)
        self.assertIn("do not have a recipe", self.assistant.respond("recipe for unicorn stew"))

    def test_meal_log(self):
        self.assertIn("not logged any meals today", self.assistant.respond("what did I eat today?"))
        self.assertIn("Logged porridge for breakfast", self.assistant.respond("I had porridge for breakfast"))
        self.assistant.respond("log lunch: chicken salad")
        self.assistant.respond("log a meal: pasta")
        reply = self.assistant.respond("what did I eat today?")
        self.assertIn("- breakfast: porridge", reply)
        self.assertIn("- lunch: chicken salad", reply)
        self.assertIn("- dinner: pasta", reply)
        self.assertIn("not logged any meals yesterday", self.assistant.respond("what did I eat yesterday?"))
        self.assistant.respond("clear my meal log")
        self.assertIsNone(self.assistant.memory.get(companion.MEALS_KEY))

    def test_prefixed_meal_entries_preserve_food(self):
        cases = (
            ("please I had two eggs over toast for breakfast", "two eggs over toast", "breakfast"),
            ("hey Jarvis, for lunch I ate curry over rice", "curry over rice", "lunch"),
            ("could you log lunch: curry over rice", "curry over rice", "lunch"),
            ("kindly record two eggs over toast as breakfast", "two eggs over toast", "breakfast"),
            ("Jarvis, can you please log a meal: curry over rice", "curry over rice", "dinner"),
            ("log lunch: curry over rice", "curry over rice", "lunch"),
        )
        for phrase, food, meal in cases:
            with self.subTest(phrase=phrase):
                reply = self.assistant.respond(phrase)
                self.assertIn(f"Logged {food} for {meal}", reply)
                entry = self.assistant.memory.get(companion.MEALS_KEY)[-1]
                self.assertEqual((entry["food"], entry["meal"]), (food, meal))

        self.assistant.respond("call yourself Friday")
        self.assistant.respond("hey Friday, could you log lunch: curry over rice")
        self.assertEqual(
            self.assistant.memory.get(companion.MEALS_KEY)[-1]["food"],
            "curry over rice",
        )

    def test_suggestions(self):
        self.assertIn("call yourself Friday", self.assistant.respond("any suggestions?"))
        self.assistant.respond("I had toast for breakfast")
        self.assistant.respond("add eggs to my grocery list")
        reply = self.assistant.respond("what do you suggest?")
        self.assertIn("1 item on your grocery list", reply)
        self.assertIn("not logged lunch", reply)


class RoutingTests(unittest.TestCase):
    """The new skills must not take over messages other skills answer."""

    def test_existing_messages_keep_their_skills(self):
        assistant = make_assistant()
        for text, skill in (
            ("call me Chuck", "remember-name"),
            ("my name is Charles", "remember-name"),
            ("what is my name?", "recall-name"),
            ("who are you?", "about-jarvis"),
            ("hello", "greeting"),
            ("set your voice to Daniel", "set-voice"),
            ("remember that the meeting is at 3", "add-note"),
            ("Friday workout", "workout-plan"),
            ("calculate 21 * 2", "calculator"),
        ):
            with self.subTest(text=text):
                self.assertEqual(skill_for(assistant, text), skill)


if __name__ == "__main__":
    unittest.main()
