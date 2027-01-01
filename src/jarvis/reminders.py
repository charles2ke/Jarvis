"""Timers, alarms and reminders, kept in the memory file and told when they are due.

Jarvis has no background service: :func:`fire` is called while a session is
open (see :mod:`jarvis.ticker`) or by ``jarvis --check-reminders``. Anything
missed in between is told the next time, with the time it was due.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from jarvis import when
from jarvis.memory import Memory
from jarvis.nl import VERBATIM_POLITE, flatten, words_to_number

SKILL = "reminders"
KEY = "reminders"
KINDS = ("timer", "alarm", "reminder")
MAX_ITEMS = 100
MAX_TEXT = 200
SNOOZE = timedelta(minutes=10)
_FIRED_KEY = "last_reminder"
_FIRED_BY_KIND_KEY = "last_reminder_by_kind"
_DISPLAYED_KEY = "displayed_reminders"
_LATE = timedelta(seconds=90)

_END = r"\s*[?!.]*\s*$"
_KIND = r"(?P<kind>timer|alarm|reminder)"
_KINDS = r"(?P<kinds>timers?|alarms?|reminders?)"

PATTERNS = (
    # Listing.
    r"^\s*(?:(?:show|list|check|read)\s+(?:me\s+)?|what(?:'s|\s+is|\s+are)\s+)?(?:all\s+)?"
    r"(?:(?:of\s+)?my\s+|any\s+|the\s+)?(?:upcoming\s+|active\s+|current\s+)?"
    r"(?P<list>timers|alarms|reminders)" + _END,
    r"^\s*(?:what|which|do\s+i\s+have\s+any|how\s+many)\s+(?P<list>timers|alarms|reminders)"
    r"(?:\s+(?:do\s+i\s+have|are\s+(?:set|running|there)))?(?:\s+(?:set|running|left))?" + _END,
    r"^\s*(?:how\s+(?:long|much\s+time)\s+(?:is\s+)?(?:left|remaining)|time\s+left)"
    r"(?:\s+(?:on|for|in)\s+(?:my|the)\s+(?:\S+\s+)?(?P<list>timers?|alarms?))" + _END,
    # Cancelling and snoozing.
    VERBATIM_POLITE + r"(?!.*\b(?:from|off)\b.*\b(?:list|lists)\b)"
    r"(?P<cancel_action>cancel|delete|remove|clear|stop|turn\s+off|dismiss)\s+(?P<all>all\s+)?"
    r"(?:of\s+)?(?:my\s+|the\s+)?(?P<before>(?:\S+\s+){0,4}?)" + _KINDS
    + r"(?:\s+(?P<cancel>.+?))?" + _END,
    VERBATIM_POLITE + r"(?P<snooze>snooze)(?:\s+(?:it|that|the\s+(?:alarm|reminder|timer)))?"
    r"(?:\s+(?:for\s+)?(?P<span>.+?))?" + _END,
    # Setting. Text is matched as typed, so numbers in it are kept.
    VERBATIM_POLITE
    + r"(?!(?:set|start|create|make|add|give\s+me)\s+(?:(?:a|an|the)\s+)?"
    r"(?:poem|haiku|limerick|acrostic|couplet|verse|ode)\b)"
    + r"(?:set|start|create|make|add|give\s+me)\s+(?:me\s+)?(?:up\s+)?"
    r"(?!(?:an?\s+)?(?:note|to-do|todo)\b|.+\b(?:to|on)\s+(?:my\s+|the\s+|our\s+)?(?:\S+\s+)*list\b)"
    r"(?:an?\s+|another\s+|my\s+|the\s+)?(?:new\s+)?(?P<label>(?:[^\s.?!]+\s+){0,5}?)" + _KIND
    + r"(?!\s+(?:poem|haiku|limerick|acrostic|couplet|verse|ode)\b)(?:(?=\s|[:,])[\s:,]*(?P<body>(?s:.+?)))?" + _END,
    VERBATIM_POLITE + r"(?P<kind>timer|alarm)\s+(?:for|at|in)\s+(?P<body>.+?)" + _END,
    VERBATIM_POLITE + r"(?P<label>\d+(?:\.\d+)?[\s-]*(?:seconds?|secs?|minutes?|mins?|hours?|hrs?)\s+)"
    r"(?P<kind>timer)" + _END,
    VERBATIM_POLITE + r"(?P<wake>wake\s+me(?:\s+up)?)(?:\s+(?P<body>.+?))?" + _END,
    VERBATIM_POLITE + r"(?P<remind>remind\s+me|don'?t\s+let\s+me\s+forget)"
    r"(?!\s+(?:who|what|when|where|why|which|whose|how|if|whether)\b)"
    r"(?:[\s,:]+(?P<body>(?s:.+?)))?" + _END,
)

_MORNING = re.compile(r"^(?:in\s+the\s+|this\s+)?(?:morning|am|a\.m\.?)$")
_EVENING = re.compile(r"^(?:in\s+the\s+|at\s+|this\s+)?(?:evening|afternoon|night|pm|p\.m\.?)$")
_ANSWER_LEAD = re.compile(
    r"^(?:(?:make\s+it|set\s+it|let'?s\s+say|say|for|um+|er+)[\s,]+)+", re.IGNORECASE
)
_POLITE_TAIL = re.compile(r"[\s,]+(?:please|thanks|thank\s+you)\s*$", re.IGNORECASE)
_TEXT_LEAD = re.compile(r"^(?:(?:to|about|that|of|for|called|named|saying)\b|[:,])[\s:,]*", re.I)


def items(memory: Memory) -> List[Dict[str, Any]]:
    """The saved entries, soonest first; damaged ones are skipped."""

    saved = memory.get(KEY)
    found = []
    for entry in saved if isinstance(saved, list) else []:
        try:
            wall_due = datetime.fromisoformat(entry["due"])
            if wall_due.tzinfo is not None:
                wall_due = datetime.fromtimestamp(wall_due.timestamp())
            repeat = str(entry.get("repeat") or "")
            raw_deadline = entry.get("deadline") if not repeat else None
            if raw_deadline:
                deadline = datetime.fromisoformat(raw_deadline).timestamp()
                due = when.from_timestamp(deadline)
            else:
                due = wall_due
                deadline = None
            if entry["kind"] in KINDS:
                found.append(
                    {
                        "kind": entry["kind"],
                        "text": str(entry.get("text") or ""),
                        "due": due,
                        "wall_due": wall_due,
                        "deadline": deadline,
                        "repeat": repeat,
                    }
                )
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return sorted(
        found,
        key=lambda entry: (
            entry["deadline"]
            if entry["deadline"] is not None
            else when.timestamp(entry["due"])
        ),
    )


def _save(memory: Memory, entries: List[Dict[str, Any]]) -> None:
    if entries:
        saved = []
        for entry in entries:
            wall_due = entry.get("wall_due", entry["due"])
            item = {key: value for key, value in entry.items() if key != "wall_due"}
            item["due"] = wall_due.isoformat()
            if entry.get("deadline") is not None and not entry.get("repeat"):
                item["deadline"] = datetime.fromtimestamp(
                    entry["deadline"], timezone.utc
                ).isoformat()
            else:
                item.pop("deadline", None)
            saved.append(item)
        memory.set(KEY, saved)
    else:
        memory.clear(KEY)


def _title(entry: Dict[str, Any]) -> str:
    text = entry["text"]
    return f"{entry['kind'].capitalize()}{': ' + text if text else ''}"


def describe(entry: Dict[str, Any], now: datetime) -> str:
    """One line for a list: what it is and when it is due."""

    if entry["kind"] == "timer":
        deadline = entry["deadline"]
        remaining = (
            deadline - when.timestamp(now)
            if deadline is not None
            else when.timestamp(entry["due"]) - when.timestamp(now)
        )
        return f"{_title(entry)} — {when.describe_span(timedelta(seconds=remaining))} left"
    due = when.describe(entry["due"], now)
    if entry["repeat"]:
        return f"{_title(entry)} — {when.describe_repeat(entry['due'], entry['repeat'])} (next {due})"
    return f"{_title(entry)} — {due}"


def on_day(memory: Memory, now: datetime, day: Any) -> List[str]:
    """The reminders and alarms due on ``day``, for the agenda and the briefing."""

    found = []
    for entry in items(memory):
        due = entry["due"]
        if due.date() < day and entry["repeat"]:
            midnight = datetime.combine(day, datetime.min.time()) - timedelta(seconds=1)
            due = when.following(entry["wall_due"], entry["repeat"], midnight) or due
        if due.date() == day and entry["kind"] != "timer":
            found.append(f"{due:%H:%M} {_title(entry)}")
    return sorted(found)


def _is_due(entry: Dict[str, Any], now: datetime) -> bool:
    if entry["deadline"] is not None:
        return entry["deadline"] <= when.timestamp(now)
    return entry["due"] <= when.local(now)


def any_due(memory: Memory, now: datetime) -> bool:
    """Whether :func:`fire` has something to tell."""

    return any(_is_due(entry, now) for entry in items(memory))


def fire(memory: Memory, now: datetime) -> List[str]:
    """Return what is due, and remove it or move it on to its next repeat."""

    entries = items(memory)
    due = [entry for entry in entries if _is_due(entry, now)]
    if not due:
        return []
    keep = [entry for entry in entries if not _is_due(entry, now)]
    now_instant = when.timestamp(now)
    now = when.local(now)
    told = []
    for entry in due:
        text = {
            "timer": "Timer: " + (entry["text"] or "time is up") + ".",
            "alarm": "Alarm: " + (entry["text"] or f"it is {entry['due']:%H:%M}") + ".",
            "reminder": f"Reminder: {entry['text']}.",
        }[entry["kind"]].replace("..", ".")
        late_by = (
            now_instant - entry["deadline"]
            if entry["deadline"] is not None
            else (now - entry["due"]).total_seconds()
        )
        if late_by > _LATE.total_seconds():
            text += f" (It was due {when.describe(entry['due'], now)}.)"
        told.append(text)
        following = when.following(entry["wall_due"], entry["repeat"], now)
        if following is not None:
            keep.append(
                {
                    **entry,
                    "due": following,
                    "wall_due": following,
                    "deadline": None,
                }
            )
    try:
        _save(memory, keep)
    except OSError as exc:  # Said now anyway; the file still has it for the next start.
        told.append(f"(I could not save that this was told: {exc.strerror or exc}.)")
    by_kind = dict(memory.get_session(_FIRED_BY_KIND_KEY) or {})
    for entry in due:
        by_kind[entry["kind"]] = entry
    memory.set_session(_FIRED_BY_KIND_KEY, by_kind)
    memory.set_session(_FIRED_KEY, due[-1])
    return told


def _forget_notice(memory: Memory, kind: str, expected: Optional[Dict[str, Any]] = None) -> None:
    by_kind = dict(memory.get_session(_FIRED_BY_KIND_KEY) or {})
    if kind in by_kind and (expected is None or by_kind[kind] is expected):
        del by_kind[kind]
        memory.set_session(_FIRED_BY_KIND_KEY, by_kind)


def _keeping(memory: Memory) -> str:
    if memory.path is None:
        return "This session saves nothing, so it is gone when you leave."
    return "I can only tell you while I am running; if I am closed, I tell you when I next start."


def _add(
    memory: Memory, kind: str, text: str, moment: when.When, now: datetime,
    *, new_request: bool = False,
) -> str:
    entries = items(memory)
    if len(entries) >= MAX_ITEMS:
        return f"You already have {MAX_ITEMS} reminders. Cancel some first with 'cancel all reminders'."
    deadline = None
    if not moment.repeat:
        deadline = moment.instant
        if deadline is None and kind == "timer":
            deadline = when.timestamp(moment.at)
    entry = {
        "kind": kind,
        "text": text[:MAX_TEXT],
        "due": moment.at,
        "wall_due": moment.at,
        "deadline": deadline,
        "repeat": moment.repeat,
    }
    _save(memory, [*entries, entry])
    if new_request:
        _forget_notice(memory, kind)
    if moment.repeat:
        due = (
            f"{when.describe_repeat(moment.at, moment.repeat)}, "
            f"starting {when.describe(moment.at, now)}"
        )
    else:
        due = when.describe(moment.at, now)
    if kind == "timer":
        remaining = (
            deadline if deadline is not None else when.timestamp(moment.at)
        ) - when.timestamp(now)
        span = when.describe_span(timedelta(seconds=remaining))
        name = f" '{entry['text']}'" if text else ""
        return f"Timer{name} set for {span}, until {moment.at:%H:%M:%S}. {_keeping(memory)}"
    if kind == "alarm":
        return f"Alarm{' ' + repr(entry['text']) if text else ''} set for {due}. {_keeping(memory)}"
    return f"I will remind you {due}: {entry['text']}. {_keeping(memory)}"


def _settle(kind: str, text: str, time: str, context: Any, meridiem: str = "") -> str:
    """Save the reminder, or ask for the one thing that is still missing."""

    now = context.now()

    def ask(question: str, slot: str) -> str:
        return context.ask(question, SKILL, slot=slot, kind=kind, text=text, time=time)

    if len(text) > MAX_TEXT:
        return f"That reminder is more than {MAX_TEXT} characters."
    if kind == "reminder" and not text:
        return ask("What should I remind you about?", "text")
    if not time:
        return ask("For how long?" if kind == "timer" else "For when?", "time")
    try:
        moment = when.parse(time, now, meridiem)
    except when.Ambiguous as exc:
        amount = _bare_amount(time) if kind == "timer" else ""
        if amount:
            return context.ask(
                f"What unit should I use for {amount}?",
                SKILL,
                slot="timer_unit",
                kind=kind,
                text=text,
                amount=amount,
            )
        return ask(str(exc), "meridiem")
    except when.WhenError as exc:
        return ask(f"{exc} When should it be?", "time")
    if moment is None:
        return ask(f"I could not read '{time[:60]}' as a time. When should it be?", "time")
    return _add(context.memory, kind, text, moment, now, new_request=True)


def _clean(text: str) -> str:
    text = _TEXT_LEAD.sub("", _POLITE_TAIL.sub("", flatten(text)).strip())
    return text.strip().strip("\"'“”").rstrip(" ,;:.!")


def _set(groups: Dict[str, Optional[str]], context: Any) -> str:
    now = context.now()
    body = _POLITE_TAIL.sub("", flatten(groups.get("body") or ""))
    if groups.get("remind"):
        kind, label = "reminder", ""
    elif groups.get("wake"):
        kind, label = "alarm", ""
    else:
        kind, label = (groups.get("kind") or "reminder").lower(), flatten(groups.get("label") or "")
    text, time = "", ""
    if kind == "alarm":  # "for 8 tomorrow" is all time, although "for 8" alone may not be.
        plain = _ANSWER_LEAD.sub("", body)
        whole = (plain, re.sub(r"\bfor\s+(?=\d)", "at ", plain))
        time = next((form for form in whole if form and _is_time(form, now)), "")
    if not time:
        try:
            text, time = when.split(body, now, MAX_TEXT)
        except when.WhenError as exc:
            return str(exc)
    text = _clean(text)
    if time and kind != "reminder":  # "an alarm called tea for tomorrow"
        text = re.sub(r"\s+for$", "", text)
    if not time and kind != "reminder":
        # "for 10 minutes" and "for 7" only mean a time after "timer" or "alarm".
        lead = re.match(r"^(?:for|at|in)\s+", body, re.IGNORECASE)
        named = re.match(
            r"^(?:for\s+)?(?P<time>.+?)\s+(?:called|named|for|to)\s+(?P<name>.+)$", body, re.I
        ) or re.match(r"^(?:called|named|for)\s+(?P<name>.+?)\s+for\s+(?P<time>.+)$", body, re.I)
        if named and _is_time(named["time"], now):
            time, text = named["time"], _clean(named["name"])
        elif body and _is_time(_ANSWER_LEAD.sub("", body), now):
            time, text = _ANSWER_LEAD.sub("", body), ""
        elif lead and kind == "alarm":
            time, text = body[lead.end():], ""
    if label:
        chars = []
        for index, char in enumerate(label):
            if (
                char == "-"
                and (index == 0 or label[index - 1].isspace())
                and index + 1 < len(label)
                and label[index + 1].isdigit()
            ):
                chars.append(char)
            elif char == "-":
                chars.append(" ")
            else:
                chars.append(char)
        words = "".join(chars)
        duration_prefix = False
        if kind == "timer" and not time:
            parts = words.strip().split()
            duration_text = ""
            duration_span = None
            remaining = ""
            for end in range(1, len(parts) + 1):
                prefix = " ".join(parts[:end])
                try:
                    span = when.duration(prefix)
                except when.WhenError as exc:
                    return str(exc)
                if span is not None:
                    duration_text, duration_span = prefix, span
                    remaining = " ".join(parts[end:])
            if duration_span is not None:
                time, text = duration_text, text or _clean(remaining)
                duration_prefix = True
        if not duration_prefix and not time and _is_time(words, now):
            time = words
        elif not duration_prefix and time and _is_time(words, now) and when.join(words, time, now):
            time = when.join(words, time, now)  # "a 7am alarm for tomorrow"
        elif not duration_prefix:
            try:
                split_text, split_time = when.split(label, now, MAX_TEXT)
                if split_time and time:
                    joined = when.join(split_time, time, now)
                    if joined:
                        time, label = joined, split_text
                    else:
                        return "Please give me one reminder time at a time."
                elif split_time:
                    time, label = split_time, split_text
                text = text or _clean(label)
            except when.WhenError as exc:
                return str(exc)
    return _settle(kind, text, time, context)


def _is_time(text: str, now: datetime) -> bool:
    try:
        return when.parse(text, now) is not None
    except when.WhenError:
        return True


def _bare_amount(text: str) -> str:
    """Return a bare numeric amount that needs a timer unit."""

    value = text.strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", value):
        return value
    number = words_to_number(value)
    return str(number) if number is not None else ""


def _replace_clock(expression: str, clock: str, now: datetime) -> str:
    """Replace an ambiguous clock while keeping the saved day and repeat."""

    try:
        answer = when.parse(clock, now)
        if answer is None:
            return ""
    except when.WhenError:
        return ""

    try:
        original_am = when.parse(expression, now, "am")
        original_pm = when.parse(expression, now, "pm")
    except when.WhenError:
        return ""

    originals = [moment for moment in (original_am, original_pm) if moment is not None]
    if not originals:
        return ""
    original_dates = {(moment.at.date(), moment.repeat) for moment in originals}

    matches = list(re.finditer(
        r"(?<![\w:.])"
        r"(?:(?:half\s+past|quarter\s+(?:past|to))\s+)?"
        r"(?:\d{1,2}(?:[:.]\d{2})?|"
        r"one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
        r"(?:\s+o['’]?clock)?(?:\s*(?:am|pm)\b)?"
        r"(?![\w:.]|\d)",
        expression,
        re.IGNORECASE,
    ))
    for found in reversed(matches):
        candidate = expression[:found.start()] + clock + expression[found.end():]
        try:
            resolved = when.parse(candidate, now)
            if resolved is not None and (resolved.at.date(), resolved.repeat) in original_dates:
                return candidate
        except when.WhenError:
            continue
    return ""


def _list(memory: Memory, now: datetime, wanted: str = "reminders") -> str:
    entries = items(memory)
    if not entries:
        memory.clear_session(_DISPLAYED_KEY)
        return (
            "You have no timers, alarms or reminders. Try 'remind me to stretch in 20 minutes'."
        )
    kind = wanted.lower().rstrip("s")
    numbered = list(enumerate(entries, 1))
    if kind in ("timer", "alarm"):
        numbered = [(index, entry) for index, entry in numbered if entry["kind"] == kind]
        if not numbered:
            memory.clear_session(_DISPLAYED_KEY)
            return f"You have no {kind}s set."
    memory.set_session(_DISPLAYED_KEY, {index: entry for index, entry in numbered})
    lines = [f"{index}. {describe(entry, now)}" for index, entry in numbered]
    return "Here is what is set:\n" + "\n".join(lines)


def _find(entries: List[Dict[str, Any]], text: str, kind: str = "") -> List[Dict[str, Any]]:
    """The entries that ``text`` names by number or words."""

    key = _clean(text).lower().lstrip("#")
    key = re.sub(r"^(?:number|the)\s+", "", key)
    number = _number(key)
    if number is not None:
        selected = entries[int(number) - 1] if 1 <= number <= len(entries) else None
        return [selected] if selected is not None and (not kind or selected["kind"] == kind) else []
    of_kind = [entry for entry in entries if not kind or entry["kind"] == kind]
    exact = [entry for entry in of_kind if entry["text"].lower() == key]
    if exact or not key:
        return exact
    clock_match = re.fullmatch(
        r"(?:(?:at|by|around|before)\s+)?(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?",
        key,
        re.IGNORECASE,
    )
    if clock_match:
        hour = int(clock_match[1])
        minute = int(clock_match[2] or 0)
        meridiem = (clock_match[3] or "").lower()
        if minute > 59 or (meridiem and not 1 <= hour <= 12) or (not meridiem and hour > 23):
            return []
        if meridiem:
            hour = hour % 12 + (12 if meridiem == "pm" else 0)
        clocked = [
            entry for entry in of_kind
            if entry["due"].hour == hour and entry["due"].minute == minute
        ]
        if clock_match[2] is None and meridiem:
            clocked = [entry for entry in clocked if entry["due"].minute == 0]
        return clocked
    embedded_clocks = list(re.finditer(
        r"(?<![\w:.])(\d{1,2})[:.](\d{2})\s*(am|pm)?(?![\w:.])",
        key,
    ))
    if len(embedded_clocks) > 1:
        return []
    if embedded_clocks:
        clock = embedded_clocks[0]
        hour, minute = int(clock[1]), int(clock[2])
        if minute > 59 or (clock[3] and not 1 <= hour <= 12) or (not clock[3] and hour > 23):
            return []
        if clock[3]:
            hour = hour % 12 + (12 if clock[3] == "pm" else 0)
        of_kind = [
            entry for entry in of_kind
            if entry["due"].hour == hour and entry["due"].minute == minute
        ]
        key = key[:clock.start()] + key[clock.end():]
    words = set(re.findall(r"\w+", key)) - {"the", "a", "an", "my", "one", "at"}
    if embedded_clocks and not words:
        return of_kind

    def searchable(entry: Dict[str, Any]) -> set:
        found = set(re.findall(r"\w+", f"{entry['text']} {entry['kind']} {entry['due']:%H:%M %H}".lower()))
        hour, minute = entry["due"].hour, entry["due"].minute
        meridiem = "am" if hour < 12 else "pm"
        clocks = [
            f"{hour:02d}:{minute:02d}",
            f"{hour}:{minute:02d}",
            f"{hour % 12 or 12}:{minute:02d}{meridiem}",
        ]
        if minute == 0:
            clocks.append(f"{hour % 12 or 12}{meridiem}")
        for clock in clocks:
            found.update(re.findall(r"\w+", clock.lower()))
        return found
    return [
        entry
        for entry in of_kind
        if words
        and words
        <= searchable(entry)
    ]


def _number(text: str) -> Optional[int]:
    return int(text) if text.isdecimal() and len(text) < 4 else words_to_number(text)


def _find_displayed_number(
    memory: Memory, entries: List[Dict[str, Any]], text: str, kind: str
) -> Optional[List[Dict[str, Any]]]:
    """Resolve a displayed number against the choices the user actually saw."""

    key = _clean(text).lower().lstrip("#")
    key = re.sub(r"^(?:number|the)\s+", "", key)
    number = _number(key)
    shown = memory.get_session(_DISPLAYED_KEY)
    if number is None or not isinstance(shown, dict):
        return None
    if number not in shown:
        return []
    offered = shown[number]
    if kind and offered.get("kind") != kind:
        return []
    current = next((entry for entry in entries if _same_choice(entry, offered)), None)
    return [current] if current is not None else []


def _same_choice(entry: Dict[str, Any], shown: Dict[str, Any]) -> bool:
    """Whether an entry still represents an offered choice."""

    fixed = ("kind", "text", "repeat") if shown.get("repeat") else tuple(shown)
    if not all(entry.get(field) == shown.get(field) for field in fixed):
        return False
    repeat = shown.get("repeat")
    weekly_repeats = (when.WEEKLY, when.WEEKLY_END)
    timed_repeats = (
        when.DAILY, when.WEEKDAYS, when.WEEKLY, when.WEEKDAYS_END, when.WEEKLY_END,
    )
    if repeat in timed_repeats:
        if entry["due"].hour != shown["due"].hour or entry["due"].minute != shown["due"].minute:
            return False
        if repeat in weekly_repeats and entry["due"].weekday() != shown["due"].weekday():
            return False
    return True


def _cancel(memory: Memory, chosen: List[Dict[str, Any]], now: datetime, position: int = 0) -> str:
    remaining = items(memory)
    if position:
        index = position - 1
        if 0 <= index < len(remaining) and remaining[index] == chosen[0]:
            remaining.pop(index)
        else:
            for index, entry in enumerate(remaining):
                if entry == chosen[0]:
                    remaining.pop(index)
                    break
    else:
        for selected in chosen:
            for index, entry in enumerate(remaining):
                if entry == selected:
                    remaining.pop(index)
                    break
    _save(memory, remaining)
    if len(chosen) == 1:
        return f"Cancelled: {describe(chosen[0], now)}."
    return f"Cancelled {len(chosen)} of them."


def _handle_cancel(groups: Dict[str, Optional[str]], context: Any) -> str:
    memory, now = context.memory, context.now()
    kinds = (groups["kinds"] or "").lower()
    kind = kinds.rstrip("s")
    entries = items(memory)
    of_kind = [entry for entry in entries if entry["kind"] == kind]
    label = f"{groups.get('before') or ''} {groups.get('cancel') or ''}".strip()
    if not entries or not of_kind:
        return f"You have no {kind}s set."
    if groups.get("all") and not label:
        return _cancel(memory, of_kind, now) if of_kind else f"You have no {kind}s set."
    if kinds.endswith("s") and not label:
        return _cancel(memory, of_kind, now) if of_kind else f"You have no {kind}s set."
    if label:
        chosen = _find_displayed_number(context.memory, entries, label, kind)
        if chosen is None:
            chosen = _find(entries, label, kind)
    else:
        chosen = of_kind
    if groups.get("all") or kinds.endswith("s"):
        return _cancel(memory, chosen, now) if chosen else f"You have no matching {kind}s set."
    if len(chosen) == 1:
        position = next(
            (index for index, entry in enumerate(entries, 1) if entry is chosen[0]),
            0,
        )
        return _cancel(memory, chosen, now, position)
    shown = chosen or of_kind or entries
    numbered = [(index, entry) for index, entry in enumerate(entries, 1)
                if any(entry is candidate for candidate in shown)]
    lines = "\n".join(f"{index}. {describe(entry, now)}" for index, entry in numbered)
    lead = "Which one should I cancel?" if chosen else "I could not find that one. Which should I cancel?"
    return context.ask(f"{lead}\n{lines}", SKILL, slot="cancel",
                       shown={index: entry for index, entry in numbered})


def _snooze(
    span_text: str, context: Any, last: Optional[Dict[str, Any]] = None, meridiem: str = ""
) -> str:
    memory, now = context.memory, context.now()
    if last is None:
        last = memory.get_session(_FIRED_KEY)
    if not isinstance(last, dict):
        return "Nothing has gone off in this session, so there is nothing to snooze."
    instant = when.timestamp(now) + SNOOZE.total_seconds()
    moment = when.When(when.from_timestamp(instant), instant=instant)
    if span_text:
        span_text = re.sub(
            r"^(?:until|by|at|for|in)\s+",
            "",
            _POLITE_TAIL.sub("", span_text).strip(),
            flags=re.IGNORECASE,
        )
        try:
            moment = when.parse(span_text, now, meridiem)
        except when.WhenError as exc:
            if isinstance(exc, when.Ambiguous):
                return context.ask(
                    str(exc),
                    SKILL,
                    slot="snooze_meridiem",
                    time=_POLITE_TAIL.sub("", span_text).strip(),
                    last=last,
                )
            return str(exc)
        if moment is None:
            return "I could not read that as a time. Try 'snooze for 5 minutes'."
    if memory.get_session(_FIRED_KEY) is last:
        memory.clear_session(_FIRED_KEY)
    kind = last["kind"] if last["kind"] in ("timer", "alarm", "reminder") else "reminder"
    _forget_notice(memory, kind, last)
    instant = moment.instant if moment.instant is not None else when.timestamp(moment.at)
    return _add(memory, kind, last["text"], when.When(moment.at, instant=instant), now)


def handle(match: "re.Match[str]", context: Any) -> str:
    groups = match.groupdict()
    if groups.get("list"):
        return _list(context.memory, context.now(), groups["list"])
    if groups.get("kinds"):
        kind = groups["kinds"].lower()
        last = (context.memory.get_session(_FIRED_BY_KIND_KEY) or {}).get(kind)
        if (
            " ".join(groups.get("cancel_action", "").lower().split()) in ("stop", "dismiss", "turn off")
            and not groups.get("all")
            and not groups.get("before")
            and not groups.get("cancel")
            and kind in KINDS
            and isinstance(last, dict)
            and last.get("kind") == kind
        ):
            _forget_notice(context.memory, kind, last)
            if context.memory.get_session(_FIRED_KEY) is last:
                context.memory.clear_session(_FIRED_KEY)
            return f"Dismissed: {_title(last)}."
        return _handle_cancel(groups, context)
    if groups.get("snooze"):
        return _snooze(groups.get("span") or "", context)
    if groups.get("remind") and re.match(r"of\s", groups.get("body") or "", re.IGNORECASE):
        try:
            split_time = when.split(flatten(groups["body"]), context.now(), MAX_TEXT)[1]
        except when.WhenError as exc:
            return str(exc)
        if not split_time:
            # "remind me of the capital of France" is a question for another skill.
            from jarvis.skills import _continue_after

            answer = _continue_after(SKILL, match, context, default="")
            if answer:
                return answer
    return _set(groups, context)


def follow_up(text: str, data: Dict[str, Any], context: Any) -> Optional[str]:
    """Take the time, the text or the choice Jarvis asked for."""

    now = context.now()
    slot = data["slot"]
    answer = _ANSWER_LEAD.sub("", _POLITE_TAIL.sub("", flatten(text))).strip().rstrip("!?.,")
    if slot == "cancel":
        entries = items(context.memory)
        key = re.sub(r"^(?:number\s+|#)", "", answer.lower())
        number = int(key) if key.isdecimal() and len(key) < 4 else words_to_number(key)
        if number is None and context.is_request(answer):
            return None
        if number is None:
            chosen = _find(entries, answer)
        elif number in data["shown"]:  # The list may have moved on since the question.
            shown = data["shown"][number]
            # A repeating one that went off in the meantime has only moved on.
            alike = [entry for entry in entries if _same_choice(entry, shown)]
            candidate = entries[number - 1] if 1 <= number <= len(entries) else None
            chosen = [candidate] if candidate is not None and _same_choice(candidate, shown) else alike[:1]
            if not chosen:
                return "That one has just gone off, so there is nothing to cancel."
        else:
            chosen = []
        if number is None:
            shown_entries = list(data["shown"].values())
            chosen = [
                entry for entry in chosen
                if any(_same_choice(entry, shown) for shown in shown_entries)
            ]
        position = next((index for index, entry in enumerate(entries, 1) if entry is chosen[0]), 0) if len(chosen) == 1 else 0
        if len(chosen) == 1:
            return _cancel(context.memory, chosen, now, position)
        numbered = []
        for index, shown in data["shown"].items():
            matched = [entry for entry in entries if _same_choice(entry, shown)]
            if matched:
                numbered.append((index, matched[0]))
        lines = "\n".join(f"{index}. {describe(entry, now)}" for index, entry in numbered)
        return context.ask(
            f"Please choose one:\n{lines}",
            SKILL,
            slot="cancel",
            shown=data["shown"],
        )
    if slot == "snooze_meridiem":
        if _MORNING.match(answer.lower()):
            return _snooze(data["time"], context, data["last"], "am")
        if _EVENING.match(answer.lower()):
            return _snooze(
                data["time"], context, data["last"],
                "pm" if re.search(r"\b(?:p\.?m\.?|afternoon)$", answer.lower()) else "evening",
            )
        resolved = _replace_clock(data["time"], answer, now)
        if resolved:
            return _snooze(resolved, context, data["last"])
        if when.answers(answer, now, context.is_request):
            return _snooze(answer, context, data["last"])
        return None
    kind, saved, time = data["kind"], data["text"], data.get("time", "")
    if slot == "timer_unit":
        if context.is_request(answer):
            return None
        amount = data["amount"]
        if re.fullmatch(r"(?:seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)", answer, re.I):
            return _settle(kind, saved, f"{amount} {answer}", context)
        try:
            duration = when.duration(answer)
        except when.WhenError as exc:
            return str(exc)
        if duration is not None:
            return _settle(kind, saved, answer, context)
        return context.ask(
            "Please specify seconds, minutes or hours.",
            SKILL,
            slot="timer_unit",
            kind=kind,
            text=saved,
            amount=amount,
        )
    if slot == "text":
        if not re.match(r"^\s*to\s", text, re.IGNORECASE) and context.is_request(text):
            return None
        if time:
            return _settle(kind, _clean(answer), time, context)
        try:
            task, time = when.split(answer, now, MAX_TEXT)
        except when.WhenError as exc:
            return str(exc)
        return _settle(kind, _clean(task), time, context)
    if slot == "meridiem":
        key = answer.lower()
        if _MORNING.match(key):
            return _settle(kind, saved, time, context, "am")
        if _EVENING.match(key):
            return _settle(
                kind, saved, time, context,
                "pm" if re.search(r"\b(?:p\.?m\.?|afternoon)$", key) else "evening",
            )
        resolved = _replace_clock(time, answer, now)
        if resolved:
            return _settle(kind, saved, resolved, context)
    if not when.answers(answer, now, context.is_request):
        return None
    return _settle(kind, saved, answer, context)
