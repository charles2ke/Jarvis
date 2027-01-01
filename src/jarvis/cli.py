"""Command line interface for Jarvis."""

from __future__ import annotations

import argparse
import os
import sys
import time
from contextlib import nullcontext
from itertools import chain
from typing import List, Optional, Sequence

from jarvis import __version__, listen, plugins, websearch
from jarvis.assistant import Assistant
from jarvis.memory import DEFAULT_MEMORY_PATH, Memory
from jarvis.skills import (
    VOICE_SESSION_KEY,
    SkillRegistry,
    build_default_registry,
    voice_settings,
)
from jarvis.speech import (
    MAX_RATE,
    MIN_RATE,
    SpeechError,
    speak,
    validate_rate,
    validate_voice_name,
)
from jarvis.style import COLOR_MODES, Style
from jarvis.ticker import Ticker

EXIT_COMMANDS = {"exit", "quit", ":q"}
WEB_SEARCH_ENV = "JARVIS_WEB_SEARCH"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="jarvis",
        description="Jarvis, your personal AI companion.",
        epilog=(
            "Examples:\n"
            "  jarvis                      start an interactive session\n"
            "  jarvis --tui                the same, as a full-screen terminal interface\n"
            '  jarvis "calculate 21 * 2"   ask one question and exit\n'
            '  echo "what is the time?" | jarvis\n'
            '  jarvis "who invented the telephone?"\n'
            "                              look up what Jarvis does not know online\n"
            "  jarvis --web-search off     stay offline (or JARVIS_WEB_SEARCH=off)\n"
            '  jarvis --speak --voice Daniel --rate 200 "hello"\n'
            "                              speak replies with a chosen voice and rate\n"
            "  jarvis --check-reminders    show what is due and exit, for cron\n"
            "  jarvis --listen             talk instead of typing (needs JARVIS_STT_COMMAND)\n"
            "  jarvis --list-skills\n"
            "  NO_COLOR=1 jarvis           plain output (or --color never)\n"
            "\nInside a session, type 'help' for the skill list, 'help <topic>' to\n"
            "filter it, and 'exit' (or Ctrl-D) to leave."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "message",
        nargs="*",
        help=(
            "Message to send to Jarvis. Omit it to start an interactive session, "
            "or pipe the message in on standard input."
        ),
    )
    parser.add_argument(
        "--memory",
        default=str(DEFAULT_MEMORY_PATH),
        help=f"Path to the memory file (default: {DEFAULT_MEMORY_PATH}).",
    )
    parser.add_argument(
        "--no-memory",
        action="store_true",
        help="Run without persisting anything to disk.",
    )
    parser.add_argument(
        "--speak",
        action="store_true",
        help="Also read every reply aloud with the system text to speech voice.",
    )
    parser.add_argument(
        "--voice",
        default=None,
        help=(
            "Text to speech voice to speak with, such as 'Daniel' (say) or 'en-gb' "
            "(espeak). Defaults to your 'set your voice to ...' choice, then "
            "$JARVIS_TTS_VOICE. Say 'list voices' to see the installed ones."
        ),
    )
    parser.add_argument(
        "--rate",
        default=None,
        help=(
            f"Speaking rate in words per minute ({MIN_RATE}-{MAX_RATE}). Defaults to "
            "your 'set your speech rate to ...' choice, then $JARVIS_TTS_RATE."
        ),
    )
    parser.add_argument(
        "--tui",
        action="store_true",
        help=(
            "Open the interactive session as a full-screen terminal interface, with "
            "suggestions as you type, Tab completion and a scrollable conversation. "
            "Falls back to the plain prompt where the terminal cannot show it."
        ),
    )
    parser.add_argument(
        "--list-skills",
        action="store_true",
        help="Print every skill with an example and exit.",
    )
    parser.add_argument(
        "--listen",
        action="store_true",
        help=(
            f"Talk instead of typing, through the speech-to-text program in "
            f"${listen.COMMAND_ENV_VAR}. Needs ${listen.ENABLE_ENV_VAR}=1; with "
            f"${listen.WAKE_ENV_VAR} set, only what follows that word is answered."
        ),
    )
    parser.add_argument(
        "--check-reminders",
        action="store_true",
        help="Show the reminders and the briefing that are due now, then exit.",
    )
    parser.add_argument(
        "--install-skill",
        metavar="PATH",
        help=(
            "Install a skill from a Python file or package folder. It runs with your "
            "own rights, so only install code you trust."
        ),
    )
    parser.add_argument(
        "--remove-skill", metavar="NAME", help="Remove a skill installed with --install-skill."
    )
    parser.add_argument(
        "--color",
        "--colour",
        choices=COLOR_MODES,
        default="auto",
        help=(
            "Colour prompts and headings: 'auto' (default) only on an interactive "
            "terminal and never when NO_COLOR is set, 'always', or 'never'."
        ),
    )
    parser.add_argument(
        "--web-search",
        choices=websearch.MODES,
        default=None,
        help=(
            "When to search the web: 'auto' (default) also looks up questions no "
            "skill can answer, 'manual' only when you ask ('search the web for "
            f"...'), 'off' never. Defaults to ${WEB_SEARCH_ENV} when that is set."
        ),
    )
    parser.add_argument("--version", action="version", version=f"jarvis {__version__}")
    return parser


def _web_search_mode(args: argparse.Namespace, parser: argparse.ArgumentParser) -> str:
    if args.web_search:
        return args.web_search
    value = os.environ.get(WEB_SEARCH_ENV, "").strip().lower()
    if not value:
        return "auto"
    if value not in websearch.MODES:
        parser.error(
            f"{WEB_SEARCH_ENV} must be one of {', '.join(websearch.MODES)}, not '{value}'"
        )
    return value


def _voice_flags(args: argparse.Namespace, parser: argparse.ArgumentParser) -> dict:
    flags = {}
    try:
        if args.voice is not None:
            flags["name"] = validate_voice_name(args.voice)
        if args.rate is not None:
            flags["rate"] = validate_rate(args.rate)
    except SpeechError as exc:
        parser.error(str(exc))
    return flags


def _say_aloud(reply: str, style: Style, memory: Memory) -> None:
    try:
        speak(reply, settings=voice_settings(memory))
    except SpeechError as exc:
        print(style.note(f"(speech unavailable: {exc})"))


def _manage_skills(args: argparse.Namespace) -> int:
    try:
        if args.install_skill:
            print(plugins.install(args.install_skill))
        else:
            print(plugins.remove(args.remove_skill))
    except (plugins.PluginError, OSError) as exc:
        print(f"jarvis: {exc}", file=sys.stderr)
        return 1
    return 0


def _typed_so_far() -> str:
    try:
        import readline
    except ImportError:  # pragma: no cover - Windows
        return ""
    return readline.get_line_buffer()


def _listen(assistant: Assistant, style: Style, say, wait_for_speech=lambda: None) -> int:
    """Answer what is heard until the user says "exit" or presses Ctrl-C."""

    awake = False
    while True:
        wait_for_speech()
        started = time.monotonic()
        try:
            heard = listen.transcribe()
        except listen.ListenError as exc:
            print(style.note(str(exc)))
            return 1
        asked = heard if awake else listen.after_wake_word(heard)
        awake = bool(heard) and asked == ""
        if not asked:
            # A program that returns at once must not keep the computer busy.
            time.sleep(max(0.0, 0.5 - (time.monotonic() - started)))
            continue
        print(style.note(f"(heard: {asked})"))
        if asked.strip(" .!").lower() in EXIT_COMMANDS | {"stop listening", "goodbye"}:
            return 0
        reply = assistant.respond(asked)
        print(style.reply(reply), flush=True)
        say(reply)


def _list_skills(style: Style, registry: SkillRegistry) -> int:
    for skill in registry:
        example = skill.examples[0] if skill.examples else None
        print(style.skill_entry(skill.name, skill.description, example))
    return 0


def _piped_lines() -> List[str]:
    """Return the lines piped in on standard input, if any."""

    if sys.stdin is None or sys.stdin.isatty():
        return []
    try:
        data = sys.stdin.read()
    except (OSError, ValueError):  # pragma: no cover - closed or unreadable stdin
        return []
    return [line.strip() for line in data.splitlines() if line.strip()]


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    web_search = _web_search_mode(args, parser)
    style = Style.for_stream(sys.stdout, args.color)
    if args.install_skill or args.remove_skill:
        return _manage_skills(args)

    notes = Style.for_stream(sys.stderr, args.color)

    def notify(text: str) -> None:
        # Progress goes to stderr so piped replies stay clean.
        print(notes.note(text), file=sys.stderr, flush=True)

    registry = build_default_registry()
    for problem in plugins.register(registry):
        notify(f"({problem})")
    if args.list_skills:
        return _list_skills(style, registry)

    voice_flags = _voice_flags(args, parser)
    memory = Memory(None if args.no_memory else args.memory)
    if voice_flags:
        # The flags only last for this run; they are never written to disk.
        memory.set_session(VOICE_SESSION_KEY, voice_flags)

    if args.check_reminders:
        assistant = Assistant(registry, memory, web_search=web_search, notify=notify)
        for notice in chain.from_iterable(iter(assistant.due_notices, [])):
            print(style.highlight(notice))
        return 0

    piped = [] if args.message or args.listen else _piped_lines()
    message = " ".join(args.message) if args.message else ""
    if len(piped) == 1:
        message = piped.pop()
    if args.tui and not message:
        from jarvis import tui

        reason = tui.unavailable_reason()
        if reason is None:
            tui.run(
                memory,
                web_search=web_search,
                speak=args.speak,
                color=style.enabled,
                registry=registry,
            )
            print(style.reply("Goodbye."))
            return 0
        notify(f"(the full-screen interface is not available: {reason}; using the plain prompt)")

    assistant = Assistant(registry, memory, web_search=web_search, notify=notify)
    if message:
        reply = assistant.respond(message)
        print(style.highlight(reply))
        if args.speak:
            _say_aloud(reply, style, memory)
        return 0

    def prepare_speech(text: str):
        settings = voice_settings(memory)

        def deliver() -> None:
            speak(text, settings=settings)

        return deliver

    def ticker(show, *, live: bool = True) -> Ticker:
        return Ticker(
            assistant.due_reminders if live else lambda: [],
            show,
            slow_check=assistant.due_briefing if live else None,
            copies=(assistant.notify_desktop,) if live else (),
            spoken=prepare_speech if args.speak else None,
        )

    banner = style.banner(__version__)
    if banner:
        print(banner)
    print(style.greeting(assistant.greet()))
    if args.listen:
        with ticker(lambda text: print(style.reply(text), flush=True)) as reminding:
            try:
                status = _listen(assistant, style, reminding.say, reminding.wait_for_speech)
            except KeyboardInterrupt:
                print()
                status = 0
        print(style.reply("Goodbye."))
        return status

    def announce(text: str) -> None:
        # The user may be typing, so show the prompt and their words again.
        prompt = style.prompt().replace("\001", "").replace("\002", "")
        print(f"\n{style.reply(text)}\n{prompt}{_typed_so_far()}", end="", flush=True)

    # Piped sessions stay predictable: reminders wait for a real one.
    live = not piped and sys.stdin is not None and sys.stdin.isatty()
    if live:
        try:
            import readline  # noqa: F401
        except ImportError:  # pragma: no cover - Windows
            pass
    reminding = ticker(announce, live=live) if live or args.speak else nullcontext()
    if live:
        for notice in assistant.due_reminders():
            print(style.reply(notice), flush=True)
            reminding.send_copies(notice)
    with reminding as running_ticker:
        piped_session = bool(piped)
        while True:
            try:
                message = piped.pop(0) if piped else input(style.prompt())
            except EOFError:
                print()
                break
            except KeyboardInterrupt:
                print("\n" + style.note("(press Ctrl-D or type 'exit' to leave)"))
                continue
            if message.strip().lower() in EXIT_COMMANDS:
                break
            try:
                reply = assistant.respond(message)
            except KeyboardInterrupt:
                print("\n" + style.note("(cancelled)"))
                continue
            print(style.reply(reply), flush=True)
            if running_ticker is not None:
                if piped_session:
                    # Piped sessions may outlast the bounded queue.  Waiting
                    # only when it is full keeps screen and text output
                    # independent while preventing silent speech drops.
                    running_ticker.wait_for_speech_capacity()
                running_ticker.say(reply)
        if piped_session and running_ticker is not None:
            running_ticker.wait_for_speech()
    print(style.reply("Goodbye."))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
