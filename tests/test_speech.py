import io
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from jarvis.assistant import Assistant
from jarvis.cli import main
from jarvis.memory import Memory
from jarvis.speech import (
    VOICES,
    SpeechError,
    Voice,
    VoiceSettings,
    available_voice,
    list_voices,
    speak,
)


class SpeechTests(unittest.TestCase):
    def test_speak_calls_are_serialized(self):
        voice = Voice("espeak", ("espeak",))
        first_started = threading.Event()
        second_started = threading.Event()
        release = threading.Event()
        active = 0
        overlap = False

        def run(args, **_kwargs):
            nonlocal active, overlap
            active += 1
            overlap |= active > 1
            if args[-1] == "first":
                first_started.set()
            else:
                second_started.set()
            release.wait(2)
            active -= 1

        with mock.patch("jarvis.speech.available_voice", return_value=voice), mock.patch(
            "subprocess.run", side_effect=run
        ):
            first = threading.Thread(target=speak, args=("first",))
            second = threading.Thread(target=speak, args=("second",))
            first.start()
            self.assertTrue(first_started.wait(2))
            second.start()
            try:
                self.assertFalse(second_started.wait(0.05))
            finally:
                release.set()
            first.join(2)
            second.join(2)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertTrue(second_started.is_set())
        self.assertFalse(overlap)

    def test_available_voice_prefers_environment_command(self):
        with mock.patch.dict("os.environ", {"JARVIS_TTS_COMMAND": "mytts --slow"}):
            voice = available_voice()
        self.assertIsNotNone(voice)
        self.assertEqual(voice.command, ("mytts", "--slow"))

    def test_available_voice_picks_first_installed_program(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            voice = available_voice(which=lambda name: name if name == "espeak" else None)
        self.assertIsNotNone(voice)
        self.assertEqual(voice.name, "espeak")

    def test_available_voice_returns_none_when_nothing_installed(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertIsNone(available_voice(which=lambda name: None))

    def test_speak_runs_the_voice_command(self):
        voice = Voice("espeak", ("espeak",))
        with mock.patch("jarvis.speech.available_voice", return_value=voice), mock.patch(
            "subprocess.run"
        ) as run:
            self.assertIs(speak("hello there"), voice)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["espeak", "hello there"])

    def test_speak_pipes_text_when_the_voice_reads_stdin(self):
        voice = Voice("powershell", ("powershell", "-Command", "x"), text_as_argument=False)
        with mock.patch("jarvis.speech.available_voice", return_value=voice), mock.patch(
            "subprocess.run"
        ) as run:
            speak("hello there")
        self.assertEqual(run.call_args.args[0], ["powershell", "-Command", "x"])
        self.assertEqual(run.call_args.kwargs["input"], "hello there")

    def test_speak_rejects_empty_text(self):
        with self.assertRaises(SpeechError):
            speak("   ")

    def test_speak_reports_missing_program(self):
        with mock.patch("jarvis.speech.available_voice", return_value=None):
            with self.assertRaises(SpeechError):
                speak("hello")

    def test_speak_reports_failing_program(self):
        import subprocess

        voice = Voice("espeak", ("espeak",))
        with mock.patch("jarvis.speech.available_voice", return_value=voice), mock.patch(
            "subprocess.run", side_effect=subprocess.CalledProcessError(1, "espeak")
        ):
            with self.assertRaises(SpeechError):
                speak("hello")

    def test_speak_reports_timeout(self):
        import subprocess

        voice = Voice("espeak", ("espeak",))
        with mock.patch("jarvis.speech.available_voice", return_value=voice), mock.patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired("espeak", 60),
        ):
            with self.assertRaisesRegex(SpeechError, "took too long to speak"):
                speak("hello")

    def test_available_voice_parses_quoted_environment_command(self):
        with mock.patch.dict(
            "os.environ", {"JARVIS_TTS_COMMAND": '"C:\\Program Files\\tts.exe" --voice en'}
        ):
            voice = available_voice()
        self.assertEqual(voice.command, ("C:\\Program Files\\tts.exe", "--voice", "en"))


class SpeakSkillTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict("os.environ", {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assistant = Assistant(memory=Memory(None))

    def test_speak_skill_reads_text_aloud(self):
        with mock.patch("jarvis.skills.speak") as spoken:
            reply = self.assistant.respond("say out loud hello Charles")
        spoken.assert_called_once_with("hello Charles", settings=VoiceSettings())
        self.assertIn("hello Charles", reply)

    def test_trailing_out_loud_phrasing(self):
        with mock.patch("jarvis.skills.speak") as spoken:
            self.assistant.respond('read "the report is ready" aloud')
        spoken.assert_called_once_with("the report is ready", settings=VoiceSettings())

    def test_text_to_speech_prefix(self):
        with mock.patch("jarvis.skills.speak") as spoken:
            self.assistant.respond("text to speech: good morning")
        spoken.assert_called_once_with("good morning", settings=VoiceSettings())

    def test_speech_failure_is_reported(self):
        with mock.patch("jarvis.skills.speak", side_effect=SpeechError("no voice")):
            reply = self.assistant.respond("say out loud hello")
        self.assertIn("no voice", reply)

    def test_speak_skill_does_not_hijack_other_skills(self):
        with mock.patch("jarvis.skills.speak") as spoken:
            self.assistant.respond("tell me a joke")
            self.assistant.respond("say something funny")
        spoken.assert_not_called()


def _voice(name: str) -> Voice:
    return next(voice for voice in VOICES if voice.name == name)


class VoiceSettingsTests(unittest.TestCase):
    def test_voice_and_rate_options_for_each_program(self):
        settings = VoiceSettings(voice="Daniel", rate=200)
        self.assertEqual(
            _voice("say").arguments("hi", settings), ["say", "-v", "Daniel", "-r", "200", "hi"]
        )
        self.assertEqual(
            _voice("espeak-ng").arguments("hi", settings),
            ["espeak-ng", "-v", "Daniel", "-s", "200", "hi"],
        )
        self.assertEqual(
            _voice("spd-say").arguments("hi", VoiceSettings(voice="en", rate=350)),
            ["spd-say", "--wait", "-y", "en", "-r", "100", "hi"],
        )

    def test_default_settings_add_no_options(self):
        self.assertEqual(_voice("espeak").arguments("hi"), ["espeak", "hi"])

    def test_powershell_reads_voice_and_rate_from_the_environment(self):
        voice = _voice("powershell")
        settings = VoiceSettings(voice="Microsoft Zira Desktop", rate=350)
        args = voice.arguments("hi", settings)
        self.assertNotIn("Microsoft Zira Desktop", " ".join(args))
        env = voice.environment(settings)
        self.assertEqual(env["JARVIS_TTS_VOICE"], "Microsoft Zira Desktop")
        self.assertEqual(env["JARVIS_TTS_POWERSHELL_RATE"], "10")

    def test_powershell_voice_selection_failure_is_reported(self):
        import subprocess

        voice = _voice("powershell")
        script = voice.command[-1]
        self.assertTrue(script.startswith("$ErrorActionPreference = 'Stop'; "))
        self.assertLess(script.index("SelectVoice"), script.index("$s.Speak"))
        with mock.patch("jarvis.speech.available_voice", return_value=voice), mock.patch(
            "subprocess.run", side_effect=subprocess.CalledProcessError(1, voice.command)
        ) as run:
            with self.assertRaisesRegex(SpeechError, "'Missing' one of its voices"):
                speak("hello", settings=VoiceSettings(voice="Missing"))
        self.assertTrue(run.call_args.kwargs["check"])

    def test_from_env_reads_and_validates(self):
        settings = VoiceSettings.from_env({"JARVIS_TTS_VOICE": "en-gb", "JARVIS_TTS_RATE": "180"})
        self.assertEqual(settings, VoiceSettings(voice="en-gb", rate=180))
        with self.assertRaisesRegex(SpeechError, "JARVIS_TTS_RATE"):
            VoiceSettings.from_env({"JARVIS_TTS_RATE": "fast"})
        with self.assertRaises(SpeechError):
            VoiceSettings.from_env({"JARVIS_TTS_VOICE": "--help"})

    def test_combine_takes_the_first_setting_of_each_field(self):
        combined = VoiceSettings.combine(
            VoiceSettings(rate=220), None, VoiceSettings(voice="en-gb", rate=150)
        )
        self.assertEqual(combined, VoiceSettings(voice="en-gb", rate=220))

    def test_speak_passes_settings_to_the_program(self):
        voice = _voice("espeak-ng")
        with mock.patch("jarvis.speech.available_voice", return_value=voice), mock.patch(
            "subprocess.run"
        ) as run:
            speak("hello", settings=VoiceSettings(voice="en-gb", rate=200))
        self.assertEqual(run.call_args.args[0], ["espeak-ng", "-v", "en-gb", "-s", "200", "hello"])
        self.assertEqual(run.call_args.kwargs["env"]["JARVIS_TTS_VOICE"], "en-gb")

    def test_speak_uses_environment_settings_by_default(self):
        voice = _voice("say")
        with mock.patch.dict("os.environ", {"JARVIS_TTS_VOICE": "Daniel"}, clear=True), mock.patch(
            "jarvis.speech.available_voice", return_value=voice
        ), mock.patch("subprocess.run") as run:
            speak("hello")
        self.assertEqual(run.call_args.args[0], ["say", "-v", "Daniel", "hello"])

    def test_list_voices_parses_espeak_output(self):
        output = (
            "Pty Language       Age/Gender VoiceName          File                 Other Languages\n"
            " 5  en-gb           --/M      English_(Great_Britain) gmw/en          (en 2)\n"
            " 2  en-us           --/M      English_(America)  gmw/en-US            (en 3)\n"
        )
        with mock.patch("jarvis.speech.available_voice", return_value=_voice("espeak-ng")), mock.patch(
            "subprocess.run", return_value=mock.Mock(stdout=output)
        ) as run:
            program, names = list_voices()
        self.assertEqual(run.call_args.args[0], ["espeak-ng", "--voices"])
        self.assertEqual(program.name, "espeak-ng")
        self.assertEqual(names, ["en-gb", "en-us"])

    def test_list_voices_parses_say_output(self):
        output = (
            "Alex                en_US    # Most people recognize me by my voice.\n"
            "Bad News            en_US    # The light you see at the end of the tunnel.\n"
        )
        with mock.patch("jarvis.speech.available_voice", return_value=_voice("say")), mock.patch(
            "subprocess.run", return_value=mock.Mock(stdout=output)
        ):
            _, names = list_voices()
        self.assertEqual(names, ["Alex", "Bad News"])

    def test_list_voices_declines_a_custom_command(self):
        with mock.patch.dict("os.environ", {"JARVIS_TTS_COMMAND": "mytts"}):
            with self.assertRaisesRegex(SpeechError, "JARVIS_TTS_COMMAND"):
                list_voices()


class VoiceSkillTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict("os.environ", {}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.memory = Memory(None)
        self.assistant = Assistant(memory=self.memory)

    def test_set_voice_is_remembered_and_used(self):
        reply = self.assistant.respond("set your voice to Daniel")
        self.assertIn("'Daniel'", reply)
        self.assertEqual(self.memory.get("voice"), {"name": "Daniel"})
        with mock.patch("jarvis.skills.speak") as spoken:
            self.assistant.respond("say out loud hello")
        spoken.assert_called_once_with("hello", settings=VoiceSettings(voice="Daniel"))

    def test_voice_name_keeps_number_words_and_polite_prefix(self):
        self.assistant.respond("please set your voice to en-us one")
        self.assertEqual(self.memory.get("voice"), {"name": "en-us one"})

    def test_voice_name_excludes_request_suffixes(self):
        for command, expected in (
            ("set your voice to Daniel, please", "Daniel"),
            ("could you set your voice to Daniel?", "Daniel"),
            ("use the voice en-us one please?", "en-us one"),
            ("please use the voice Please One", "Please One"),
            ('set your voice to "Please"', "Please"),
        ):
            with self.subTest(command=command):
                self.assistant.respond(command)
                self.assertEqual(self.memory.get("voice"), {"name": expected})

    def test_speech_rate_commands(self):
        self.assistant.respond("set your speech rate to 200")
        self.assertEqual(self.memory.get("voice"), {"rate": 200})
        self.assistant.respond("speak faster")
        self.assertEqual(self.memory.get("voice"), {"rate": 225})
        self.assistant.respond("speak slower")
        self.assistant.respond("speak slower")
        self.assertEqual(self.memory.get("voice"), {"rate": 175})
        self.assertIn("between", self.assistant.respond("set your speech rate to 9"))
        self.assistant.respond("speak at normal speed")
        self.assertIsNone(self.memory.get("voice"))

    def test_reset_voice(self):
        self.assistant.respond("set your voice to Daniel")
        self.assistant.respond("speak faster")
        reply = self.assistant.respond("reset your voice")
        self.assertIn("default voice at the default speaking rate", reply)
        self.assertIsNone(self.memory.get("voice"))
        self.assistant.respond("use the voice Alex")
        self.assistant.respond("use the default voice")
        self.assertIsNone(self.memory.get("voice"))

    def test_invalid_voice_name_is_rejected(self):
        reply = self.assistant.respond("set your voice to -v")
        self.assertIn("not a voice name", reply)
        self.assertIsNone(self.memory.get("voice"))

    def test_voice_settings_reports_the_voice(self):
        self.assistant.respond("set your voice to Daniel")
        with mock.patch("jarvis.skills.available_voice", return_value=_voice("say")):
            reply = self.assistant.respond("what voice are you using?")
        self.assertIn("'Daniel' voice at the default speaking rate through 'say'", reply)

    def test_tts_settings_are_not_spoken_aloud(self):
        for command in ("tts settings", "text to speech settings", "please tts settings?"):
            with self.subTest(command=command), mock.patch("jarvis.skills.speak") as spoken:
                reply = self.assistant.respond(command)
                self.assertIn("I speak with", reply)
                spoken.assert_not_called()
        with mock.patch("jarvis.skills.speak") as spoken:
            self.assistant.respond("say out loud tts settings")
            spoken.assert_called_once_with("tts settings", settings=VoiceSettings())

    def test_session_flags_win_until_changed_in_chat(self):
        self.memory.set("voice", {"name": "Alex", "rate": 150})
        self.memory.set_session("voice", {"name": "Daniel"})
        with mock.patch.dict("os.environ", {"JARVIS_TTS_RATE": "300"}):
            with mock.patch("jarvis.skills.speak") as spoken:
                self.assistant.respond("say out loud hi")
            spoken.assert_called_once_with("hi", settings=VoiceSettings(voice="Daniel", rate=150))
        self.assistant.respond("set your voice to Fred")
        with mock.patch("jarvis.skills.speak") as spoken:
            self.assistant.respond("say out loud hi")
        spoken.assert_called_once_with("hi", settings=VoiceSettings(voice="Fred", rate=150))

    def test_overridden_invalid_environment_fields_are_not_validated(self):
        self.memory.set_session("voice", {"rate": 210})
        self.memory.set("voice", {"name": "Daniel"})
        with mock.patch.dict("os.environ", {"JARVIS_TTS_VOICE": "--help", "JARVIS_TTS_RATE": "fast"}):
            with mock.patch("jarvis.skills.speak") as spoken:
                self.assistant.respond("say out loud hi")
            spoken.assert_called_once_with("hi", settings=VoiceSettings(voice="Daniel", rate=210))
            self.assistant.respond("set your speech rate to 200")
            with mock.patch("jarvis.skills.speak") as spoken:
                self.assistant.respond("say out loud hi")
            spoken.assert_called_once_with("hi", settings=VoiceSettings(voice="Daniel", rate=200))

    def test_unset_fields_still_use_and_validate_environment(self):
        self.memory.set_session("voice", {"rate": 210})
        with mock.patch.dict("os.environ", {"JARVIS_TTS_VOICE": "Alex", "JARVIS_TTS_RATE": "fast"}):
            with mock.patch("jarvis.skills.speak") as spoken:
                self.assistant.respond("say out loud hi")
            spoken.assert_called_once_with("hi", settings=VoiceSettings(voice="Alex", rate=210))
        with mock.patch.dict("os.environ", {"JARVIS_TTS_VOICE": "--help", "JARVIS_TTS_RATE": "fast"}):
            self.assertIn("Check JARVIS_TTS_VOICE", self.assistant.respond("say out loud hi"))
        self.memory.set_session("voice", {"name": "Alex"})
        with mock.patch.dict("os.environ", {"JARVIS_TTS_VOICE": "--help", "JARVIS_TTS_RATE": "fast"}):
            self.assertIn("Check JARVIS_TTS_VOICE", self.assistant.respond("say out loud hi"))

    def test_list_voices_skill(self):
        with mock.patch(
            "jarvis.skills.list_voices", return_value=(_voice("say"), ["Alex", "Daniel"])
        ):
            reply = self.assistant.respond("list voices")
        self.assertIn("Voices for 'say' (2): Alex, Daniel", reply)
        with mock.patch("jarvis.skills.list_voices", side_effect=SpeechError("no voice")):
            self.assertIn("no voice", self.assistant.respond("which voices are available?"))

    def test_voice_skills_do_not_hijack_other_skills(self):
        with mock.patch("jarvis.skills.speak") as spoken:
            self.assertIn("I said out loud", self.assistant.respond("say out loud speak faster"))
        spoken.assert_called_once()
        self.assertIsNone(self.memory.get("voice"))


class SpeakFlagTests(unittest.TestCase):
    def test_one_shot_reply_is_spoken(self):
        buffer = io.StringIO()
        with mock.patch("jarvis.cli.speak") as spoken, redirect_stdout(buffer):
            main(["--no-memory", "--speak", "calculate 21 * 2"])
        spoken.assert_called_once()
        self.assertIn("42", buffer.getvalue())

    def test_speech_failure_does_not_crash_the_cli(self):
        buffer = io.StringIO()
        with mock.patch("jarvis.cli.speak", side_effect=SpeechError("no voice")), redirect_stdout(
            buffer
        ):
            exit_code = main(["--no-memory", "--speak", "calculate 1 + 1"])
        self.assertEqual(exit_code, 0)
        self.assertIn("speech unavailable", buffer.getvalue())

    def test_voice_and_rate_flags_are_used_for_this_run_only(self):
        buffer = io.StringIO()
        with mock.patch.dict("os.environ", {}, clear=True), mock.patch(
            "jarvis.cli.speak"
        ) as spoken, redirect_stdout(buffer):
            main(["--no-memory", "--speak", "--voice", "en-gb", "--rate", "210", "calculate 1 + 1"])
        self.assertEqual(
            spoken.call_args.kwargs["settings"], VoiceSettings(voice="en-gb", rate=210)
        )

    def test_rate_flag_overrides_invalid_environment_rate(self):
        with mock.patch.dict("os.environ", {"JARVIS_TTS_RATE": "fast"}, clear=True), mock.patch(
            "jarvis.cli.speak"
        ) as spoken, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            main(["--no-memory", "--speak", "--rate", "210", "calculate 1 + 1"])
        self.assertEqual(spoken.call_args.kwargs["settings"], VoiceSettings(rate=210))

    def test_invalid_rate_flag_is_an_error(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main(["--no-memory", "--rate", "fast", "hello"])
        self.assertEqual(raised.exception.code, 2)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
