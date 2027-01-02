import re
import unittest

from jarvis import translate
from jarvis.memory import Memory
from jarvis.skills import Skill, SkillContext, SkillRegistry


class TranslationReviewRegressionTests(unittest.TestCase):
    def test_english_phrase_also_matches_other_source_languages(self):
        self.assertEqual(
            translate.lookup("no", "english"),
            [("spanish", "no"), ("italian", "no")],
        )

    def test_what_is_question_delegates_with_polite_prefix(self):
        registry = SkillRegistry([
            Skill(
                "translate-phrase",
                "Translate common phrases.",
                translate.PATTERNS,
                translate.handle,
            ),
            Skill(
                "later-answer",
                "Answer unmatched questions.",
                [r"(?:please\s+)?what is the capital of France in French"],
                lambda _match, _context: "The later skill answered.",
            ),
        ])
        context = SkillContext(Memory(None), registry)
        match = next(
            re.compile(pattern, re.IGNORECASE).search(
                "please what is the capital of France in French?"
            )
            for pattern in translate.PATTERNS
            if re.compile(pattern, re.IGNORECASE).search(
                "please what is the capital of France in French?"
            )
        )
        self.assertEqual(translate.handle(match, context), "The later skill answered.")

    def test_what_does_question_delegates_with_polite_prefix(self):
        registry = SkillRegistry([
            Skill(
                "translate-phrase",
                "Translate common phrases.",
                translate.PATTERNS,
                translate.handle,
            ),
            Skill(
                "later-answer",
                "Answer unmatched questions.",
                [r"(?:jarvis,?\s+)?what does rendezvous mean in English"],
                lambda _match, _context: "The later skill answered.",
            ),
        ])
        context = SkillContext(Memory(None), registry)
        match = next(
            re.compile(pattern, re.IGNORECASE).search(
                "Jarvis, what does rendezvous mean in English?"
            )
            for pattern in translate.PATTERNS
            if re.compile(pattern, re.IGNORECASE).search(
                "Jarvis, what does rendezvous mean in English?"
            )
        )
        self.assertEqual(translate.handle(match, context), "The later skill answered.")

    def test_explicit_how_do_you_say_miss_still_refuses(self):
        context = SkillContext(Memory(None), SkillRegistry([]))
        pattern = re.compile(translate.PATTERNS[2], re.IGNORECASE)
        match = pattern.search("how do you say where is the moon in French?")
        self.assertIsNotNone(match)
        reply = translate.handle(match, context)
        self.assertIn("rather not guess", reply)

    def test_explicit_unknown_translate_command_still_refuses(self):
        context = SkillContext(Memory(None), SkillRegistry([]))
        pattern = re.compile(translate.PATTERNS[0], re.IGNORECASE)
        match = pattern.search("translate the report to French")
        self.assertIsNotNone(match)
        reply = translate.handle(match, context)
        self.assertIn("rather not guess", reply)
