import os
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from jarvis import contacts, plugins
from jarvis.assistant import Assistant
from jarvis.memory import Memory
from jarvis.skills import Skill, build_default_registry


class AuthorizedReviewTargetTests(unittest.TestCase):
    def test_voice_answer_reaches_open_alarm_question(self):
        now = datetime(2026, 12, 30, 9, 0)
        assistant = Assistant(memory=Memory(None), now=lambda: now)
        self.assertIn("For when?", assistant.respond("set an alarm"))
        with mock.patch("jarvis.listen.transcribe", return_value="in five minutes"):
            reply = assistant.respond("listen")
        self.assertIn("I heard: in five minutes", reply)
        self.assertIn("Alarm set", reply)

    def test_contacts_bare_numeric_storage_is_not_a_contact_request(self):
        for message in ("save my score as 95", "add pi as 3.14"):
            self.assertFalse(any(
                re.compile(pattern, re.IGNORECASE).match(message)
                for pattern in contacts.PATTERNS
            ))

    def test_contacts_explicit_addresses_still_match(self):
        for message in ("add contact Mom +254712345678", "save score as @alice.42",
                        "add mom as +254712345678 to my contacts",
                        "add Mom to my contacts as 254712345678",
                        "add Mom as 254712345678 to my contacts"):
            self.assertTrue(any(
                re.compile(pattern, re.IGNORECASE).match(message)
                for pattern in contacts.PATTERNS
            ))
    def test_plugin_package_names_do_not_share_relative_submodules(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            replies = []
            for stem, reply in (("foo-bar", "bar"), ("foo_bar", "underscore")):
                package = root / stem
                package.mkdir()
                (package / "words.py").write_text(f"REPLY = {reply!r}\n", encoding="utf-8")
                (package / "__init__.py").write_text(
                    "from jarvis.skills import Skill\n"
                    "from .words import REPLY\n"
                    f'SKILLS = [Skill("{stem}", "test", [r"^test-{stem}$"], '
                    "lambda m, c: REPLY, examples=['test-" + stem + "'])]\n",
                    encoding="utf-8",
                )
                skills, _ = plugins.load(package)
                replies.append(skills[0].handler(None, None))
            self.assertEqual(replies, ["bar", "underscore"])

    def test_plugin_add_on_registration_is_all_or_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            skills_dir = root / "skills"
            skills_dir.mkdir()
            (skills_dir / "mixed.py").write_text(
                "from jarvis.skills import Skill\n"
                "SKILLS = ["
                'Skill("dice", "Dice", [r"^roll dice$"], lambda m, c: "roll"), '
                'Skill("greeting", "Greeting", [r"^hello$"], lambda m, c: "hi")'
                "]\n",
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"JARVIS_SKILLS_DIR": str(skills_dir)}):
                registry = build_default_registry()
                problems = plugins.register(registry)
            self.assertTrue(problems)
            self.assertIsNone(registry.get("dice"))

    def test_plugin_validation_rejects_an_installed_skill_conflict(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            skills_dir = root / "skills"
            skills_dir.mkdir()
            (skills_dir / "installed.py").write_text(
                "from jarvis.skills import Skill\n"
                'SKILLS = [Skill("coin-flip", "Coin", [r"^flip$"], lambda m, c: "heads", '
                'examples=["flip"])]\n',
                encoding="utf-8",
            )
            candidate = Skill(
                "coin-flip", "Candidate Coin", [r"^candidate flip$"],
                lambda m, c: "heads", examples=["candidate flip"],
            )
            with mock.patch.dict(os.environ, {"JARVIS_SKILLS_DIR": str(skills_dir)}):
                with self.assertRaises(plugins.PluginError):
                    plugins._check([candidate], [])


