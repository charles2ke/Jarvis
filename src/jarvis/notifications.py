"""Desktop notifications for reminders, off until ``JARVIS_NOTIFICATIONS_ENABLED`` is set.

Uses ``notify-send`` on Linux, ``osascript`` on macOS, or the program named by
``JARVIS_NOTIFY_COMMAND``, which is given the title and the text as its last
two arguments. No shell is involved.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from typing import Callable, List, Mapping, Optional

ENABLE_ENV_VAR = "JARVIS_NOTIFICATIONS_ENABLED"
COMMAND_ENV_VAR = "JARVIS_NOTIFY_COMMAND"
TRUTHY = frozenset({"1", "true", "yes", "on", "enable", "enabled"})
_TIMEOUT = 10.0
_APPLESCRIPT = (
    "on run argv\n"
    "display notification (item 2 of argv) with title (item 1 of argv)\n"
    "end run"
)


class NotificationError(RuntimeError):
    """A notification could not be shown."""


def flag(name: str, environ: Optional[Mapping[str, str]] = None) -> bool:
    """Whether the opt-in variable ``name`` is switched on."""

    values = os.environ if environ is None else environ
    return str(values.get(name, "")).strip().lower() in TRUTHY


def split_command(command: str, windows: bool) -> List[str]:
    """Split a command without invoking a shell."""

    if not windows:
        return shlex.split(command)
    args = []
    index = 0
    while index < len(command):
        while index < len(command) and command[index] in " \t":
            index += 1
        if index == len(command):
            break
        arg = []
        quoted = False
        while index < len(command):
            if command[index] in " \t" and not quoted:
                break
            slashes = 0
            while index < len(command) and command[index] == "\\":
                slashes += 1
                index += 1
            if index < len(command) and command[index] == '"':
                arg.append("\\" * (slashes // 2))
                if slashes % 2:
                    arg.append('"')
                elif quoted and index + 1 < len(command) and command[index + 1] == '"':
                    arg.append('"')
                    index += 1
                else:
                    quoted = not quoted
                index += 1
            else:
                arg.append("\\" * slashes)
                if index < len(command) and (quoted or command[index] not in " \t"):
                    arg.append(command[index])
                    index += 1
        if quoted:
            raise ValueError("No closing quotation")
        args.append("".join(arg))
    return args


def build_command(
    title: str,
    text: str,
    environ: Optional[Mapping[str, str]] = None,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> List[str]:
    values = os.environ if environ is None else environ
    try:
        custom = split_command(values.get(COMMAND_ENV_VAR) or "", os.name == "nt")
    except ValueError as exc:
        raise NotificationError(f"{COMMAND_ENV_VAR} could not be read: {exc}") from None
    if custom:
        return [*custom, title, text]
    if which("notify-send"):
        return ["notify-send", "--app-name=Jarvis", "--", title, text]
    if which("osascript"):
        return ["osascript", "-e", _APPLESCRIPT, title, text]
    raise NotificationError(
        f"no notification program was found; set {COMMAND_ENV_VAR} to one that takes a "
        "title and a text"
    )


def send(
    title: str,
    text: str,
    environ: Optional[Mapping[str, str]] = None,
    runner: Callable[..., object] = subprocess.run,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> bool:
    """Show a notification; ``False`` when they are switched off."""

    if not flag(ENABLE_ENV_VAR, environ):
        return False
    argv = build_command(title, text, environ, which)
    try:
        runner(argv, capture_output=True, timeout=_TIMEOUT, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else type(exc).__name__
        raise NotificationError(f"'{argv[0]}' failed ({reason})") from None
    return True
