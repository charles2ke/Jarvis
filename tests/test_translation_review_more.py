import unittest

from jarvis import translate


class TranslationReviewRegressionTests(unittest.TestCase):
    def test_english_phrase_also_matches_other_source_languages(self):
        self.assertEqual(
            translate.lookup("no", "english"),
            [("spanish", "no"), ("italian", "no")],
        )
