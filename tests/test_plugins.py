import io
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from jarvis.cli import main

GOOD = '''
from jarvis.skills import Skill

SKILLS = [
    Skill(
        name="coin-flip",
        description="Flip a coin.",
        patterns=[r"^\\s*{pattern}\\s*[?!.]*\\s*$"],
        handler=lambda match, context: "Heads.",
        examples=["{example}"],
    )
]
TESTS = [("{example}", "{expected}")]
'''


def source(pattern="flip\\s+a\\s+coin", example="flip a coin", expected="Heads"):
    return GOOD.replace("{pattern}", pattern).replace("{example}", example).replace(
        "{expected}", expected
    )


class PluginTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name)
        self.skills = self.tmp / "skills"
        patched = mock.patch.dict(os.environ, {"JARVIS_SKILLS_DIR": str(self.skills)})
        patched.start()
        self.addCleanup(patched.stop)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def write(self, text, name="coin.py"):
        path = self.tmp / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_install_use_list_and_remove(self):
        code, out, _ = self.run_cli("--install-skill", str(self.write(source())))
        self.assertEqual(code, 0)
        self.assertIn("Installed coin-flip", out)
        self.assertIn("coin-flip", self.run_cli("--list-skills")[1])
        self.assertEqual(self.run_cli("--no-memory", "flip a coin")[1].strip(), "Heads.")
        self.assertEqual(self.run_cli("--remove-skill", "coin")[0], 0)
        self.assertNotIn("coin-flip", self.run_cli("--list-skills")[1])
        self.assertEqual(self.run_cli("--remove-skill", "coin")[0], 1)

    def test_a_package_folder(self):
        self.write("REPLY = 'Heads.'\n", "coin/words.py")
        self.write("from .words import REPLY\n" + source(), "coin/__init__.py")
        self.assertEqual(self.run_cli("--install-skill", str(self.tmp / "coin"))[0], 0)
        self.assertIn("coin-flip", self.run_cli("--list-skills")[1])

    def test_unusable_add_ons_are_refused(self):
        cases = {
            "goes to 'crisis-support'": source("i want to die", "i want to die"),
            "goes to 'greeting'": source("hello", "hello"),
            "its test": source(expected="Tails"),
            "already": source().replace("coin-flip", "greeting"),
            "could not be loaded: SyntaxError": "def",
            "must define SKILLS": "",
        }
        for expected, text in cases.items():
            with self.subTest(expected=expected):
                code, _, err = self.run_cli("--install-skill", str(self.write(text)))
                self.assertEqual(code, 1)
                self.assertIn(expected, err)
        self.assertEqual(self.run_cli("--install-skill", str(self.tmp / "none.py"))[0], 1)
        self.assertFalse(self.skills.exists())

    def test_a_broken_add_on_does_not_stop_jarvis(self):
        self.skills.mkdir()
        (self.skills / "bad.py").write_text("raise RuntimeError('oops')", encoding="utf-8")
        code, out, err = self.run_cli("--no-memory", "calculate 6 * 7")
        self.assertEqual((code, out.strip()), (0, "6 * 7 = 42"))
        self.assertIn("add-on skipped: bad.py could not be loaded: RuntimeError: oops", err)

    def test_an_add_on_never_wins_over_a_built_in_skill(self):
        self.skills.mkdir()
        (self.skills / "greedy.py").write_text(source(".*", "anything"), encoding="utf-8")
        self.assertIn("988", self.run_cli("--no-memory", "I want to die")[1])


if __name__ == "__main__":
    unittest.main()
