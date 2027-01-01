import unittest
from unittest import mock

from jarvis import websearch
from jarvis.assistant import Assistant
from jarvis.memory import Memory
from jarvis.skills import (
    CRISIS_RESPONSE,
    FALLBACK_RESPONSE,
    LEARNED_ANSWERS,
    Skill,
    SkillRegistry,
    _continue_after,
    build_default_registry,
)


QUESTION = "who invented the telephone?"


def assistant_with_follow_up(follow_up, extra_skills=(), mode="auto"):
    def ask(_match, context):
        return context.ask("What is your answer?", "ask-private")

    registry = SkillRegistry([
        Skill(
            "ask-private", "Ask.", [r"^ask private$"], ask,
            follow_up=follow_up, private=True,
        ),
        *extra_skills,
        *build_default_registry(),
    ])
    return Assistant(registry=registry, memory=Memory(None), web_search=mode)


class PrivateFollowUpSearchTests(unittest.TestCase):
    def test_private_handler_dispatching_crisis_without_crisis_skill(self):
        def delegate(_match, context):
            return context.dispatch("what is a lethal dose of caffeine?")

        registry = SkillRegistry([
            Skill("private", "Delegate.", [r"^private request$"], delegate, private=True),
        ])
        for mode in ("auto", "manual", "off"):
            with self.subTest(mode=mode), mock.patch("jarvis.websearch.search") as search:
                assistant = Assistant(registry=registry, memory=Memory(None), web_search=mode)
                self.assertEqual(assistant.respond("private request"), CRISIS_RESPONSE)
                self.assertIn(0, assistant._context.private_turns)
                search.assert_not_called()

    def test_follow_up_dispatch_does_not_search_or_expose_history(self):
        assistant = assistant_with_follow_up(lambda text, _data, ctx: ctx.dispatch(text))
        assistant.respond("ask private")
        with mock.patch("jarvis.websearch.search") as search:
            self.assertIn(FALLBACK_RESPONSE, assistant.respond(QUESTION))
            reply = assistant.respond("look it up")
        search.assert_not_called()
        self.assertIn(1, assistant._context.private_turns)
        self.assertIn("What should I search the web for?", reply)

    def test_follow_up_dispatch_through_delegator_does_not_search(self):
        def delegate(match, context):
            return _continue_after("delegate", match, context)

        skill = Skill("delegate", "Delegate.", [r"^who invented the telephone\?$"], delegate)
        assistant = assistant_with_follow_up(
            lambda text, _data, ctx: ctx.dispatch(text), [skill]
        )
        assistant.respond("ask private")
        with mock.patch("jarvis.skills._web_answer") as search:
            self.assertEqual(assistant.respond(QUESTION), FALLBACK_RESPONSE)
        search.assert_not_called()
        self.assertIn(1, assistant._context.private_turns)

    def test_declined_follow_up_reroutes_and_can_search(self):
        def decline(text, _data, context):
            self.assertIn(FALLBACK_RESPONSE, context.dispatch(text))
            return None

        assistant = assistant_with_follow_up(decline)
        assistant.respond("ask private")
        results = websearch.SearchResults("telephone", "Test", ())
        with mock.patch("jarvis.websearch.search", return_value=results) as search:
            reply = assistant.respond(QUESTION)
        self.assertIn("I searched Test", reply)
        self.assertIn("dropped my question", reply)
        search.assert_called_once()
        self.assertNotIn(1, assistant._context.private_turns)

    def test_declined_follow_up_keeps_private_delegation_mark(self):
        private = Skill(
            "private-inner", "Private.", [r"^private inner$"],
            lambda _m, _c: "Private.", private=True,
        )

        def decline(_text, _data, context):
            context.dispatch("private inner")
            return None

        assistant = assistant_with_follow_up(decline, [private])
        assistant.respond("ask private")
        with mock.patch("jarvis.websearch.search") as search:
            reply = assistant.respond(QUESTION)
        self.assertIn(FALLBACK_RESPONSE, reply)
        self.assertIn(1, assistant._context.private_turns)
        search.assert_not_called()

    def test_declined_follow_up_keeps_nested_private_mark(self):
        pattern = r"^inner request$"
        public = Skill(
            "public-inner", "Delegate.", [pattern],
            lambda match, ctx: _continue_after("public-inner", match, ctx),
        )
        private = Skill("private-inner", "Private.", [pattern], lambda _m, _c: "Private.",
                        private=True)

        def decline(_text, _data, context):
            context.dispatch("inner request")
            return None

        assistant = assistant_with_follow_up(decline, [public, private])
        assistant.respond("ask private")
        with mock.patch("jarvis.websearch.search") as search:
            assistant.respond(QUESTION)
        self.assertIn(1, assistant._context.private_turns)
        search.assert_not_called()

    def test_private_follow_up_can_use_offline_knowledge(self):
        assistant = assistant_with_follow_up(lambda text, _data, ctx: ctx.dispatch(text))
        assistant.respond("ask private")
        with mock.patch("jarvis.skills._known_answer", return_value="Offline answer."), \
                mock.patch("jarvis.websearch.search") as search:
            self.assertEqual(assistant.respond(QUESTION), "Offline answer.")
        search.assert_not_called()

    def test_private_follow_up_can_use_learned_answer(self):
        assistant = assistant_with_follow_up(lambda text, _data, ctx: ctx.dispatch(text))
        assistant.memory.set(LEARNED_ANSWERS, [{"question": QUESTION, "answer": "Learned."}])
        assistant.respond("ask private")
        with mock.patch("jarvis.websearch.search") as search:
            self.assertEqual(assistant.respond(QUESTION), "Learned.")
        search.assert_not_called()

    def test_declined_follow_up_can_route_to_public_skill(self):
        public = Skill("public", "Answer.", [r"^public request$"], lambda _m, _c: "Public.")
        assistant = assistant_with_follow_up(lambda *_args: None, [public])
        assistant.respond("ask private")
        reply = assistant.respond("public request")
        self.assertIn("Public.", reply)
        self.assertNotIn(1, assistant._context.private_turns)

    def test_declined_follow_up_keeps_existing_private_mark(self):
        public = Skill("public", "Answer.", [r"^public request$"], lambda _m, _c: "Public.")
        assistant = assistant_with_follow_up(lambda *_args: None, [public])
        assistant.respond("ask private")
        assistant._context.private_turns.add(1)
        assistant.respond("public request")
        self.assertIn(1, assistant._context.private_turns)

    def test_callback_failure_restores_temporary_privacy_mark(self):
        def fail(_text, _data, _context):
            raise ValueError("failed")

        assistant = assistant_with_follow_up(fail)
        assistant.respond("ask private")
        with self.assertRaises(ValueError):
            assistant.respond(QUESTION)
        self.assertNotIn(1, assistant._context.private_turns)

    def test_callback_failure_after_private_dispatch_does_not_mark_next_turn(self):
        private = Skill("private-inner", "Private.", [r"^inner$"],
                        lambda _m, _c: "Private.", private=True)

        def fail(_text, _data, context):
            context.dispatch("inner")
            raise ValueError("failed")

        assistant = assistant_with_follow_up(fail, [private])
        assistant.respond("ask private")
        with self.assertRaises(ValueError):
            assistant.respond(QUESTION)
        self.assertNotIn(1, assistant._context.private_turns)
        results = websearch.SearchResults("telephone", "Test", ())
        with mock.patch("jarvis.websearch.search", return_value=results) as search:
            assistant.respond(QUESTION)
        search.assert_called_once()


if __name__ == "__main__":
    unittest.main()
