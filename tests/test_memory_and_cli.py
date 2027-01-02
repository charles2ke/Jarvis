import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from jarvis.cli import main
from jarvis.memory import Memory
from jarvis.style import strip_ansi


def run_cli(argv, stdin=None):
    buffer = io.StringIO()
    patched = io.StringIO(stdin) if stdin is not None else None
    with redirect_stdout(buffer):
        if patched is None:
            exit_code = main(argv)
        else:
            with mock.patch("jarvis.cli.sys.stdin", patched):
                exit_code = main(argv)
    return exit_code, buffer.getvalue()


class MemoryTests(unittest.TestCase):
    def test_in_memory_mode_writes_nothing(self):
        memory = Memory(None)
        memory.set("user_name", "Charles")
        self.assertEqual(memory.get("user_name"), "Charles")

    def test_persists_and_reloads(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "memory.json"
            memory = Memory(path)
            memory.append("notes", "buy milk")
            self.assertEqual(json.loads(path.read_text())["notes"], ["buy milk"])
            self.assertEqual(Memory(path).get("notes"), ["buy milk"])

    def test_save_leaves_no_temporary_files(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            memory = Memory(path)
            memory.set("user_name", "Ada")
            memory.set("user_name", "Charles")
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["memory.json"])
            self.assertEqual(Memory(path).get("user_name"), "Charles")

    def test_save_syncs_file_and_directory(self):
        with TemporaryDirectory() as tmp:
            memory = Memory(Path(tmp) / "memory.json")
            with mock.patch("jarvis.memory.os.fsync", wraps=os.fsync) as fsync:
                memory.set("user_name", "Ada")
            self.assertEqual(fsync.call_count, 2 if os.name == "posix" else 1)

    def test_failed_save_keeps_previous_file(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            memory = Memory(path)
            memory.set("user_name", "Ada")
            with mock.patch("jarvis.memory.os.replace", side_effect=OSError("disk")):
                with self.assertRaises(OSError):
                    memory.set("user_name", "Charles")
            self.assertEqual(Memory(path).get("user_name"), "Ada")
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["memory.json"])

    def test_corrupt_file_is_ignored(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            path.write_text("not json")
            self.assertEqual(Memory(path).get("notes", []), [])

    def test_clear_all(self):
        memory = Memory(None)
        memory.set("a", 1)
        memory.clear()
        self.assertIsNone(memory.get("a"))


class CliTests(unittest.TestCase):
    def test_one_shot_message(self):
        exit_code, output = run_cli(["--no-memory", "calculate", "2", "+", "2"])
        self.assertEqual(exit_code, 0)
        self.assertIn("= 4", output)

    def test_single_piped_line_is_answered_like_one_shot(self):
        exit_code, output = run_cli(["--no-memory"], stdin="calculate 2 + 2\n")
        self.assertEqual(exit_code, 0)
        self.assertEqual(output.strip(), "2 + 2 = 4")

    def test_multiple_piped_lines_run_as_a_session(self):
        exit_code, output = run_cli(
            ["--no-memory"], stdin="calculate 2 + 2\ncalculate 3 + 3\nexit\n"
        )
        self.assertEqual(exit_code, 0)
        self.assertIn("jarvis> 2 + 2 = 4", output)
        self.assertIn("jarvis> 3 + 3 = 6", output)
        self.assertTrue(output.rstrip().endswith("jarvis> Goodbye."))

    def test_check_reminders_shows_what_is_due_once(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "memory.json"
            Memory(path).set(
                "reminders",
                [{"kind": "reminder", "text": "eat", "due": "2020-01-01T10:00:00", "repeat": ""}],
            )
            argv = ["--memory", str(path), "--check-reminders"]
            self.assertIn("Reminder: eat", run_cli(argv)[1])
            self.assertEqual(run_cli(argv), (0, ""))

    def test_listen_answers_until_told_to_exit(self):
        heard = iter(["hey there", "computer calculate 6 * 7", "computer, exit"])
        with mock.patch("jarvis.listen.transcribe", side_effect=lambda: next(heard)), \
                mock.patch.dict(os.environ, {"JARVIS_WAKE_WORD": "computer"}), \
                mock.patch("jarvis.cli.time.sleep"):
            exit_code, output = run_cli(["--no-memory", "--listen", "--web-search", "off"])
        self.assertEqual(exit_code, 0)
        self.assertIn("6 * 7 = 42", output)
        self.assertNotIn("hey there", output)

    def test_listen_needs_opting_in(self):
        with mock.patch.dict(os.environ, {"JARVIS_STT_ENABLED": ""}):
            exit_code, output = run_cli(["--no-memory", "--listen"])
        self.assertEqual(exit_code, 1)
        self.assertIn("Voice input is off", output)

    def test_list_skills(self):
        exit_code, output = run_cli(["--list-skills"])
        self.assertEqual(exit_code, 0)
        self.assertIn("calculator:", output)

    def test_color_always_styles_session_without_changing_text(self):
        exit_code, output = run_cli(
            ["--no-memory", "--color", "always"], stdin="calculate 2 + 2\nexit\n"
        )
        self.assertEqual(exit_code, 0)
        self.assertIn("\x1b[1;36mjarvis>\x1b[0m 2 + 2 = 4", output)
        plain = strip_ansi(output)
        self.assertIn("jarvis> 2 + 2 = 4", plain)
        self.assertIn("Jarvis v", plain.splitlines()[0])

    def test_color_never_beats_force_color(self):
        with mock.patch.dict(os.environ, {"FORCE_COLOR": "1"}):
            _, output = run_cli(["--no-memory", "--color", "never", "help", "calc"])
        self.assertNotIn("\x1b[", output)
        self.assertIn("- calculator:", output)


if __name__ == "__main__":
    unittest.main()
