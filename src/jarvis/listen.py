"""Voice input through a local speech-to-text program, off by default.

Jarvis has no recogniser of its own. ``JARVIS_STT_COMMAND`` names a program
that records one utterance, prints its transcript and exits, such as a wrapper
around whisper.cpp or Vosk. It only runs when ``JARVIS_STT_ENABLED`` is set and
the user says "listen" or starts ``jarvis --listen``. Whether the audio stays on
the computer depends on that program.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any, Callable, Mapping, Optional

from jarvis.audio import use_audio
from jarvis.nl import VERBATIM_POLITE, flatten
from jarvis.notifications import flag, split_command

ENABLE_ENV_VAR = "JARVIS_STT_ENABLED"
COMMAND_ENV_VAR = "JARVIS_STT_COMMAND"
WAKE_ENV_VAR = "JARVIS_WAKE_WORD"
TIMEOUT = 60.0
MAX_TEXT = 500
PATTERNS = (
    VERBATIM_POLITE + r"(?:listen(?:\s+to\s+me)?|start\s+listening|use\s+(?:the|my)\s+microphone"
    r"|voice\s+input)\s*[?!.]*\s*$",
)


class ListenError(RuntimeError):
    """Nothing could be heard; the message says why."""


def transcribe(
    environ: Optional[Mapping[str, str]] = None,
    runner: Callable[..., Any] = subprocess.run,
) -> str:
    """Run the speech-to-text program once and return what it heard, or ``""``."""

    values = os.environ if environ is None else environ
    if not flag(ENABLE_ENV_VAR, values):
        raise ListenError(
            f"Voice input is off. Set {ENABLE_ENV_VAR}=1 and {COMMAND_ENV_VAR} to a program that "
            "records you and prints what you said."
        )
    try:
        argv = split_command(values.get(COMMAND_ENV_VAR) or "", os.name == "nt")
    except ValueError as exc:
        raise ListenError(f"I could not read {COMMAND_ENV_VAR}: {exc}.") from None
    if not argv:
        raise ListenError(f"Set {COMMAND_ENV_VAR} to a program that prints what you said.")
    try:
        with use_audio(recording=True):
            done = runner(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return ""
    except OSError as exc:
        raise ListenError(f"I could not start '{argv[0]}': {exc.strerror or exc}.") from None
    if done.returncode:
        raise ListenError(f"'{argv[0]}' failed with exit status {done.returncode}.")
    heard = done.stdout.decode("utf-8", "replace")
    # Recognisers mark silence and noise with tags such as [BLANK_AUDIO].
    heard = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]|\[[^\]]*\]|[\x00-\x08\x0b-\x1f\x7f-\x9f]", " ", heard)
    heard = flatten(heard)
    if len(heard) > MAX_TEXT:
        raise ListenError(f"The transcript exceeds {MAX_TEXT} characters; nothing was sent.")
    return heard


def after_wake_word(heard: str, environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """What follows the wake word, ``""`` for the word alone, ``None`` without it.

    Everything counts when no ``JARVIS_WAKE_WORD`` is set.
    """

    word = ((os.environ if environ is None else environ).get(WAKE_ENV_VAR) or "").strip()
    if not word:
        return heard
    spoken = r"\W+".join(map(re.escape, re.findall(r"\w+", word)))
    if not spoken:
        return None
    found = re.search(rf"\b{spoken}\b[\s,.!?:]*(?P<rest>.*)$", heard, re.IGNORECASE)
    return found["rest"].strip() if found else None


def handle(
    match: "re.Match[str]",
    context: Any,
    environ: Optional[Mapping[str, str]] = None,
    runner: Callable[..., Any] = subprocess.run,
) -> str:
    """Listen once and answer what was heard, like a typed message."""

    if context.notify is not None and flag(ENABLE_ENV_VAR, environ):
        context.notify("(listening...)")
    try:
        heard = transcribe(environ, runner)
    except ListenError as exc:
        return str(exc)
    if not heard:
        return "I did not hear anything."
    if match.re.search(heard) or context.dispatch is None:
        return f"I heard: {heard}"
    return f"I heard: {heard}\n{context.dispatch(heard)}"
