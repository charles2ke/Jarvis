"""Read the times people type: "in 20 minutes", "7am tomorrow", "every weekday at 8".

Everything is a naive local :class:`~datetime.datetime`, and nothing depends on
the system locale.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Callable, Optional, Tuple

from jarvis import dates
from jarvis.nl import flatten, words_to_number

DAILY, WEEKDAYS, WEEKLY = "daily", "weekdays", "weekly"
WEEKDAYS_END, WEEKLY_END = "weekdays_end", "weekly_end"

_DAY_NAMES = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_MONTH = rf"(?:{dates.MONTH_PATTERN})"
_HOUR = (
    r"(?P<hour>\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
)
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_DURATION_PART = re.compile(
    r"\s*(?:,|\band\b)?\s*(?P<amount>half\s+an?|an?\s+couple\s+of|an?|-?\d+(?:\.\d+)?"
    r"|[a-z]+(?:[\s-][a-z]+)??)(?P<half>\s+and\s+a\s+half)?\s*-?\s*"
    r"(?P<unit>seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|w)(?![a-z])"
    r"(?P<half_after>\s+and\s+a\s+half)?"
)
_REPEAT = re.compile(
    r"\b(?:(?P<weekdays>(?:every|each)\s+(?:weekday|week\s+day|working\s+day)"
    r"|(?:on\s+)?weekdays)"
    r"|(?:every|each)\s+(?P<part>morning|afternoon|evening|night)"
    r"|(?P<daily>every\s?day|each\s+day|daily)"
    rf"|(?:every|each)\s+(?P<weekday>{_DAY_NAMES}))\b"
)
_CANNOT_REPEAT = re.compile(
    r"\b(?:(?:on|of)\s+)?(?:(?:every|each)\s+(?:\S+\s+)?(?:second|minute|hour|day|week|weekend"
    r"|fortnight|month|quarter|year)s?|hourly|weekly|monthly|yearly)\b"
)
_NAMES_DAY = re.compile(
    rf"\b(?:every|each|daily|today|tonight|tomorrow|this|next|{_DAY_NAMES}s?|{_MONTH}"
    r"|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}(?:/\d+)?)\b",
    re.IGNORECASE,
)
_ABOUT = frozenset({"for", "about", "by", "due", "before", "until", "from", "since"})
_PART = re.compile(
    r"\b(?:(?:in|on)\s+the\s+|this\s+|at\s+)?(?P<part>morning|afternoon|evening|night)\b"
)
_PART_HOURS = {"morning": 9, "afternoon": 14, "evening": 19, "night": 21}
_LEAD = r"(?:\b(?:at|by|for|around|before)\s+)?"
_CLOCKS = tuple(
    re.compile(pattern)
    for pattern in (
        _LEAD + r"\b(?P<named>noon|midday|midnight)\b",
        _LEAD + r"\b(?P<fraction>half\s+past|quarter\s+past|quarter\s+to)\s+" + _HOUR
        + r"(?:\s*(?P<meridiem>am|pm)\b|(?=[^\w]|$))",
        _LEAD + r"(?<![\d:.])(?P<hour>\d{1,2})[:.](?P<minute>\d{2})(?![\d:.])"
        r"(?:\s*(?P<meridiem>am|pm)\b)?",
        _LEAD + r"\b" + _HOUR + r"\s*(?:o'?clock\s*)?(?P<meridiem>am|pm)\b",
        _LEAD + r"\b" + _HOUR + r"\s*o'?clock\b",
        r"\b(?:at|by|around|before)\s+" + _HOUR + r"(?![\w:.])",
        r"^(?:for\s+)?" + _HOUR
        + r"(?=$|\s+(?:today|tonight|tomorrow|on|in|this|(?:at\s+)?(?:morning|afternoon|evening|night))\b)",
        r"(?<=\btoday )" + _HOUR + r"$",
        r"(?<=\btomorrow )" + _HOUR + r"$",
    )
)
# How a time has to start inside a longer sentence, so "read 1984" keeps its number.
_STARTS_LIKE_TIME = re.compile(
    r"(?:at|in|on|by|for|around|before|every|every\s?day|each|daily|weekdays|today|tonight"
    r"|tomorrow|this|next|noon|midday|midnight|half|quarter|the\s+day\s+after|" + _DAY_NAMES
    + r"|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}(?:/\d+)?"
    + r"|\d{1,2}(?:[:.]\d{2}|\s*(?:am|pm|a\.m|p\.m)|(?:st|nd|rd|th)?\s+(?:of\s+)?"
    + _MONTH + r")|" + _MONTH + r"\s+\d{1,2})(?![a-z\d])",
    re.IGNORECASE,
)


class WhenError(ValueError):
    """The text names a time that cannot be used; the message says why."""


class Ambiguous(WhenError):
    """The hour could be in the morning or in the evening."""


@dataclass(frozen=True)
class When:
    at: datetime
    repeat: str = ""
    instant: Optional[float] = field(default=None, compare=False)


def timestamp(moment: datetime) -> float:
    """Return epoch time using the same local-wall convention as ``local``."""

    return local(moment).timestamp()


def from_timestamp(instant: float) -> datetime:
    """Return the local wall time for an absolute moment."""

    return datetime.fromtimestamp(instant)


def local(now: datetime) -> datetime:
    return now.replace(tzinfo=None)


def duration(text: str) -> Optional[timedelta]:
    """Read "20 minutes", "an hour and a half" or "1h30m"; ``None`` for anything else."""

    key = flatten(text).lower().strip(" .!?")
    position, seconds = 0, 0.0
    matched = False
    while position < len(key):
        part = _DURATION_PART.match(key, position)
        if part is None:
            return None
        matched = True
        amount = part["amount"]
        if amount.startswith("half"):
            value = 0.5
        elif amount.endswith("of"):
            value = 2.0
        elif amount in ("a", "an"):
            value = 1.0
        elif amount.startswith("-"):
            raise WhenError("A duration cannot be negative.")
        elif amount[0].isdigit():
            value = float(amount)
        else:
            number = words_to_number(amount)
            if number is None:
                return None
            value = float(number)
        if part["half"] or part["half_after"]:
            value += 0.5
        seconds += value * _UNIT_SECONDS[part["unit"][0]]
        position = part.end()
    if not matched:
        return None
    if seconds < 0:
        raise WhenError("A duration cannot be negative.")
    if seconds == 0:
        raise WhenError("A duration must be greater than zero.")
    try:
        return timedelta(seconds=seconds)
    except OverflowError:
        raise WhenError("That is too far away for me.") from None


def _cut(text: str, found: "re.Match[str]") -> str:
    return f"{text[: found.start()]} {text[found.end():]}".strip()


def _clock(found: "re.Match[str]") -> Tuple[int, int, bool]:
    """Return the hour, the minute and whether the hour could be am or pm."""

    groups = found.groupdict()
    named = groups.get("named")
    if named:
        return (0 if named == "midnight" else 12), 0, False
    typed = groups["hour"]
    hour = int(typed) if typed.isdigit() else int(words_to_number(typed) or 0)
    minute = int(groups.get("minute") or 0)
    fraction = groups.get("fraction") or ""
    meridiem = groups.get("meridiem") or ""
    if hour > 23 or minute > 59 or ((meridiem or fraction) and not 1 <= hour <= 12):
        raise WhenError(f"'{found.group(0).strip()}' is not a time on the clock.")
    if fraction.startswith("half"):
        minute = 30
    elif fraction.endswith("past"):
        minute = 15
    elif fraction:
        hour, minute = (hour - 1) or 12, 45
        if meridiem and hour == 11:  # "quarter to 12 pm" is 11:45 in the morning.
            meridiem = "am" if meridiem == "pm" else "pm"
    if meridiem:
        return hour % 12 + (12 if meridiem == "pm" else 0), minute, False
    return hour, minute, 1 <= hour <= 12 and not typed.startswith("0")


def parse(text: str, now: datetime, meridiem: str = "") -> Optional[When]:
    """Return when ``text`` means, or ``None`` when it is not a time.

    ``meridiem`` ("am", "pm" or "evening") settles an hour that could be either. Raises
    :class:`Ambiguous` when it is needed, and :class:`WhenError` for a time
    that has passed or does not exist.
    """

    now = local(now)
    key = flatten(text).lower().strip(" .!?,")
    key = re.sub(r"\b([ap])\.\s?m\b\.?", r"\1m", key)
    key = re.sub(r"\s*,\s*", " ", key)
    if not key:
        return None
    try:
        span = duration(re.sub(r"^(?:in|after|for)\s+|\s+(?:from\s+now|time)$", "", key))
        if span is not None:
            try:
                instant = timestamp(now) + span.total_seconds()
                return When(from_timestamp(instant), instant=instant)
            except (ValueError, OSError):
                raise WhenError("That is too far away for me.") from None
        return _parse_clock(key, now, meridiem)
    except OverflowError:
        raise WhenError("That is too far away for me.") from None


def _parse_clock(key: str, now: datetime, meridiem: str) -> Optional[When]:
    repeat = part = weekday = ""
    today_constraint = bool(
        re.search(r"\bthis\s+(?:morning|afternoon|evening|night)\b", key)
    )
    found = _REPEAT.search(key)
    if found:
        repeat = WEEKDAYS if found["weekdays"] else WEEKLY if found["weekday"] else DAILY
        part, weekday = found["part"] or "", found["weekday"] or ""
        key = _cut(key, found)
    elif found := _CANNOT_REPEAT.search(key):
        rest = _CANNOT_REPEAT.sub(" ", key).strip()
        if rest and _parse_clock(rest, now, meridiem or "am") is None:
            return None  # A sentence that mentions "every month", not a time.
        raise WhenError(
            "I can only repeat something every day, every weekday or on one day of the "
            "week, such as 'every monday at 9am'."
        )
    if re.search(r"\btonight\b", key):
        part = "night"
        key = re.sub(r"\btonight\b", "today", key)

    clock = None
    ambiguous = False
    for pattern in _CLOCKS:
        found = pattern.search(key)
        if found:
            *clock, ambiguous = _clock(found)
            key = _cut(key, found)
            break
    midnight = bool(clock and found and found.groupdict().get("named") == "midnight")
    found = _PART.search(key)
    if found:
        part = part or found["part"]
        key = _cut(key, found)

    key = re.sub(r"\s+", " ", key)
    key = re.sub(r"^(?:on|by|at|for|in|from|this|starting)(?:\s+|$)|\s+(?:at|by|on|for)$", "", key)
    named_day: Optional[dates.NamedDate] = None
    told = re.match(rf"^({_DAY_NAMES})\s+(?:the\s+)?(?=\d|{_MONTH}\b)", key)
    if told:  # "friday 1 january" says the same day twice.
        key = key[told.end():]
    if key or weekday:
        try:
            named_day = dates.parse_date(key or weekday, now.date())
        except (dates.DateError, ValueError) as exc:
            raise WhenError(str(exc)) from None
        if named_day is None:
            return None
        if told and dates.WEEKDAY_NAMES[named_day.value.weekday()].lower() != told[1]:
            raise WhenError(f"{dates.format_date(named_day.value)} is not a {told[1].capitalize()}.")
    elif today_constraint:
        try:
            named_day = dates.parse_date("today", now.date())
        except (dates.DateError, ValueError) as exc:
            raise WhenError(str(exc)) from None
    if clock is None and named_day is None and not part and not repeat:
        return None

    day: date = named_day.value if named_day else now.date()
    ending_midnight = False
    if clock is None:
        clock = [_PART_HOURS.get(part, 9), 0]
    elif ambiguous:
        hour, minute = clock
        if not meridiem and part:
            meridiem = "am" if part == "morning" else (
                "evening" if part in ("evening", "night") else "pm"
            )
        if not meridiem and named_day and day == now.date() and not repeat:
            # "today at 5" in the afternoon can only be 17:00.
            if datetime.combine(day, time(hour % 12, minute)) <= now:
                meridiem = "pm"
        if not meridiem:
            raise Ambiguous(f"Is that {hour}:{minute:02d} in the morning or in the evening?")
        ending_midnight = hour == 12 and meridiem == "evening"
        if meridiem == "evening":
            meridiem = "am" if ending_midnight else "pm"
        clock = [hour % 12 + (12 if meridiem == "pm" else 0), minute]
    at = datetime.combine(day, time(*clock))
    if ending_midnight or (midnight and (named_day or repeat in (WEEKDAYS, WEEKLY))):
        if midnight:
            ending_midnight = True
        at += timedelta(days=1)  # "midnight on Friday" ends Friday.
    if repeat in (WEEKDAYS, WEEKDAYS_END):
        day_offset = 1 if ending_midnight else 0
        while at <= now or (at - timedelta(days=day_offset)).weekday() > 4:
            at += timedelta(days=1)
    elif at <= now:
        if named_day is None:
            at += timedelta(days=1)
        elif day == now.date() and key != "today" and named_day.relative and not today_constraint:
            at += timedelta(days=7)  # "tuesday at 9am", said on a Tuesday afternoon.
        else:
            raise WhenError(f"{describe(at, now).capitalize()} has already passed.")
    if ending_midnight:
        repeat = {WEEKDAYS: WEEKDAYS_END, WEEKLY: WEEKLY_END}.get(repeat, repeat)
    return When(at, repeat)


def split(text: str, now: datetime, max_chars: int = 0) -> Tuple[str, str]:
    """Split "call mum at 5pm" into ``("call mum", "at 5pm")``.

    The time may also come first, or be in two parts: "tomorrow to call mum at
    5pm" is ``("to call mum", "tomorrow at 5pm")``. Either part is empty when it
    is missing.
    """

    flat = flatten(text).strip().rstrip(" .!?")
    if max_chars and len(flat) > max_chars:
        raise WhenError(f"That reminder is more than {max_chars} characters.")
    words = flat.split(" ")

    def is_time(candidate: str) -> bool:
        if not _STARTS_LIKE_TIME.match(candidate):
            return False
        try:
            return parse(candidate, now) is not None
        except WhenError:
            return True

    last = next((i for i in range(len(words)) if is_time(" ".join(words[i:]))), len(words))
    trailing = " ".join(words[last:])
    first = next(
        (i for i in range(last - (not trailing), 0, -1) if is_time(" ".join(words[:i]).rstrip(",:"))), 0
    )
    leading = " ".join(words[:first]).rstrip(",:")

    def coordinated(one: str, other: str) -> bool:
        return is_time(one) and is_time(other) and not join(one, other, now)

    def reject_coordinated(one: str, other: str) -> None:
        if re.search(rf"\b(?:every|each)\s+{_DAY_NAMES}\b", one, re.IGNORECASE) and re.match(
            rf"(?:(?:every|each|on)\s+)?{_DAY_NAMES}\b", other, re.IGNORECASE
        ):
            raise WhenError("I can only repeat on one weekday per reminder. Please set separate reminders.")
        raise WhenError("Please give me one reminder time at a time.")

    def is_day(candidate: str) -> bool:
        if not _NAMES_DAY.search(candidate):
            return False
        try:
            return dates.parse_date(candidate, local(now).date()) is not None
        except (dates.DateError, ValueError):
            return False

    if leading and first < len(words) and words[first].lower() in ("and", "or"):
        for end in range(first + 2, len(words) + 1):
            other = " ".join(words[first + 1:end]).rstrip(",:")
            if coordinated(leading, other):
                reject_coordinated(leading, other)
    elif not leading and trailing and last > 1 and words[last - 1].lower() in ("and", "or"):
        for start in range(last - 1):
            if start and words[start - 1].lower() in _ABOUT:
                continue
            one = " ".join(words[start:last - 1]).rstrip(",:")
            if start and words[start].lower() == "for" and is_day(" ".join(words[start + 1:last - 1])):
                for end in range(last + 1, len(words) + 1):
                    day = " ".join(words[last:end]).rstrip(",:")
                    rest = " ".join(words[end:])
                    if is_day(day) and (not rest or is_time(rest)):
                        return " ".join(words[:end]), rest
            if coordinated(one, trailing):
                reject_coordinated(one, trailing)

    if leading and trailing:
        # "for tomorrow" says what the task is about, not when to be told.
        about = first < last and (
            words[last - 1].lower() in _ABOUT or words[last].lower() == "for"
        )
        both = "" if about else join(leading, trailing, now)
        if both:
            return " ".join(words[first:last]), both
        # "in 5 minutes to call mum at 5pm": the second time is part of the task.
        return " ".join(words[first:]), leading
    return " ".join(words[first:last]), leading or trailing


def join(first: str, second: str, now: datetime) -> str:
    """One time made of two parts, such as "7am" and "tomorrow", or ``""``.

    Two parts that each name a day are two times: "every monday" and "on friday".
    """

    if _NAMES_DAY.search(first) and _NAMES_DAY.search(second):
        return ""
    for both in (f"{first} {second}", f"{second} {first}"):
        try:
            if parse(both, now) is not None:
                return both
        except WhenError:
            return both
    return ""


def answers(text: str, now: datetime, is_request: Callable[[str], bool], meridiem: str = "") -> bool:
    """Whether ``text`` answers "for when?"; a time that cannot be used does, too."""

    try:
        return parse(text, now, meridiem) is not None
    except Ambiguous:
        return True
    except WhenError:
        return not is_request(text)


def following(at: datetime, repeat: str, now: datetime) -> Optional[datetime]:
    """The first repeat of ``at`` after ``now``, or ``None`` when it does not repeat."""

    if repeat not in (DAILY, WEEKDAYS, WEEKLY, WEEKDAYS_END, WEEKLY_END):
        return None
    now = local(now)
    step = 7 if repeat in (WEEKLY, WEEKLY_END) else 1
    if at <= now:
        at += timedelta(days=(now - at).days // step * step)
    while at <= now or (
        repeat in (WEEKDAYS, WEEKDAYS_END)
        and (at - timedelta(days=repeat == WEEKDAYS_END)).weekday() > 4
    ):
        at += timedelta(days=step)
    return at


def describe(at: datetime, now: datetime, seconds: bool = False) -> str:
    """Return "today at 19:00" or "on Friday, 1 January 2027 at 09:00"."""

    clock = at.strftime("%H:%M:%S" if seconds else "%H:%M")
    days = (at.date() - local(now).date()).days
    names = {0: "today", 1: "tomorrow", -1: "yesterday"}
    return f"{names.get(days) or 'on ' + dates.format_date(at.date())} at {clock}"


def describe_repeat(at: datetime, repeat: str) -> str:
    clock = at.strftime("%H:%M")
    if repeat in (WEEKLY, WEEKLY_END):
        day = at - timedelta(days=repeat == WEEKLY_END)
        night = " night" if repeat == WEEKLY_END else ""
        return f"every {dates.WEEKDAY_NAMES[day.weekday()]}{night} at {clock}"
    if repeat == WEEKDAYS_END:
        return f"every weekday night at {clock}"
    return f"every {'weekday' if repeat in (WEEKDAYS, WEEKDAYS_END) else 'day'} at {clock}"


def describe_span(span: timedelta) -> str:
    """Return "1 hour 5 minutes" for ``span``."""

    seconds = max(0, round(span.total_seconds()))
    parts = []
    for name, size in (("day", 86400), ("hour", 3600), ("minute", 60), ("second", 1)):
        count, seconds = divmod(seconds, size)
        if count:
            parts.append(f"{count} {name}{'' if count == 1 else 's'}")
    return " ".join(parts[:2]) or "0 seconds"
