import threading
import unittest
from unittest import mock

from jarvis import companion, dialogue, knowledge, websearch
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
    def test_correcting_a_private_message_keeps_it_out_of_searches(self):
        def delegate(match, context):
            return _continue_after("public-delegator", match, context)

        private = Skill(
            "private-note", "Note.", [r"^who invented"], lambda *_: "Noted.", private=True
        )
        delegator = Skill("public-delegator", "Delegate.", [r"^who invented"], delegate)
        public = Skill("public-echo", "Echo.", [r"^who invented"], lambda *_: "Echoed.")
        for skills in ([private, public], [delegator, private, public]):
            for corrections in (1, 2):
                with self.subTest(first=skills[0].name, corrections=corrections):
                    assistant = Assistant(
                        registry=SkillRegistry([*skills, *build_default_registry()]),
                        memory=Memory(None),
                        web_search="manual",
                    )
                    assistant.respond(QUESTION)
                    for _ in range(corrections):
                        self.assertEqual(
                            assistant.respond("no, I meant public-echo"), "Echoed."
                        )
                    with mock.patch.object(websearch, "search") as search:
                        assistant.respond("look it up")
                    search.assert_not_called()

    def test_correcting_keeps_privacy_when_session_memory_is_reused(self):
        private = Skill(
            "private-note", "Note.", [r"^who invented"], lambda *_: "Noted.", private=True
        )
        public = Skill("public-echo", "Echo.", [r"^who invented"], lambda *_: "Echoed.")
        registry = SkillRegistry([private, public, *build_default_registry()])
        memory = Memory(None)
        Assistant(registry=registry, memory=memory).respond(QUESTION)
        assistant = Assistant(registry=registry, memory=memory)
        assistant.respond("why")
        self.assertEqual(assistant.respond("no, I meant public-echo"), "Echoed.")
        with mock.patch.object(websearch, "search") as search:
            assistant.respond("look it up")
        search.assert_not_called()

    def test_private_continue_after_uses_learned_and_stored_answers_offline(self):
        for mode in ("auto", "manual", "off"):
            for source in ("learned", "stored"):
                with self.subTest(mode=mode, source=source):
                    skill = Skill(
                        "private-delegator", "Delegate.", [r"^who invented"],
                        lambda match, context: _continue_after(
                            "private-delegator", match, context
                        ),
                        private=True,
                    )
                    assistant = Assistant(
                        registry=SkillRegistry([skill]),
                        memory=Memory(None),
                        web_search=mode,
                    )
                    if source == "learned":
                        assistant.memory.set(
                            LEARNED_ANSWERS,
                            [{"question": QUESTION, "answer": "Learned answer."}],
                        )
                    else:
                        assistant.memory.set(
                            knowledge.MEMORY_KEY,
                            [knowledge.Source(
                                "file", "notes", "notes.txt",
                                "Alexander Graham Bell invented the telephone.",
                            ).as_dict()],
                        )
                    with mock.patch("jarvis.websearch.search") as search:
                        reply = assistant.respond(QUESTION)
                    if source == "learned":
                        self.assertEqual(reply, "Learned answer.")
                    else:
                        self.assertIn("Alexander Graham Bell", reply)
                    self.assertIn(0, assistant._context.private_turns)
                    search.assert_not_called()

    def test_private_continue_after_preserves_later_skill_and_default(self):
        for later in (False, True):
            with self.subTest(later=later):
                delegate = Skill(
                    "private-delegator", "Delegate.", [r"^who invented"],
                    lambda match, context: _continue_after(
                        "private-delegator", match, context, default="Default."
                    ),
                    private=True,
                )
                skills = [delegate]
                if later:
                    skills.append(Skill(
                        "later", "Answer.", [r"^who invented"],
                        lambda _match, _context: "Later answer.",
                    ))
                assistant = Assistant(registry=SkillRegistry(skills), memory=Memory(None))
                with mock.patch("jarvis.websearch.search") as search:
                    reply = assistant.respond(QUESTION)
                self.assertEqual(reply, "Later answer." if later else "Default.")
                search.assert_not_called()

    def test_continue_after_in_private_branch_returns_crisis_before_fallback(self):
        def delegate(match, context):
            return _continue_after("ambiguous", match, context)

        ambiguous = Skill(
            "ambiguous",
            "Delegate first.",
            [r"^ambiguous\b"],
            delegate,
        )
        assistant = Assistant(
            registry=SkillRegistry([ambiguous]),
            memory=Memory(None),
            web_search="auto",
        )
        assistant._context.private_turns.add(0)

        with mock.patch("jarvis.websearch.search") as search:
            reply = assistant.respond("ambiguous: what is a lethal dose of caffeine?")

        self.assertEqual(reply, CRISIS_RESPONSE)
        search.assert_not_called()
        self.assertIn(0, assistant._context.private_turns)

    def test_continue_after_public_branch_still_answers_offline(self):
        def delegate(match, context):
            return _continue_after("ambiguous", match, context)

        assistant = Assistant(
            registry=SkillRegistry([
                Skill(
                    "ambiguous",
                    "Delegate first.",
                    [r"^ambiguous\b"],
                    delegate,
                ),
            ]),
            memory=Memory(None),
            web_search="auto",
        )

        with mock.patch(
            "jarvis.skills._known_answer",
            return_value="Offline from a knowledge source.",
        ), mock.patch("jarvis.websearch.search") as search:
            reply = assistant.respond("ambiguous: who invented the telephone?")

        self.assertEqual(reply, "Offline from a knowledge source.")
        search.assert_not_called()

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

    def test_nested_follow_up_dispatch_records_final_answering_skill(self):
        pattern = r"^inner request$"
        public = Skill(
            "public-inner", "Delegate.", [pattern],
            lambda match, ctx: _continue_after("public-inner", match, ctx),
        )
        private = Skill(
            "private-inner", "Private.", [pattern],
            lambda _m, _c: "Private.", private=True,
        )

        def delegate(_text, _data, context):
            return context.dispatch("inner request")

        assistant = assistant_with_follow_up(delegate, [public, private])
        assistant.respond("ask private")
        assistant.respond("inner request")
        route = assistant.memory.get_session(dialogue.LAST_ROUTE_KEY)
        self.assertEqual(route.skill, "private-inner")

    def test_nested_dispatch_records_final_skill_without_continue_after(self):
        private = Skill("private-inner", "Private.", [r"^inner$"],
                        lambda _m, _c: "Private.", private=True)
        outer = Skill("outer", "Delegate.", [r"^outer$"],
                      lambda _m, ctx: ctx.dispatch("inner"))
        assistant = Assistant(registry=SkillRegistry([outer, private]), memory=Memory(None))
        self.assertEqual(assistant.respond("outer"), "Private.")
        self.assertEqual(assistant.memory.get_session(dialogue.LAST_ROUTE_KEY).skill,
                         "private-inner")
        self.assertIn(0, assistant._context.private_turns)

    def test_follow_up_without_dispatch_does_not_reuse_prior_answering_skill(self):
        assistant = assistant_with_follow_up(lambda *_args: "Accepted.")
        assistant.respond("ask private")
        assistant.respond("answer")
        self.assertEqual(assistant.memory.get_session(dialogue.LAST_ROUTE_KEY).skill,
                         "ask-private")

    def test_one_shot_listen_strips_configured_wake_name(self):
        assistant = Assistant(memory=Memory(None), web_search="off")
        assistant.memory.set(companion.NAME_KEY, "Friday")
        with mock.patch("jarvis.listen.transcribe", return_value="Friday, what time is it?"):
            reply = assistant.respond("listen")
        self.assertIn("it is ", reply.lower())

    def test_wake_named_listen_transcript_does_not_start_another_recording(self):
        for transcript in ("Friday, listen", "Friday, start listening"):
            with self.subTest(transcript=transcript):
                assistant = assistant_with_follow_up(lambda text, _data, _ctx: text)
                assistant.memory.set(companion.NAME_KEY, "Friday")
                assistant.respond("ask private")
                with mock.patch("jarvis.listen.transcribe", return_value=transcript) as transcribe:
                    reply = assistant.respond("listen")
                transcribe.assert_called_once()
                self.assertIn("will not start another recording", reply)
                self.assertEqual(assistant.respond("answer"), "answer")

    def test_constructor_and_remembered_names_work_for_typed_and_spoken_input(self):
        assistant = Assistant(memory=Memory(None), name="Friday", web_search="off")
        for name in ("Friday", "Edith"):
            if name == "Edith":
                assistant.memory.set(companion.NAME_KEY, name)
            with self.subTest(name=name):
                self.assertIn("it is ", assistant.respond(f"{name}, what time is it?").lower())
                with mock.patch("jarvis.listen.transcribe",
                                return_value=f"{name}, what time is it?"):
                    self.assertIn("it is ", assistant.respond("listen").lower())
                self.assertEqual(assistant.history[-1][0], "what time is it?")

    def test_listened_private_follow_up_strips_remembered_name(self):
        assistant = assistant_with_follow_up(lambda text, _data, _ctx: text)
        assistant.memory.set(companion.NAME_KEY, "Friday")
        assistant.respond("ask private")
        with mock.patch("jarvis.listen.transcribe", return_value="Friday, private answer"):
            reply = assistant.respond("listen")
        self.assertEqual(reply, "I heard: Friday, private answer\nprivate answer")
        self.assertEqual(assistant.history[-1][0], "private answer")
        self.assertIn(1, assistant._context.private_turns)

    def test_recording_exception_restores_dispatch_and_pending_question(self):
        assistant = assistant_with_follow_up(lambda text, _data, _ctx: text)
        assistant.respond("ask private")
        with mock.patch("jarvis.listen.transcribe", side_effect=RuntimeError("failed")):
            with self.assertRaisesRegex(RuntimeError, "failed"):
                assistant.respond("listen")
        self.assertEqual(assistant.respond("answer"), "answer")
        self.assertIn(1, assistant._context.private_turns)

    def test_one_shot_listen_does_not_hold_state_lock_while_recording(self):
        assistant = Assistant(memory=Memory(None), web_search="off")
        recording = threading.Event()
        release = threading.Event()
        results = []

        def transcribe(_environ=None, _runner=mock.DEFAULT):
            recording.set()
            release.wait(5)
            return ""

        def fire(*_args):
            return ["Reminder: tea."]

        thread = threading.Thread(target=lambda: results.append(assistant.respond("listen")))
        with mock.patch("jarvis.listen.transcribe", side_effect=transcribe), \
                mock.patch("jarvis.assistant.reminders.fire", side_effect=fire):
            thread.start()
            try:
                self.assertTrue(recording.wait(2))
                self.assertEqual(assistant.due_reminders(), ["Reminder: tea."])
            finally:
                release.set()
                thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, ["I did not hear anything."])

    def test_recording_serializes_other_responses_and_private_follow_up(self):
        recording = threading.Event()
        release = threading.Event()
        started = threading.Event()
        finished = threading.Event()
        results = {}
        assistant = assistant_with_follow_up(lambda text, _data, ctx: ctx.dispatch(text))
        assistant.respond("ask private")

        def transcribe(*_args):
            recording.set()
            release.wait(5)
            return QUESTION

        def listen_once():
            results["listen"] = assistant.respond("listen")

        def respond_concurrently():
            started.set()
            results["other"] = assistant.respond("look it up")
            finished.set()

        first = threading.Thread(target=listen_once)
        second = threading.Thread(target=respond_concurrently)
        with mock.patch("jarvis.listen.transcribe", side_effect=transcribe), \
                mock.patch("jarvis.websearch.search") as search:
            first.start()
            try:
                self.assertTrue(recording.wait(2))
                second.start()
                self.assertTrue(started.wait(2))
                self.assertFalse(finished.wait(0.1))
            finally:
                release.set()
                first.join(3)
                if second.ident is not None:
                    second.join(3)
            self.assertFalse(first.is_alive())
            self.assertFalse(second.is_alive())
            search.assert_not_called()
        self.assertIn(FALLBACK_RESPONSE, results["listen"])
        self.assertIn("What should I search the web for?", results["other"])
        self.assertEqual(assistant.history[1][0], QUESTION)
        self.assertEqual(assistant.history[2][0], "look it up")
        self.assertIn(1, assistant._context.private_turns)

    def test_transcript_processing_holds_state_lock(self):
        processing = threading.Event()
        release = threading.Event()
        results = []

        def follow_up(_text, _data, _context):
            processing.set()
            release.wait(5)
            return "Accepted."

        assistant = assistant_with_follow_up(follow_up)
        assistant.respond("ask private")
        thread = threading.Thread(target=lambda: results.append(assistant.respond("listen")))
        with mock.patch("jarvis.listen.transcribe", return_value="answer"), \
                mock.patch("jarvis.assistant.reminders.fire", return_value=["Reminder: tea."]):
            thread.start()
            try:
                self.assertTrue(processing.wait(2))
                self.assertEqual(assistant.due_reminders(), [])
            finally:
                release.set()
                thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, ["I heard: answer\nAccepted."])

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
