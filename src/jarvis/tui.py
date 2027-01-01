"""A full-screen terminal interface for Jarvis: ``jarvis --tui``.

The screen is painted with :mod:`curses` from the standard library, but
nearly everything else lives in :class:`App`, which knows nothing about
curses. ``App`` takes key names such as ``"enter"``, ``"tab"`` or ``"a"``,
asks the assistant for replies on a worker thread so typing never freezes,
and describes the screen as a :class:`Frame`: rows of ``(text, style)``
segments plus a cursor position. :func:`run` only reads keys and paints
frames, so the interface can be tested without a terminal.
"""

from __future__ import annotations

import itertools
import locale
import os
import queue
import re
import signal
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from jarvis import __version__, speech
from jarvis.assistant import Assistant
from jarvis.cli import EXIT_COMMANDS
from jarvis.memory import Memory
from jarvis.skills import Skill, SkillRegistry, voice_settings
from jarvis.style import _EXAMPLE_LINE, _QUOTED, _SKILL_LINE, _can_encode
from jarvis.ticker import Ticker

Segment = Tuple[str, str]
Row = List[Segment]

PLAIN = "plain"
#: Cells taken by the ``jarvis ›`` and ``you ›`` labels.
GUTTER = 9
#: Cells taken by the suggestions panel, which appears from ``WIDE`` cells.
SIDEBAR = 34
WIDE = 104
MIN_WIDTH = 30
MIN_HEIGHT = 7


@dataclass(frozen=True)
class Glyphs:
    """The symbols the interface draws with."""

    mark: str
    dot: str
    prompt: str
    ellipsis: str
    rule: str
    bar: str
    tee: str
    up: str
    down: str
    arrows: str
    spinner: Tuple[str, ...]


UNICODE = Glyphs(
    mark="\u25c6",
    dot="\u00b7",
    prompt="\u203a",
    ellipsis="\u2026",
    rule="\u2500",
    bar="\u2502",
    tee="\u2534",
    up="\u2191",
    down="\u2193",
    arrows="\u2191\u2193",
    spinner=tuple("\u280b\u2819\u2839\u2838\u283c\u2834\u2826\u2827\u2807\u280f"),
)
ASCII = Glyphs(
    mark="*",
    dot="-",
    prompt=">",
    ellipsis="...",
    rule="-",
    bar="|",
    tee="+",
    up="^",
    down="v",
    arrows="Up/Down",
    spinner=("|", "/", "-", "\\"),
)
_UNICODE_SAMPLE = "".join(
    [UNICODE.mark, UNICODE.dot, UNICODE.prompt, UNICODE.ellipsis, UNICODE.rule]
    + [UNICODE.bar, UNICODE.tee, UNICODE.up, UNICODE.down, *UNICODE.spinner]
)

# --- text measuring -------------------------------------------------------

_ZERO_WIDTH = frozenset("\u200b\u200c\u200d\u2060\ufeff")


def char_width(char: str) -> int:
    """How many terminal cells ``char`` takes: 0, 1 or 2."""

    if char in _ZERO_WIDTH or unicodedata.combining(char):
        return 0
    if unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def cell_width(text: str) -> int:
    """How many terminal cells ``text`` takes."""

    if text.isascii():
        return len(text)
    return sum(char_width(char) for char in text)


def clip(text: str, width: int) -> str:
    """The longest start of ``text`` that fits in ``width`` cells."""

    used = 0
    for index, char in enumerate(text):
        used += char_width(char)
        if used > width:
            return text[:index]
    return text


def fit(text: str, width: int, ellipsis: str = UNICODE.ellipsis) -> str:
    """Cut ``text`` to ``width`` cells, ending with ``ellipsis`` when cut."""

    if width <= 0:
        return ""
    if cell_width(text) <= width:
        return text
    room = width - cell_width(ellipsis)
    if room <= 0:
        return clip(text, width)
    return clip(text, room).rstrip() + ellipsis


_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])?")
_CONTROLS = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def clean(text: str) -> str:
    """Make ``text`` safe to paint: no escape sequences, controls or tabs.

    Replies can quote web pages, so anything that could move the cursor or
    restyle the terminal is removed before it reaches the screen.
    """

    text = _ESCAPES.sub("", text)
    for separator in ("\r\n", "\r", "\u2028", "\u2029"):
        text = text.replace(separator, "\n")
    return _CONTROLS.sub("", text.expandtabs(4))


def _width(row: Sequence[Segment]) -> int:
    return sum(cell_width(text) for text, _ in row)


def clip_segments(row: Sequence[Segment], width: int) -> Row:
    """The start of ``row`` that fits in ``width`` cells."""

    out: Row = []
    used = 0
    for text, style in row:
        size = cell_width(text)
        if used + size <= width:
            out.append((text, style))
            used += size
            continue
        part = clip(text, width - used)
        if part:
            out.append((part, style))
        break
    return out


def _pad(row: Sequence[Segment], width: int) -> Row:
    """``row`` cut or padded with spaces to exactly ``width`` cells."""

    out = [segment for segment in clip_segments(row, max(0, width)) if segment[0]]
    used = _width(out)
    if used < width:
        out.append((" " * (width - used), PLAIN))
    return out


def _merge(cells: Iterable[Tuple[str, str]]) -> Row:
    return [
        ("".join(char for char, _ in group), style)
        for style, group in itertools.groupby(cells, key=lambda cell: cell[1])
    ]


def wrap_segments(segments: Sequence[Segment], width: int, indent: int = 0) -> List[Row]:
    """Word-wrap one line of styled text into rows of at most ``width`` cells.

    Continuation rows start with ``indent`` spaces (at most half the width)
    instead of the spaces that were broken at, words longer than a row are
    split, and an empty line still gives one empty row.
    """

    width = max(1, width)
    indent = max(0, min(indent, width // 2))
    cells = [(char, style) for text, style in segments for char in text]
    rows: List[List[Tuple[str, str]]] = [[]]
    start = used = 0
    pending_break = False

    def new_row() -> None:
        nonlocal start, used
        rows.append([(" ", PLAIN)] * indent)
        start = used = indent

    for is_space, group in itertools.groupby(cells, key=lambda cell: cell[0] == " "):
        token = list(group)
        if is_space:
            if len(rows) > 1 and used == start:
                continue
            if used + len(token) <= width:
                rows[-1].extend(token)
                used += len(token)
            else:
                pending_break = True
            continue
        size = sum(char_width(char) for char, _ in token)
        if pending_break or (used + size > width and used > start):
            new_row()
        pending_break = False
        if used + size <= width:
            rows[-1].extend(token)
            used += size
            continue
        for char, style in token:
            size = char_width(char)
            if size > width - start:
                char, size = "?", 1
            if used + size > width:
                new_row()
            rows[-1].append((char, style))
            used += size
    return [_merge(row) for row in rows]


# --- styling replies ------------------------------------------------------

_URL = re.compile(r"https?://[^\s<>\"']+")
_BULLET = re.compile(r"\s*(?:[-*\u2022]|\d{1,3}[.)])\s+(?=\S)")


def _hanging_indent(line: str) -> int:
    bullet = _BULLET.match(line)
    if bullet:
        return cell_width(bullet.group(0))
    return len(line) - len(line.lstrip(" "))


def _trim_url(url: str) -> str:
    url = url.rstrip(".,;:!?'\"")
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1].rstrip(".,;:!?")
    return url


def _with_links(line: str) -> Row:
    out: Row = []
    last = 0
    for found in _URL.finditer(line):
        url = _trim_url(found.group(0))
        if len(url) <= len("https://"):
            continue
        if found.start() > last:
            out.append((line[last : found.start()], PLAIN))
        out.append((url, "link"))
        last = found.start() + len(url)
    if last < len(line) or not out:
        out.append((line[last:], PLAIN))
    return out


def _reply_segments(line: str) -> Row:
    skill = _SKILL_LINE.match(line)
    if skill:
        return [(skill.group(1), PLAIN), (skill.group(2), "skill"), (skill.group(3), PLAIN)]
    example = _EXAMPLE_LINE.match(line)
    if example:
        return [(example.group(1), PLAIN), (example.group(2), "dim")]
    return _with_links(line)


def _greeting_segments(line: str) -> Row:
    out: Row = []
    last = 0
    for found in _QUOTED.finditer(line):
        out.append((line[last : found.start() + 1], PLAIN))
        out.append((found.group(1), "command"))
        last = found.end() - 1
    out.append((line[last:], PLAIN))
    return [segment for segment in out if segment[0]]


# --- suggestions ----------------------------------------------------------

#: Shown before anything is typed; each must be an example of a skill.
STARTERS = (
    "what is the time?",
    "weather in Paris",
    "convert 10 km to miles",
    "calculate 21 * 2",
    "write a poem about the sea",
    "draw a cat",
    "UK take-home on £50,000",
    "what happened in 1969?",
    "fingerspell Charles",
    "tell me a joke",
)
#: Never offered as suggestions, so a stray Tab and Enter cannot send a
#: message, place a call, start a cloud session, capture audio, use the computer
#: or overwrite or delete what Jarvis remembers. Crisis support answers whenever
#: it is needed, but is not something to suggest. Every skill still answers when typed.
NOT_SUGGESTED = frozenset(
    {
        "crisis-support",
        "listen",
        "signal-message",
        "home-assistant",
        "contacts",
        "home-location",
        "briefing",
        "emergency-share",
        "emergency-text",
        "emergency-call",
        "answer",
        "computer-use",
        "clear-mood-history",
        "forget-name",
        "clear-knowledge-sources",
        "delete-note",
        "edit-note",
        "clear-notes",
    }
)
_WORD = re.compile(r"\w+")


@dataclass(frozen=True)
class Suggestion:
    """Something to ask, and the skill that answers it."""

    example: str
    skill: str
    description: str


def suggest(skills: Iterable[Skill], text: str, limit: int = 8) -> List[Suggestion]:
    """Up to ``limit`` things to ask, given what has been typed so far.

    With nothing typed these are :data:`STARTERS`. Otherwise examples that
    begin with the text come first, then one example from every skill whose
    name, description or examples mention each typed word: skills with an
    example that mentions them all, then skills named for them, then the rest.
    """

    usable = [skill for skill in skills if skill.name not in NOT_SUGGESTED and skill.examples]
    query = " ".join(text.split()).lower()
    found: List[Suggestion] = []
    seen = {query}

    def add(skill: Skill, example: str) -> None:
        if example.lower() not in seen:
            seen.add(example.lower())
            found.append(Suggestion(example, skill.name, skill.description))

    if not query:
        owners = {example: skill for skill in usable for example in skill.examples}
        for example in STARTERS:
            if example in owners:
                add(owners[example], example)
        return found[:limit]
    for skill in usable:
        for example in skill.examples:
            if example.lower().startswith(query):
                add(skill, example)
    words = _WORD.findall(query)
    if words:

        def mentions(text: str) -> bool:
            tokens = _WORD.findall(text.lower())
            return all(any(token.startswith(word) for token in tokens) for word in words)

        ranked = []
        for skill in usable:
            name = skill.name.replace("-", " ")
            if not mentions(" ".join([name, skill.description, *skill.examples])):
                continue
            examples = [example for example in skill.examples if mentions(example)]
            if examples:
                ranked.append((0, skill, examples[0]))
            elif mentions(name):
                ranked.append((1, skill, skill.examples[0]))
            else:
                pick = next((e for e in skill.examples if words[0] in e.lower()), skill.examples[0])
                ranked.append((2, skill, pick))
        for _, skill, example in sorted(ranked, key=lambda entry: entry[0]):
            add(skill, example)
    return found[:limit]


# --- the input line -------------------------------------------------------


class LineEditor:
    """A one-line text editor with readline-style keys and history."""

    def __init__(self) -> None:
        self.text = ""
        self.cursor = 0
        self.history: List[str] = []
        self._browsing: Optional[int] = None
        self._draft = ""
        self._offset = 0

    def set(self, text: str) -> None:
        """Replace the text and put the cursor at the end."""

        self._browsing = None
        self._show(text)

    def _show(self, text: str) -> None:
        self.text = text
        self.cursor = len(text)

    def _edit(self, text: str, cursor: int) -> None:
        self._browsing = None
        self.text = text
        self.cursor = cursor

    def insert(self, chars: str) -> None:
        self._edit(
            self.text[: self.cursor] + chars + self.text[self.cursor :], self.cursor + len(chars)
        )

    def backspace(self) -> None:
        if self.cursor:
            self._edit(self.text[: self.cursor - 1] + self.text[self.cursor :], self.cursor - 1)

    def delete(self) -> None:
        if self.cursor < len(self.text):
            self._edit(self.text[: self.cursor] + self.text[self.cursor + 1 :], self.cursor)

    def left(self) -> None:
        self.cursor = max(0, self.cursor - 1)

    def right(self) -> None:
        self.cursor = min(len(self.text), self.cursor + 1)

    def home(self) -> None:
        self.cursor = 0

    def end(self) -> None:
        self.cursor = len(self.text)

    def kill_start(self) -> None:
        self._edit(self.text[self.cursor :], 0)

    def kill_end(self) -> None:
        self._edit(self.text[: self.cursor], self.cursor)

    def kill_word(self) -> None:
        start = self.cursor
        while start and self.text[start - 1] == " ":
            start -= 1
        while start and self.text[start - 1] != " ":
            start -= 1
        self._edit(self.text[:start] + self.text[self.cursor :], start)

    def remember(self, text: str) -> None:
        """Add ``text`` to the history and empty the line."""

        if text and (not self.history or self.history[-1] != text):
            self.history.append(text)
        self.set("")

    def previous(self) -> None:
        if not self.history:
            return
        if self._browsing is None:
            self._draft = self.text
            self._browsing = len(self.history)
        if self._browsing:
            self._browsing -= 1
            self._show(self.history[self._browsing])

    def next(self) -> None:
        if self._browsing is None:
            return
        self._browsing += 1
        if self._browsing < len(self.history):
            self._show(self.history[self._browsing])
        else:
            self._browsing = None
            self._show(self._draft)

    def view(self, width: int) -> Tuple[str, int]:
        """The part of the text to show in ``width`` cells, and the cursor column."""

        width = max(1, width)
        if cell_width(self.text) < width:
            self._offset = 0
        else:
            self._offset = min(self._offset, self.cursor)
            while cell_width(self.text[self._offset : self.cursor]) > width - 1:
                self._offset += 1
        shown = clip(self.text[self._offset :], width)
        return shown, cell_width(self.text[self._offset : self.cursor])


# --- the application ------------------------------------------------------


@dataclass
class Entry:
    """One message in the conversation.

    ``role`` is ``you``, ``jarvis``, ``greeting``, ``note`` or ``error``.
    A reply is revealed over ``duration`` seconds from ``started``.
    """

    role: str
    text: str
    started: float = 0.0
    duration: float = 0.0


@dataclass
class Frame:
    """What the screen shows: rows of styled segments and the cursor."""

    rows: List[Row]
    cursor: Optional[Tuple[int, int]] = None

    def lines(self) -> List[str]:
        return ["".join(text for text, _ in row) for row in self.rows]

    def text(self) -> str:
        return "\n".join(self.lines())


def coalesce_paste(keys: Sequence[str]) -> List[str]:
    """Treat a burst of typed text as a paste: newlines and tabs become spaces.

    This is a fallback for terminals that do not mark pastes. A final Enter
    still sends the line.
    """

    keys = list(keys)
    if sum(1 for key in keys if len(key) == 1) < 2:
        return keys
    last = len(keys) - 1
    return [
        " " if key == "tab" or (key == "enter" and index < last) else key
        for index, key in enumerate(keys)
    ]


_EDITOR_KEYS = {
    "backspace": "backspace",
    "delete": "delete",
    "left": "left",
    "right": "right",
    "home": "home",
    "end": "end",
    "ctrl-a": "home",
    "ctrl-e": "end",
    "ctrl-b": "left",
    "ctrl-f": "right",
    "ctrl-u": "kill_start",
    "ctrl-k": "kill_end",
    "ctrl-w": "kill_word",
}


class App:
    """The terminal interface, independent of how it is painted.

    ``respond`` turns a message into a reply and runs on a worker thread, one
    message at a time; ``speak``, when given, reads each reply aloud there
    too. Feed keys to :meth:`key` or :meth:`keys`, call :meth:`poll` to pick
    up replies, and paint :meth:`frame`.

    With ``worker=False`` no thread is started: call :meth:`serve` on the
    thread that should answer instead. ``stop``, when given, is called when
    the message being answered is cancelled or the app is closed, and should
    interrupt that thread so it calls :meth:`raise_if_cancelled`, such as
    from a SIGINT handler.

    With ``ticking=True`` the screen wakes every second, so what another
    thread passes to :meth:`announce` shows without a key press.
    """

    def __init__(
        self,
        respond: Callable[[str], str],
        *,
        greeting: str = "",
        skills: Iterable[Skill] = (),
        version: str = __version__,
        memory_on: bool = True,
        web: str = "auto",
        speak: Optional[Callable[[str], None]] = None,
        unicode: bool = True,
        animate: bool = True,
        clock: Callable[[], float] = time.monotonic,
        worker: bool = True,
        stop: Optional[Callable[[], None]] = None,
        ticking: bool = False,
    ) -> None:
        self._respond = respond
        self._ticking = ticking
        self._speak = speak
        self._use_worker = worker
        self._stop = stop
        self.skills = tuple(skills)
        self.version = version
        self.memory_on = memory_on
        self.web = web
        self.glyphs = UNICODE if unicode else ASCII
        self.animate = animate
        self._clock = clock
        self.editor = LineEditor()
        self.entries: List[Entry] = []
        self.running = True
        #: Set when the whole screen should be repainted, such as after Ctrl-L.
        self.repaint = False
        self._requests: "queue.Queue[Optional[Tuple[int, str]]]" = queue.Queue()
        self._events: "queue.Queue[Tuple[str, Optional[int], str]]" = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        self._working_on: Optional[int] = None
        self._interruptible: Optional[int] = None
        self._closed = False
        self._lock = threading.Lock()
        self._cancelled: set = set()
        self._next_id = 0
        self._pending: Optional[int] = None
        self._pending_since = 0.0
        self._unfinished = 0
        self._revealing: List[Entry] = []
        self._flash: Optional[Tuple[str, str]] = None
        self._cycle: Optional[Tuple[str, List[Suggestion], int]] = None
        self._suggested: Optional[Tuple[str, List[Suggestion]]] = None
        self._scroll = 0
        self._anchor: Optional[int] = None
        self._anchor_row: Optional[int] = None
        self._view = (0, 0, 1)
        self._rows_cache: Dict[Tuple[int, int], List[Row]] = {}
        if greeting:
            self._add("greeting", greeting)

    # -- talking to the assistant --

    @property
    def busy(self) -> bool:
        """Whether a reply is on its way."""

        return self._pending is not None

    def notify(self, text: str) -> None:
        """Show a progress note from a skill; safe to call from any thread."""

        self._events.put(("note", self._working_on, text))

    def announce(self, text: str) -> None:
        """Show something Jarvis says unasked, such as a reminder, from any thread."""

        self._events.put(("jarvis", None, text))

    def take_pending_announcements(self) -> List[str]:
        """Take announcements still queued after the screen has stopped."""

        pending = []
        while True:
            try:
                kind, _, text = self._events.get_nowait()
            except queue.Empty:
                return pending
            if kind == "jarvis":
                pending.append(text)

    def close(self) -> None:
        """Stop answering: what is under way is cancelled and :meth:`serve` returns."""

        self._closed = True
        if self._stop is not None and self._working_on is not None:
            self._stop()
        self._requests.put(None)
        self._worker = None

    def serve(self) -> None:
        """Answer messages on this thread, one at a time, until :meth:`close`."""

        while True:
            request = self._requests.get()
            if request is None:
                return
            ident, text = request
            self._working_on = ident
            try:
                if not self._closed and not self._is_cancelled(ident):
                    self._answer(ident, text)
            finally:
                self._working_on = None
                self._events.put(("done", ident, ""))

    def raise_if_cancelled(self) -> None:
        """Raise KeyboardInterrupt if the message being answered was cancelled.

        This is for a signal handler on the thread running :meth:`serve`. It
        only raises while ``respond`` or ``speak`` runs, at most once for each.
        """

        ident = self._interruptible
        if ident is not None and (self._closed or ident in self._cancelled):
            self._interruptible = None
            raise KeyboardInterrupt

    def _call(self, ident: int, function: Callable[[str], Any], argument: str) -> Any:
        self._interruptible = ident
        try:
            self.raise_if_cancelled()
            return function(argument)
        finally:
            self._interruptible = None

    def _answer(self, ident: int, text: str) -> None:
        try:
            reply = self._call(ident, self._respond, text)
        except KeyboardInterrupt:  # cancelled
            return
        except Exception as exc:  # a failing skill must not take the screen down
            self._events.put(("error", ident, f"(something went wrong: {exc})"))
            return
        self._events.put(("reply", ident, reply))
        if self._speak is not None:
            try:
                self._call(ident, self._speak, reply)
            except KeyboardInterrupt:
                pass
            except Exception as exc:
                self._events.put(("note", ident, f"(speech unavailable: {exc})"))

    def _is_cancelled(self, ident: Optional[int]) -> bool:
        with self._lock:
            return ident in self._cancelled

    def poll(self) -> bool:
        """Show whatever the worker has finished; True when anything changed."""

        changed = False
        while True:
            try:
                kind, ident, text = self._events.get_nowait()
            except queue.Empty:
                return changed
            changed = True
            if kind == "done":
                self._unfinished -= 1
                if ident == self._pending:
                    self._pending = None
                continue
            if self._is_cancelled(ident):
                continue
            if kind == "reply":
                self._add("jarvis", text, reveal=True)
            else:
                self._add(kind, text)

    def settle(self, timeout: float = 10.0) -> bool:
        """Wait for every request to finish; False if ``timeout`` ran out."""

        deadline = time.monotonic() + timeout
        while True:
            self.poll()
            if not self._unfinished:
                self._finish_reveals()
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)

    def timeout(self) -> Optional[float]:
        """Seconds to wait for a key before repainting, or None to wait for ever."""

        if self._still_revealing():
            return 0.03
        if self.busy:
            return 0.08
        if self._unfinished:
            return 0.15
        return 1.0 if self._ticking else None

    def submit(self, text: str) -> None:
        """Send ``text`` as if it had been typed and Enter pressed."""

        self.editor.set(text)
        self.key("enter")

    # -- keys --

    def keys(self, names: Iterable[str]) -> None:
        """Handle a batch of keys that arrived together."""

        for name in coalesce_paste(list(names)):
            if not self.running:
                return
            self.key(name)

    def key(self, name: str) -> None:
        """Handle one key: a character, or a name such as ``"enter"``."""

        if not name or not self.running or name == "resize":
            return
        self._flash = None
        revealing = self._finish_reveals()
        cycle = self._cycle
        if name not in ("tab", "shift-tab"):
            self._cycle = None
        if name == "escape":
            if cycle is not None:
                self.editor.set(cycle[0])
            elif not revealing and self._view[0]:
                self._anchor = None
                self._scroll = 0
        elif name == "enter":
            self._send()
        elif name in ("tab", "shift-tab"):
            self._complete(1 if name == "tab" else -1)
        elif name == "ctrl-c":
            self._interrupt()
        elif name == "ctrl-d":
            if self.editor.text:
                self.editor.delete()
            else:
                self.running = False
        elif name == "ctrl-l":
            self._clear()
        elif name in ("up", "ctrl-p"):
            self.editor.previous()
        elif name in ("down", "ctrl-n"):
            self.editor.next()
        elif name in ("pageup", "pagedown"):
            self._page(1 if name == "pageup" else -1)
        elif name in _EDITOR_KEYS:
            getattr(self.editor, _EDITOR_KEYS[name])()
        elif len(name) == 1 and name.isprintable():
            self.editor.insert(name)

    def _send(self) -> None:
        text = self.editor.text.strip()
        if not text:
            return
        if text.lower() in EXIT_COMMANDS:
            self.running = False
            return
        if self.busy:
            self._flash = ("Still answering your last message; Ctrl-C cancels it", "dim")
            return
        self.editor.remember(text)
        self._add("you", text)
        self._anchor = len(self.entries) - 1
        self._scroll = 0
        self._next_id += 1
        self._pending = self._next_id
        self._pending_since = self._clock()
        self._unfinished += 1
        if self._worker is None and self._use_worker:
            self._worker = threading.Thread(target=self.serve, name="jarvis-tui", daemon=True)
            self._worker.start()
        self._requests.put((self._pending, text))

    def _interrupt(self) -> None:
        if self._pending is not None:
            with self._lock:
                self._cancelled.add(self._pending)
            if self._stop is not None and self._working_on is not None:
                self._stop()
            self._pending = None
            self._add("note", "(cancelled)")
        elif self.editor.text:
            self.editor.set("")
        else:
            self._flash = ("Press Ctrl-D or type 'exit' to leave", "dim")

    def _complete(self, step: int) -> None:
        if self._cycle is None:
            typed = self.editor.text
            found = self._suggestions(typed)
            if not found:
                self._flash = ("No suggestions here; 'help' lists everything I can do", "dim")
                return
            index = 0 if step > 0 else len(found) - 1
        else:
            typed, found, index = self._cycle
            index = (index + step) % len(found)
        self._cycle = (typed, found, index)
        self.editor.set(found[index].example)

    def _suggestions(self, text: str) -> List[Suggestion]:
        if self._suggested is None or self._suggested[0] != text:
            self._suggested = (text, suggest(self.skills, text, limit=12))
        return self._suggested[1]

    def _clear(self) -> None:
        self.entries = []
        self._revealing = []
        self._rows_cache.clear()
        self._anchor = None
        self._scroll = 0
        self.repaint = True

    def _page(self, direction: int) -> None:
        scroll, most, body = self._view
        self._anchor = None
        self._scroll = max(0, min(most, scroll + direction * max(1, body - 1)))

    # -- the conversation --

    def _add(self, role: str, text: str, reveal: bool = False) -> None:
        entry = Entry(role, clean(text))
        if reveal and self.animate:
            entry.started = self._clock()
            entry.duration = min(0.7, max(0.12, len(entry.text) / 1500))
            self._revealing.append(entry)
        self.entries.append(entry)

    def _still_revealing(self) -> bool:
        now = self._clock()
        self._revealing = [
            e for e in self._revealing if e.duration and now - e.started < e.duration
        ]
        return bool(self._revealing)

    def _finish_reveals(self) -> bool:
        """Show every reply in full; True if one was still being revealed."""

        was = self._still_revealing()
        for entry in self._revealing:
            entry.duration = 0.0
        self._revealing = []
        return was

    def _label(self, role: str) -> Row:
        name = {"you": "you", "jarvis": "jarvis", "greeting": "jarvis"}.get(role)
        if name is None:
            return [(" " * GUTTER, PLAIN)]
        text = f"{name} {self.glyphs.prompt}"
        style = "you" if name == "you" else "jarvis"
        return [(" " * (GUTTER - 1 - cell_width(text)), PLAIN), (text, style), (" ", PLAIN)]

    def _styled(self, role: str, line: str) -> Row:
        if role == "jarvis":
            return _reply_segments(line)
        if role == "greeting":
            return _greeting_segments(line)
        if role in ("note", "error"):
            return [(line, "dim" if role == "note" else "error")]
        return [(line, PLAIN)]

    def _entry_rows(self, index: int, entry: Entry, width: int) -> List[Row]:
        key = (index, width)
        if key not in self._rows_cache:
            label = self._label(entry.role)
            rows: List[Row] = []
            for line in entry.text.split("\n"):
                wrapped = wrap_segments(
                    self._styled(entry.role, line), width - GUTTER - 1, _hanging_indent(line)
                )
                for row in wrapped:
                    rows.append((label if not rows else [(" " * GUTTER, PLAIN)]) + row)
            self._rows_cache[key] = rows
        return self._rows_cache[key]

    def _transcript(self, width: int) -> List[Row]:
        now = self._clock()
        rows: List[Row] = [[]]
        self._anchor_row = None
        for index, entry in enumerate(self.entries):
            if entry.role == "you" and index:
                rows.append([])
            if index == self._anchor:
                self._anchor_row = len(rows)
            lines = self._entry_rows(index, entry, width)
            if entry.duration:
                progress = (now - entry.started) / entry.duration
                if progress >= 1:
                    entry.duration = 0.0
                else:
                    lines = _reveal(lines, progress)
            rows.extend(lines)
        if self.busy:
            spinner = self.glyphs.spinner
            tick = int((now - self._pending_since) / 0.08) if self.animate else 0
            rows.append(
                self._label("jarvis")
                + [
                    (spinner[tick % len(spinner)], "accent"),
                    (f" thinking{self.glyphs.ellipsis}", "dim"),
                ]
            )
        return rows

    def _place(self, total: int, body: int) -> Tuple[int, int, int]:
        """The first transcript row to show, rows hidden below, most scroll."""

        most = max(0, total - body)
        if self._anchor_row is not None:
            if total - self._anchor_row > body:
                return self._anchor_row, total - body - self._anchor_row, most
            return most, 0, most
        scroll = min(self._scroll, most)
        return most - scroll, scroll, most

    # -- painting --

    def _fit(self, text: str, width: int) -> str:
        return fit(text, width, self.glyphs.ellipsis)

    def frame(self, width: int, height: int) -> Frame:
        """Describe a ``width`` by ``height`` screen."""

        width, height = max(0, width), max(0, height)
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            return self._too_small(width, height)
        footer = height >= 10
        body = height - 3 - int(footer)
        side = SIDEBAR if width >= WIDE else 0
        main = width - side
        transcript = self._transcript(main)
        top, scroll, most = self._place(len(transcript), body)
        self._view = (scroll, most, body)
        shown = transcript[top : top + body]
        panel = self._sidebar(side, body) if side else []
        rows = [self._header(width)]
        for index in range(body):
            row = _pad(shown[index] if index < len(shown) else [], main)
            rows.append(row + panel[index] if panel else row)
        rows.append(self._status(width, scroll, main if side else None))
        line, column = self._input(width)
        rows.append(line)
        if footer:
            rows.append(self._footer(width))
        if self.glyphs is ASCII:
            rows = [_ascii(row) for row in rows]
        return Frame(rows, (body + 2, column))

    def _too_small(self, width: int, height: int) -> Frame:
        rows = [_pad([], width) for _ in range(height)]
        if width and height:
            message = self._fit("Make the window bigger", width)
            left = (width - cell_width(message)) // 2
            rows[height // 2] = _pad([(" " * left, PLAIN), (message, "dim")], width)
        return Frame(rows, None)

    def _header(self, width: int) -> Row:
        g = self.glyphs
        brand: Row = [(" ", PLAIN), (f"{g.mark} Jarvis", "brand"), (f" v{self.version}", "dim")]
        tagline: Row = [(f" {g.dot} your personal AI companion", "dim")]
        flags = [f"memory {'on' if self.memory_on else 'off'}", f"web {self.web}"]
        if self._speak is not None:
            flags.append("voice on")
        right: Row = [(f" {g.dot} ".join(flags) + " ", "dim")]
        for left, tail in ((brand + tagline, right), (brand, right)):
            if _width(left) + _width(tail) <= width:
                return _pad(left, width - _width(tail)) + tail
        return _pad(brand, width)

    def _sidebar(self, width: int, height: int) -> List[Row]:
        g = self.glyphs
        inner = width - 3
        typed = self.editor.text.strip()
        selected: Optional[int] = None
        if self._cycle is not None:
            _, found, selected = self._cycle
            title = "Suggestions"
        else:
            found = self._suggestions(self.editor.text)
            title = (
                "Suggestions"
                if typed and found
                else ("Try asking" if not typed else "No suggestions")
            )
        lines: List[Row] = [
            [(title, "title")] + ([(f" {len(found)}", "dim")] if typed and found else []),
            [],
        ]
        room = max(0, (height - 4) // 2)
        first = 0 if selected is None else max(0, selected - room + 1)
        for index in range(first, min(len(found), first + room)):
            item = found[index]
            example = self._fit(item.example, inner)
            if index == selected:
                lines.append([(example + " " * (inner - cell_width(example)), "selected")])
            else:
                lines.append([(example, PLAIN)])
            lines.append([(self._fit(f"  {item.skill}", inner), "dim")])
        if typed and not found:
            lines.append([(self._fit("Type 'help' to see everything", inner), "dim")])
        lines = lines[: max(0, height - 1)]
        lines += [[] for _ in range(height - 1 - len(lines))]
        if self._cycle is not None:
            hint = "Tab next  Esc undo"
        else:
            hint = "Tab to complete" if found else ""
        lines.append([(self._fit(hint, inner), "dim")] if hint else [])
        return [
            [(g.bar, "rule"), (" ", PLAIN)] + _pad(line, inner) + [(" ", PLAIN)]
            for line in lines[:height]
        ]

    def _status(self, width: int, scroll: int, junction: Optional[int]) -> Row:
        g = self.glyphs
        left: Row = []
        if self._flash is not None:
            left = [(f" {self._flash[0]} ", self._flash[1])]
        elif self._cycle is not None:
            _, found, index = self._cycle
            chosen = found[index]
            left = [
                (f" {index + 1}/{len(found)} ", "accent"),
                (f"{chosen.skill} {g.dot} {chosen.description} ", "dim"),
            ]
        right: Row = []
        if scroll:
            right = [(f" {g.down} {scroll} more {g.dot} Esc for latest ", "dim")]
        elif self.busy:
            right = [(" Ctrl-C cancel ", "dim")]
        room = width - 4
        if _width(right) > room:
            right = []
        left = clip_segments(left, room - _width(right))
        fill = room - _width(left) - _width(right)
        row = (
            [(g.rule * 2, "rule")]
            + left
            + [(g.rule * fill, "rule")]
            + right
            + [(g.rule * 2, "rule")]
        )
        if junction is not None:
            row = _set_cell(row, junction, g.rule, g.tee)
        return _pad(row, width)

    def _input(self, width: int) -> Tuple[Row, int]:
        label = self._label("you")
        room = max(1, width - GUTTER - 1)
        if not self.editor.text:
            hint = "Type your next message" if self.busy else "Ask Jarvis anything"
            return (
                _pad(label + [(self._fit(hint + self.glyphs.ellipsis, room), "dim")], width),
                GUTTER,
            )
        shown, column = self.editor.view(room)
        return _pad(label + [(shown, PLAIN)], width), GUTTER + column

    def _footer(self, width: int) -> Row:
        g = self.glyphs
        hints = [
            ("Enter", "send"),
            ("Tab", "complete"),
            (g.arrows, "history"),
            ("PgUp/PgDn", "scroll"),
            ("Ctrl-L", "clear"),
        ]
        right: Row = [("Ctrl-D", "key"), (" quit ", "dim")]
        room = width - _width(right)
        row: Row = [(" ", PLAIN)]
        for key, label in hints:
            piece: Row = [(key, "key"), (f" {label}", "dim")]
            if _width(row) + _width(piece) > room - 2:
                break
            row += piece + [("   ", PLAIN)]
        return _pad(_pad(row, room) + right, width)


def _reveal(rows: List[Row], progress: float) -> List[Row]:
    """The first ``progress`` (0 to 1) of the text in ``rows``, gutter included."""

    sizes = [max(0, _width(row) - GUTTER) for row in rows]
    budget = int(sum(sizes) * max(0.0, progress))
    shown: List[Row] = []
    for row, size in zip(rows, sizes):
        if budget >= size:
            shown.append(row)
            budget -= size
            continue
        shown.append(clip_segments(row, GUTTER + budget))
        break
    return shown


def _ascii(row: Row) -> Row:
    """``row`` with every other character shown as ``?`` in each cell it takes."""

    return [
        (
            (
                text
                if text.isascii()
                else "".join(c if c.isascii() else "?" * char_width(c) for c in text)
            ),
            style,
        )
        for text, style in row
    ]


def _set_cell(row: Row, column: int, expected: str, char: str) -> Row:
    """Replace the ``expected`` character at ``column`` with ``char``."""

    out: Row = []
    x = 0
    for text, style in row:
        size = cell_width(text)
        offset = column - x
        if (
            0 <= offset < size
            and cell_width(text[:offset]) == offset
            and text[offset : offset + 1] == expected
        ):
            out += [(text[:offset], style), (char, style), (text[offset + 1 :], style)]
        else:
            out.append((text, style))
        x += size
    return [segment for segment in out if segment[0]]


# --- curses ---------------------------------------------------------------


def unavailable_reason(stdin=None, stdout=None) -> Optional[str]:
    """Why the interface cannot run here, or None when it can."""

    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stdout if stdout is None else stdout
    try:
        import curses
    except ImportError:
        return "Python's curses module is missing (on Windows: pip install windows-curses)"
    for stream in (stdin, stdout):
        try:
            interactive = bool(stream.isatty())
        except (AttributeError, ValueError, OSError):
            interactive = False
        if not interactive:
            return "it needs an interactive terminal"
    term = os.environ.get("TERM", "")
    if term == "dumb":
        return "the terminal type 'dumb' cannot draw it"
    setupterm = getattr(curses, "setupterm", None)
    if setupterm is not None:
        try:
            setupterm(fd=stdout.fileno())
        except (curses.error, AttributeError, OSError, ValueError):
            return f"the terminal type '{term or 'unset'}' is not supported"
    return None


def run(
    memory: Memory,
    *,
    web_search: str = "auto",
    speak: bool = False,
    color: bool = False,
    registry: Optional[SkillRegistry] = None,
) -> int:
    """Run the interface until the user leaves, and return the exit status."""

    import curses

    try:
        locale.setlocale(locale.LC_CTYPE, "")
    except locale.Error:
        pass
    app: Optional[App] = None

    def notify(text: str) -> None:
        if app is not None:
            app.notify(text)

    def prepare_speech(text: str):
        settings = voice_settings(memory)

        def deliver() -> None:
            speech.speak(text, settings=settings)

        return deliver

    def say(reply: str) -> None:
        ticker.say(reply)

    assistant = Assistant(registry, memory, web_search=web_search, notify=notify)
    main = threading.current_thread()
    # Answering on the main thread lets Ctrl-C stop a skill with SIGINT, the
    # way it does at the plain prompt; no thread can be stopped otherwise.
    answer_here = main is threading.main_thread() and hasattr(signal, "pthread_kill")
    app = App(
        assistant.respond,
        greeting=assistant.greet(),
        skills=assistant.registry,
        memory_on=memory.path is not None,
        web=web_search,
        speak=say if speak else None,
        unicode=_can_encode(sys.stdout, _UNICODE_SAMPLE),
        worker=not answer_here,
        stop=(lambda: signal.pthread_kill(main.ident, signal.SIGINT)) if answer_here else None,
        ticking=True,
    )

    ticker = Ticker(
        assistant.due_reminders,
        app.announce,
        slow_check=assistant.due_briefing,
        copies=(assistant.notify_desktop,),
        spoken=prepare_speech if speak else None,
    )
    try:
        with ticker:
            if answer_here:
                _paint_elsewhere(curses, app, color)
                return 0
            try:
                curses.wrapper(_loop, app, color)
            finally:
                app.close()
    finally:
        for notice in app.take_pending_announcements():
            print(f"{assistant.name}: {clean(notice)}", flush=True)
    return 0


def _paint_elsewhere(curses, app: App, color: bool) -> None:  # pragma: no cover - needs a tty
    """Run the screen on another thread while this, the main thread, answers."""

    failed: List[BaseException] = []

    def interface() -> None:
        try:
            curses.wrapper(_loop, app, color)
        except BaseException as exc:
            failed.append(exc)
        finally:
            app.close()

    previous = signal.signal(signal.SIGINT, lambda signum, frame: app.raise_if_cancelled())
    screen = threading.Thread(target=interface, name="jarvis-tui")
    screen.start()
    # A resize has to wake the screen's thread, which may be waiting for a key.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGWINCH})
    try:
        app.serve()
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        screen.join()
        signal.signal(signal.SIGINT, previous)
    if failed:
        raise failed[0]


def _loop(stdscr, app: App, color: bool) -> None:  # pragma: no cover - needs a terminal
    import curses

    try:
        curses.raw()  # Ctrl-C and Ctrl-D arrive as keys rather than signals
    except curses.error:
        pass
    try:
        curses.set_escdelay(25)
    except (AttributeError, curses.error):
        pass
    stdscr.keypad(True)
    attrs = _attributes(curses, color)
    cursor: Optional[bool] = None
    decoder = KeyDecoder()
    try:
        sys.stdout.write("\x1b[?2004h")
        sys.stdout.flush()
        while app.running:
            try:
                app.poll()
                if app.repaint:
                    stdscr.clearok(True)
                    app.repaint = False
                height, width = stdscr.getmaxyx()
                cursor = _paint(curses, stdscr, app.frame(width, height), attrs, cursor)
                timeout = app.timeout()
                if decoder.pending == ["\x1b"] and not decoder.pasting:
                    timeout = min(timeout, 0.025) if timeout is not None else 0.025
                app.keys(_read_keys(curses, stdscr, timeout, decoder))
            except KeyboardInterrupt:
                app.key("ctrl-c")
    finally:
        sys.stdout.write("\x1b[?2004l")
        sys.stdout.flush()


def _attributes(curses, color: bool) -> Dict[str, int]:  # pragma: no cover - needs a terminal
    bold, dim = curses.A_BOLD, curses.A_DIM
    attrs = {
        PLAIN: curses.A_NORMAL,
        "brand": bold,
        "you": bold,
        "jarvis": bold,
        "skill": bold,
        "command": bold,
        "accent": bold,
        "error": bold,
        "key": bold,
        "title": bold,
        "dim": dim,
        "rule": dim,
        "link": curses.A_UNDERLINE,
        "selected": curses.A_REVERSE,
    }
    if not color or not curses.has_colors():
        return attrs
    try:
        curses.use_default_colors()
        background = -1
    except curses.error:
        background = curses.COLOR_BLACK
    pairs = {}
    for number, name in enumerate(("CYAN", "GREEN", "MAGENTA", "YELLOW", "RED"), start=1):
        try:
            curses.init_pair(number, getattr(curses, f"COLOR_{name}"), background)
        except curses.error:
            return attrs
        pairs[name.lower()] = curses.color_pair(number)
    attrs.update(
        {
            "brand": pairs["cyan"] | bold,
            "jarvis": pairs["cyan"] | bold,
            "accent": pairs["cyan"] | bold,
            "you": pairs["green"] | bold,
            "skill": pairs["magenta"] | bold,
            "command": pairs["yellow"] | bold,
            "error": pairs["red"] | bold,
            "link": pairs["cyan"] | curses.A_UNDERLINE,
            "selected": pairs["cyan"] | curses.A_REVERSE,
        }
    )
    return attrs


def _paint(
    curses, stdscr, frame: Frame, attrs: Dict[str, int], cursor: Optional[bool]
) -> bool:  # pragma: no cover
    stdscr.erase()
    for y, row in enumerate(frame.rows):
        x = 0
        for text, style in row:
            if text:
                try:
                    stdscr.addstr(y, x, text, attrs.get(style, curses.A_NORMAL))
                except curses.error:
                    pass  # the bottom-right cell, or a window that shrank mid-paint
            x += cell_width(text)
    visible = frame.cursor is not None
    if visible != cursor:
        try:
            curses.curs_set(1 if visible else 0)
        except curses.error:
            pass
    if frame.cursor is not None:
        try:
            stdscr.move(*frame.cursor)
        except curses.error:
            pass
    stdscr.noutrefresh()
    curses.doupdate()
    return visible


_CHAR_KEYS = {
    "\n": "enter",
    "\r": "enter",
    "\t": "tab",
    "\x7f": "backspace",
    "\x08": "backspace",
    "\x1b": "escape",
    "\x01": "ctrl-a",
    "\x02": "ctrl-b",
    "\x03": "ctrl-c",
    "\x04": "ctrl-d",
    "\x05": "ctrl-e",
    "\x06": "ctrl-f",
    "\x0b": "ctrl-k",
    "\x0c": "ctrl-l",
    "\x0e": "ctrl-n",
    "\x10": "ctrl-p",
    "\x15": "ctrl-u",
    "\x17": "ctrl-w",
}
_SPECIAL_KEYS = {
    "KEY_ENTER": "enter",
    "KEY_BACKSPACE": "backspace",
    "KEY_DC": "delete",
    "KEY_LEFT": "left",
    "KEY_RIGHT": "right",
    "KEY_UP": "up",
    "KEY_DOWN": "down",
    "KEY_HOME": "home",
    "KEY_END": "end",
    "KEY_PPAGE": "pageup",
    "KEY_NPAGE": "pagedown",
    "KEY_BTAB": "shift-tab",
    "KEY_RESIZE": "resize",
}


def key_name(curses, key) -> Optional[str]:
    """The :meth:`App.key` name for what ``get_wch`` returned, if it has one."""

    if isinstance(key, str):
        if key in _CHAR_KEYS:
            return _CHAR_KEYS[key]
        return key if len(key) == 1 and key.isprintable() else None
    for attribute, name in _SPECIAL_KEYS.items():
        if getattr(curses, attribute, None) == key:
            return name
    return None


# Keys sent as ESC [ or ESC O sequences, by their final character, or by the
# number before ~, for when curses has not decoded them itself.
_SEQUENCE_KEYS = {
    "A": "up",
    "B": "down",
    "C": "right",
    "D": "left",
    "H": "home",
    "F": "end",
    "Z": "shift-tab",
}
_TILDE_KEYS = {
    "1": "home",
    "7": "home",
    "4": "end",
    "8": "end",
    "3": "delete",
    "5": "pageup",
    "6": "pagedown",
}


def _is_char(key, low: str, high: str) -> bool:
    return isinstance(key, str) and low <= key <= high


def key_names(curses, keys: Sequence) -> List[str]:
    """The :meth:`App.key` names for a batch of what ``get_wch`` returned.

    curses only decodes the escape sequences the terminal's description
    lists, so a terminal that sends ``ESC [ A`` for Up in application cursor
    mode would otherwise type ``[A``. Such sequences are read here as the
    keys they stand for, or dropped, and never typed in.
    """

    names: List[str] = []
    index = 0
    while index < len(keys):
        key = keys[index]
        index += 1
        if key == "\x1b" and index < len(keys) and keys[index] in ("[", "O"):
            end = index + 1
            while end < len(keys) and _is_char(keys[end], "\x20", "\x3f"):
                end += 1
            if end < len(keys) and _is_char(keys[end], "\x40", "\x7e"):
                final = keys[end]
                number = "".join(keys[index + 1 : end]).split(";")[0]
                name = _TILDE_KEYS.get(number) if final == "~" else _SEQUENCE_KEYS.get(final)
                if name:
                    names.append(name)
                index = end + 1
                continue
        name = key_name(curses, key)
        if name:
            names.append(name)
    return names


class KeyDecoder:
    """Decode input across reads, retaining bracketed-paste state."""

    def __init__(self) -> None:
        self.pending: List[Any] = []
        self.pasting = False

    def feed(self, curses, keys: Sequence, *, flush: bool = False) -> List[str]:
        keys = self.pending + list(keys)
        self.pending = []
        names: List[str] = []
        index = 0
        while index < len(keys):
            key = keys[index]
            if key == "\x1b":
                if index + 1 == len(keys) and not flush:
                    self.pending = list(keys[index:])
                    break
                if index + 1 < len(keys) and keys[index + 1] in ("[", "O"):
                    end = index + 2
                    while end < len(keys) and _is_char(keys[end], "\x20", "\x3f"):
                        end += 1
                    if end == len(keys) and not flush:
                        self.pending = list(keys[index:])
                        break
                    if end < len(keys) and _is_char(keys[end], "\x40", "\x7e"):
                        final = keys[end]
                        number = "".join(keys[index + 2 : end]).split(";")[0]
                        if keys[index + 1] == "[" and final == "~" and number in ("200", "201"):
                            self.pasting = number == "200"
                        elif not self.pasting:
                            names.extend(key_names(curses, keys[index : end + 1]))
                        index = end + 1
                        continue
            if self.pasting:
                if key in ("\n", "\r", "\t"):
                    names.append(" ")
                elif isinstance(key, str) and len(key) == 1 and key.isprintable():
                    names.append(key)
            else:
                name = key_name(curses, key)
                if name:
                    names.append(name)
            index += 1
        return names


def _read_keys(
    curses, stdscr, timeout: Optional[float], decoder: KeyDecoder
) -> List[str]:  # pragma: no cover
    stdscr.timeout(-1 if timeout is None else max(1, int(timeout * 1000)))
    try:
        keys = [stdscr.get_wch()]
    except curses.error:
        flush = decoder.pending == ["\x1b"] and not decoder.pasting
        return decoder.feed(curses, [], flush=flush)
    stdscr.timeout(0)
    while len(keys) < 4096:
        try:
            keys.append(stdscr.get_wch())
        except curses.error:
            break
    return decoder.feed(curses, keys)
