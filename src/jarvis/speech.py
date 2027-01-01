"""Text to speech support for Jarvis.

Jarvis stays dependency free, so speech is produced by whichever text to
speech program the operating system already provides (``say`` on macOS,
``espeak-ng``/``espeak``/``spd-say`` on Linux and PowerShell's speech
synthesiser on Windows).

The voice is configurable: :class:`VoiceSettings` picks a voice by name and a
speaking rate in words per minute. Settings come from ``JARVIS_TTS_VOICE`` and
``JARVIS_TTS_RATE``, the ``--voice``/``--rate`` command line flags or the
``set your voice to ...`` skill.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import threading
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple

DEFAULT_TIMEOUT = 60.0
_SPEECH_LOCK = threading.Lock()
VOICE_ENV = "JARVIS_TTS_VOICE"
RATE_ENV = "JARVIS_TTS_RATE"
COMMAND_ENV = "JARVIS_TTS_COMMAND"
#: The speaking rate, in words per minute, that the scaled engines treat as normal.
DEFAULT_RATE = 175
MIN_RATE = 80
MAX_RATE = 450
MAX_VOICE_NAME = 64
_POWERSHELL_RATE_ENV = "JARVIS_TTS_POWERSHELL_RATE"

# The voice and rate reach PowerShell through environment variables, so they
# are never interpolated into the script.
_POWERSHELL_SETUP = (
    "Add-Type -AssemblyName System.Speech; "
    "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
)
_POWERSHELL_SCRIPT = (
    "$ErrorActionPreference = 'Stop'; "
    + _POWERSHELL_SETUP
    + f"if ($env:{VOICE_ENV}) {{ $s.SelectVoice($env:{VOICE_ENV}) }}; "
    + f"if ($env:{_POWERSHELL_RATE_ENV}) {{ $s.Rate = [int]$env:{_POWERSHELL_RATE_ENV} }}; "
    + "$s.Speak([Console]::In.ReadToEnd())"
)
_POWERSHELL_LIST_SCRIPT = (
    _POWERSHELL_SETUP
    + "$s.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }"
)


class SpeechError(RuntimeError):
    """Raised when text could not be spoken aloud."""


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _relative_rate(limit: int) -> Callable[[int], int]:
    """Map words per minute onto an engine scale of ``-limit`` to ``limit``."""

    def scale(rate: int) -> int:
        return _clamp(round((rate - DEFAULT_RATE) * limit / DEFAULT_RATE), -limit, limit)

    return scale


def _same_rate(rate: int) -> int:
    return rate


def validate_voice_name(name: str) -> str:
    """Return ``name`` stripped, or raise :class:`SpeechError` if it is unusable."""

    cleaned = (name or "").strip().strip('"').strip("'").strip()
    if not cleaned:
        raise SpeechError("Tell me the name of the voice to use.")
    if len(cleaned) > MAX_VOICE_NAME:
        raise SpeechError(f"A voice name can be at most {MAX_VOICE_NAME} characters long.")
    if cleaned.startswith("-") or any(ord(char) < 32 for char in cleaned):
        raise SpeechError(f"'{cleaned}' is not a voice name I can use.")
    return cleaned


def validate_rate(rate: object) -> int:
    """Return ``rate`` as words per minute, or raise :class:`SpeechError`."""

    try:
        value = int(str(rate).strip())
    except (TypeError, ValueError):
        raise SpeechError(
            f"The speaking rate must be a whole number of words per minute, not '{rate}'."
        ) from None
    if not MIN_RATE <= value <= MAX_RATE:
        raise SpeechError(
            f"The speaking rate must be between {MIN_RATE} and {MAX_RATE} words per minute."
        )
    return value


@dataclass(frozen=True)
class VoiceSettings:
    """How Jarvis sounds: a voice name and a speaking rate in words per minute.

    ``None`` keeps the text to speech program's own default.
    """

    voice: Optional[str] = None
    rate: Optional[int] = None

    @classmethod
    def from_env(
        cls, environ: Optional[Dict[str, str]] = None, *,
        skip_voice: bool = False, skip_rate: bool = False,
    ) -> "VoiceSettings":
        """Read environment fields not already supplied by a higher-priority layer."""

        environ = os.environ if environ is None else environ
        voice = "" if skip_voice else environ.get(VOICE_ENV, "").strip()
        rate = "" if skip_rate else environ.get(RATE_ENV, "").strip()
        try:
            return cls(
                voice=validate_voice_name(voice) if voice else None,
                rate=validate_rate(rate) if rate else None,
            )
        except SpeechError as exc:
            raise SpeechError(f"Check {VOICE_ENV} and {RATE_ENV}: {exc}") from None

    @classmethod
    def combine(cls, *layers: Optional["VoiceSettings"]) -> "VoiceSettings":
        """Take each setting from the first layer that sets it."""

        voice = next((layer.voice for layer in layers if layer and layer.voice), None)
        rate = next((layer.rate for layer in layers if layer and layer.rate), None)
        return cls(voice=voice, rate=rate)

    def describe(self) -> str:
        voice = f"the '{self.voice}' voice" if self.voice else "the default voice"
        rate = (
            f"{self.rate} words per minute" if self.rate else "the default speaking rate"
        )
        return f"{voice} at {rate}"


@dataclass(frozen=True)
class Voice:
    """A text to speech program available on this machine."""

    name: str
    command: Sequence[str]
    text_as_argument: bool = True
    #: Option that selects a voice by name, such as ``-v``.
    voice_option: Optional[str] = None
    #: Option that sets the speaking rate, such as ``-s``.
    rate_option: Optional[str] = None
    #: Turns words per minute into the value ``rate_option`` expects.
    rate_scale: Callable[[int], int] = _same_rate
    #: Command that prints the installed voices, one per line.
    list_command: Optional[Sequence[str]] = None
    #: Picks the voice name out of one line printed by ``list_command``.
    list_parser: Optional[Callable[[str], Optional[str]]] = None

    def arguments(self, text: str, settings: Optional[VoiceSettings] = None) -> List[str]:
        settings = settings or VoiceSettings()
        args = list(self.command)
        if settings.voice and self.voice_option:
            args += [self.voice_option, settings.voice]
        if settings.rate and self.rate_option:
            args += [self.rate_option, str(self.rate_scale(settings.rate))]
        if self.text_as_argument:
            args.append(text)
        return args

    def environment(self, settings: Optional[VoiceSettings] = None) -> Dict[str, str]:
        """Return the environment for the program, with the settings exported.

        Custom commands and PowerShell read the voice and rate from it.
        """

        settings = settings or VoiceSettings()
        env = dict(os.environ)
        for key in (VOICE_ENV, RATE_ENV, _POWERSHELL_RATE_ENV):
            env.pop(key, None)
        if settings.voice:
            env[VOICE_ENV] = settings.voice
        if settings.rate:
            env[RATE_ENV] = str(settings.rate)
            if self.name == "powershell":
                env[_POWERSHELL_RATE_ENV] = str(_relative_rate(10)(settings.rate))
        return env


def _say_voice_name(line: str) -> Optional[str]:
    # "Alex                en_US    # Most people recognize me by my voice."
    found = re.match(r"^(.+?)\s+[a-z]{2,3}[_-][A-Za-z0-9]+\s+#", line)
    return found.group(1).strip() if found else None


def _espeak_voice_name(line: str) -> Optional[str]:
    # " 5  en-us           --/M      English_(America)  gmw/en-US"
    columns = line.split()
    if len(columns) < 4 or columns[0] == "Pty":
        return None
    return columns[1]


def _spd_voice_name(line: str) -> Optional[str]:
    # "     NAME    LANGUAGE     VARIANT"
    columns = line.split()
    if not columns or columns[0] == "NAME":
        return None
    return columns[0]


def _plain_voice_name(line: str) -> Optional[str]:
    return line.strip() or None


VOICES: Tuple[Voice, ...] = (
    Voice(
        "say",
        ("say",),
        voice_option="-v",
        rate_option="-r",
        list_command=("say", "-v", "?"),
        list_parser=_say_voice_name,
    ),
    Voice(
        "espeak-ng",
        ("espeak-ng",),
        voice_option="-v",
        rate_option="-s",
        list_command=("espeak-ng", "--voices"),
        list_parser=_espeak_voice_name,
    ),
    Voice(
        "espeak",
        ("espeak",),
        voice_option="-v",
        rate_option="-s",
        list_command=("espeak", "--voices"),
        list_parser=_espeak_voice_name,
    ),
    Voice(
        "spd-say",
        ("spd-say", "--wait"),
        voice_option="-y",
        rate_option="-r",
        rate_scale=_relative_rate(100),
        list_command=("spd-say", "-L"),
        list_parser=_spd_voice_name,
    ),
    Voice(
        "powershell",
        ("powershell", "-NoProfile", "-Command", _POWERSHELL_SCRIPT),
        text_as_argument=False,
        list_command=("powershell", "-NoProfile", "-Command", _POWERSHELL_LIST_SCRIPT),
        list_parser=_plain_voice_name,
    ),
)


def available_voice(
    which: Callable[[str], Optional[str]] = shutil.which
) -> Optional[Voice]:
    """Return the first text to speech program installed on this machine."""

    preferred = os.environ.get(COMMAND_ENV, "").strip()
    if preferred:
        return Voice("custom", tuple(shlex.split(preferred)))
    for voice in VOICES:
        if which(voice.command[0]):
            return voice
    return None


def _no_program() -> SpeechError:
    return SpeechError(
        "I could not find a text to speech program. Install one of: "
        + ", ".join(entry.command[0] for entry in VOICES)
        + f", or set {COMMAND_ENV} to the command I should use."
    )


def speak(
    text: str,
    *,
    settings: Optional[VoiceSettings] = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> Voice:
    """Read ``text`` aloud and return the voice that was used.

    ``settings`` picks the voice and rate; without it ``JARVIS_TTS_VOICE`` and
    ``JARVIS_TTS_RATE`` are used. Raises :class:`SpeechError` when there is
    nothing to say or when no text to speech program is available.
    """

    words = (text or "").strip()
    if not words:
        raise SpeechError("Tell me what you would like me to say out loud.")

    if settings is None:
        settings = VoiceSettings.from_env()
    voice = available_voice()
    if voice is None:
        raise _no_program()

    try:
        with _SPEECH_LOCK:
            subprocess.run(
                voice.arguments(words, settings),
                input=None if voice.text_as_argument else words,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=True,
                env=voice.environment(settings),
            )
    except subprocess.TimeoutExpired as exc:
        raise SpeechError(f"'{voice.name}' took too long to speak.") from exc
    except subprocess.CalledProcessError as exc:
        hint = f" Is '{settings.voice}' one of its voices?" if settings.voice else ""
        raise SpeechError(f"'{voice.name}' could not speak that text.{hint}") from exc
    except OSError as exc:
        raise SpeechError(f"I could not run '{voice.name}': {exc}") from exc
    return voice


def list_voices(*, timeout: float = DEFAULT_TIMEOUT) -> Tuple[Voice, List[str]]:
    """Return the text to speech program and the names of its installed voices."""

    voice = available_voice()
    if voice is None:
        raise _no_program()
    if not voice.list_command or voice.list_parser is None:
        raise SpeechError(
            f"I cannot list the voices of {COMMAND_ENV}; check that command's own help."
        )
    try:
        result = subprocess.run(
            list(voice.list_command),
            text=True,
            capture_output=True,
            timeout=timeout,
            check=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise SpeechError(f"'{voice.name}' took too long to list its voices.") from exc
    except subprocess.CalledProcessError as exc:
        raise SpeechError(f"'{voice.name}' could not list its voices.") from exc
    except OSError as exc:
        raise SpeechError(f"I could not run '{voice.name}': {exc}") from exc
    names: List[str] = []
    for line in (result.stdout or "").splitlines():
        name = voice.list_parser(line)
        if name and name not in names:
            names.append(name)
    return voice, names
