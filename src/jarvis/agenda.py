"""Read a local calendar (.ics) file: no account and no network.

The file is only read, never copied or changed. Common repeats are worked out
(daily, weekly, monthly and yearly with INTERVAL, COUNT, UNTIL, BYDAY,
BYMONTHDAY, BYMONTH and EXDATE). A rule Jarvis cannot follow is reported
instead of being guessed.
"""

from __future__ import annotations

import calendar
import math
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Set, Tuple
from zoneinfo import ZoneInfo

from jarvis import dates, reminders, when
from jarvis.memory import Memory
from jarvis.nl import VERBATIM_POLITE, flatten

SKILL = "calendar"
KEY = "calendar_file"
ENV_VAR = "JARVIS_CALENDAR"
MAX_BYTES = 20_000_000
MAX_SHOWN = 30
#: How far a repeat is followed after skipping periods outside the requested range.
MAX_STEPS = 50_000
NEXT_DAYS = 366

_END = r"\s*[?!.]*\s*$"
_POLITE_END = r"(?:\s*,?\s*please)?\s*[?!.]*\s*$"
_CAL = r"(?:calendar|agenda|schedule|diary)"
_DAY = (
    r"(?P<day>today|tonight|tomorrow|(?:the\s+)?day\s+after\s+tomorrow|this\s+week|next\s+week"
    r"|(?:this|the)\s+weekend|(?:on\s+|this\s+|next\s+)?(?:mon|tues|wednes|thurs|fri|satur|sun)day"
    r"|on\s+[^?!]+?)"
)
PATTERNS = (
    VERBATIM_POLITE + r"(?:use|open|read|load|set)\s+(?:my\s+|the\s+)?" + _CAL
    + r"(?:\s+file)?(?:\s+(?:to|at|from))?\s+(?P<file>.+\.ics)[\"']?" + _POLITE_END,
    VERBATIM_POLITE + r"(?P<forget>forget|remove|stop\s+using)\s+my\s+" + _CAL + r"(?:\s+file)?" + _END,
    r"^\s*what(?:'s|\s+is|\s+do\s+i\s+have|\s+have\s+i\s+got)\s+(?:on\s+)?(?:for\s+|planned\s+|scheduled\s+)?"
    r"(?:(?:in|on)\s+my\s+" + _CAL + r"\s+)?(?:for\s+)?(?<=\s)(?<!is\s)(?<!'s\s)" + _DAY + _END,
    r"^\s*(?:(?:what(?:'s|\s+is)|show(?:\s+me)?|read|check)\s+)?(?:(?:on|in)\s+)?my\s+" + _CAL
    + r"(?:\s+(?:like\s+)?(?:for\s+)?" + _DAY + r")?" + _END,
    r"^\s*(?:(?:do\s+i\s+have|have\s+i\s+got|are\s+there)\s+(?:any|an)|what)\s+"
    r"(?:events?|meetings?|appointments?)(?:\s+(?:do\s+i\s+have|are\s+there))?\s+" + _DAY + _END,
    r"^\s*(?:what(?:'s|\s+is)|when(?:'s|\s+is))\s+my\s+(?P<next>next)\s+"
    r"(?:event|meeting|appointment)" + _END,
    r"^\s*am\s+i\s+(?P<free>free|busy)\s+" + _DAY + _END,
)

_WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_RULE_PARTS = {"FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTHDAY", "BYMONTH", "WKST"}
_DURATION = re.compile(
    r"([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$"
)


class CalendarError(ValueError):
    """The calendar cannot be read; the message says why."""


@dataclass
class Event:
    title: str
    start: datetime
    end: datetime
    all_day: bool = False
    place: str = ""


@dataclass
class _Entry:
    """A VEVENT as written: the first event and how it repeats."""

    uid: str
    event: Event
    rule: Dict[str, str] = field(default_factory=dict)
    extra: List[datetime] = field(default_factory=list)
    skipped: Set[datetime] = field(default_factory=set)
    skipped_instants: Set[datetime] = field(default_factory=set)
    skipped_floating: Set[datetime] = field(default_factory=set)
    replaces: Optional[datetime] = None
    replaces_instant: Optional[datetime] = None
    zone: Optional[tzinfo] = None
    cancelled: bool = False
    exact_duration: Optional[timedelta] = None


@dataclass
class Calendar:
    entries: List[_Entry]
    problems: List[str]


def _properties(text: str) -> Iterator[Tuple[str, Dict[str, str], str]]:
    """Yield the name, the parameters and the value of each unfolded line."""

    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        found = re.match(r"([A-Za-z0-9-]+)((?:;[^\s:;=]+=(?:\"[^\"]*\"|[^\":;]*))*):(.*)$", line)
        if found:
            pairs = re.findall(r";([^=;]+)=(\"[^\"]*\"|[^\";]*)", found[2])
            yield found[1].upper(), {key.upper(): value.strip('"') for key, value in pairs}, found[3]


def _text(value: str) -> str:
    value = re.sub(r"\\([nN,;\\])", lambda m: " " if m[1] in "nN" else m[1], value)
    return flatten(re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", value))[:200]


def _zone(name: str, problems: List[str]) -> Optional[tzinfo]:
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        note = f"I do not know the time zone '{name[:60]}', so those times are shown as written."
        if note not in problems:
            problems.append(note)
        return None


def _moment(value: str, zone: Optional[tzinfo]) -> Tuple[datetime, bool]:
    """Read a DATE or DATE-TIME in its own time zone; the flag is True for a date."""

    value = value.strip()
    if re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value, "%Y%m%d"), True
    moment = datetime.strptime(value.rstrip("Z"), "%Y%m%dT%H%M%S")
    if value.endswith("Z"):
        return moment.replace(tzinfo=timezone.utc), False
    return moment.replace(tzinfo=zone), False


def _local(moment: datetime) -> datetime:
    """``moment`` on this computer's clock, without its zone."""

    return datetime.fromtimestamp(moment.timestamp()) if moment.tzinfo else moment


def _duration(value: str) -> timedelta:
    found = _DURATION.match(value.strip())
    if not found:
        raise ValueError(value)
    weeks, days, hours, minutes, seconds = (int(part or 0) for part in found.groups()[1:])
    span = timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)
    return -span if found[1] == "-" else span


def _entry(properties: List[Tuple[str, Dict[str, str], str]], problems: List[str]) -> Optional[_Entry]:
    values = {name: (params, value) for name, params, value in properties}

    def read(params: Dict[str, str], value: str) -> Tuple[datetime, bool]:
        return _moment(value, _zone(params.get("TZID", ""), problems))

    uid = values.get("UID", ({}, ""))[1]
    recurrence = values.get("RECURRENCE-ID")
    cancelled = values.get("STATUS", ({}, ""))[1].strip().upper() == "CANCELLED"
    if recurrence and recurrence[0].get("RANGE"):
        range_name = recurrence[0]["RANGE"].upper()
        note = (
            f"Calendar recurrence range '{range_name}' is not supported, "
            "so those events may be incomplete."
        )
        if note not in problems:
            problems.append(note)
    if "DTSTART" not in values:
        if not uid or recurrence is None or not cancelled:
            return None
        original = read(*recurrence)[0]
        start = _local(original)
        title = _text(values.get("SUMMARY", ({}, ""))[1]) or "(no title)"
        return _Entry(
            uid=uid,
            event=Event(title, start, start),
            zone=start.tzinfo,
            replaces=start,
            replaces_instant=original.astimezone(timezone.utc) if original.tzinfo else None,
            cancelled=True,
        )

    start, all_day = read(*values["DTSTART"])
    if "DTEND" in values:
        end = read(*values["DTEND"])[0]
    elif "DURATION" in values:
        end = start + _duration(values["DURATION"][1])
    else:
        end = start + timedelta(days=1 if all_day else 0)
    title = _text(values.get("SUMMARY", ({}, ""))[1]) or "(no title)"
    entry = _Entry(
        uid=uid,
        event=Event(title, start, max(end, start) if bool(end.tzinfo) == bool(start.tzinfo) else start,
                    all_day, _text(values.get("LOCATION", ({}, ""))[1])),
        zone=start.tzinfo,
        cancelled=cancelled,
    )
    if "RRULE" in values:
        entry.rule = dict(
            part.split("=", 1) for part in values["RRULE"][1].strip().upper().split(";") if "=" in part
        )
    if "RECURRENCE-ID" in values:
        original = read(*values["RECURRENCE-ID"])[0]
        entry.replaces = _local(original)
        if original.tzinfo:
            entry.replaces_instant = original.astimezone(timezone.utc)
    for name, params, value in properties:
        value_type = params.get("VALUE", "").upper()
        if name == "RDATE" and value_type == "PERIOD":
            note = (
                f"'{title}' has a period-valued RDATE that I cannot work out, "
                "so calendar data may be incomplete."
            )
            if note not in problems:
                problems.append(note)
        elif name in ("EXDATE", "RDATE"):
            moments = [read(params, item)[0] for item in value.split(",") if item.strip()]
            if name == "EXDATE":
                entry.skipped |= {_local(moment) for moment in moments}
                entry.skipped_instants |= {
                    moment.astimezone(timezone.utc) for moment in moments if moment.tzinfo
                }
                entry.skipped_floating |= {moment for moment in moments if not moment.tzinfo}
            else:
                entry.extra += moments
    if (
        (entry.rule or entry.extra) and "DTEND" in values and not all_day
        and start.tzinfo is not None and end.tzinfo is not None
    ):
        entry.exact_duration = max(
            timedelta(), end.astimezone(timezone.utc) - start.astimezone(timezone.utc)
        )
    return entry


def parse(text: str) -> Calendar:
    """Read the events of an iCalendar file; damaged ones are reported and skipped."""

    if "BEGIN:VCALENDAR" not in text.upper():
        raise CalendarError("That file is not an iCalendar (.ics) file.")
    entries: List[_Entry] = []
    problems: List[str] = []
    damaged = depth = 0
    current: Optional[List[Tuple[str, Dict[str, str], str]]] = None
    for name, params, value in _properties(text):
        kind = value.strip().upper()
        if name == "BEGIN" and kind == "VEVENT":
            if current is not None:
                damaged += 1
            current, depth = [], 0
        elif current is None:
            continue
        elif name == "BEGIN":  # an alarm inside the event
            depth += 1
        elif name == "END" and kind == "VEVENT":
            try:
                entry = _entry(current, problems)
            except (ValueError, OverflowError, OSError):
                entry = None
            if entry is None:
                damaged += 1
            else:
                entries.append(entry)
            current = None
        elif name == "END":
            depth -= 1
        elif not depth:
            current.append((name, params, value))
    if current is not None:
        damaged += 1
    if damaged:
        problems.append(f"{damaged} event{'' if damaged == 1 else 's'} could not be read.")
    return Calendar(entries, problems)


def _month_days(year: int, month: int, rule: Dict[str, str], day: int) -> List[date]:
    """The days in one month that BYDAY and BYMONTHDAY pick, else ``day``."""

    length = calendar.monthrange(year, month)[1]
    every = [date(year, month, number) for number in range(1, length + 1)]
    if "BYMONTHDAY" in rule:
        numbers = {int(part) for part in rule["BYMONTHDAY"].split(",")}
        every = [item for item in every if item.day in numbers or item.day - length - 1 in numbers]
    elif "BYDAY" not in rule:
        return [item for item in every if item.day == day]
    if "BYDAY" in rule:
        picked = set()
        for part in rule["BYDAY"].split(","):
            found = re.fullmatch(r"([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)", part.strip())
            if not found:
                raise ValueError(part)
            same = [
                date(year, month, number)
                for number in range(1, length + 1)
                if date(year, month, number).weekday() == _WEEKDAYS[found[2]]
            ]
            if found[1]:
                position = int(found[1])
                if position and abs(position) <= len(same):
                    picked.add(same[position - 1 if position > 0 else position])
            else:
                picked |= set(same)
        every = [item for item in every if item in picked]
    return every


def _period_days(rule: Dict[str, str], first: date, step: int) -> List[date]:
    frequency = rule["FREQ"]
    interval = int(rule.get("INTERVAL", "1"))
    if interval < 1:
        raise ValueError("INTERVAL")
    months = {int(part) for part in rule["BYMONTH"].split(",")} if "BYMONTH" in rule else set()
    if frequency in ("DAILY", "WEEKLY"):
        named = rule.get("BYDAY")
        weekdays = {_WEEKDAYS[part.strip()] for part in named.split(",")} if named else set()
        if frequency == "WEEKLY":
            weekdays = weekdays or {first.weekday()}
            offset = (first.weekday() - _WEEKDAYS[rule.get("WKST", "MO")]) % 7
            week = first - timedelta(days=offset)
            days = [week + timedelta(days=7 * interval * step + index) for index in range(7)]
        else:
            days = [first + timedelta(days=interval * step)]
        month_days = (
            {int(part) for part in rule["BYMONTHDAY"].split(",")} if "BYMONTHDAY" in rule else set()
        )
        result = []
        for day in days:
            length = calendar.monthrange(day.year, day.month)[1]
            if (
                day >= first
                and (not weekdays or day.weekday() in weekdays)
                and (not months or day.month in months)
                and (
                    not month_days
                    or day.day in month_days
                    or day.day - length - 1 in month_days
                )
            ):
                result.append(day)
        return result
    if frequency == "MONTHLY":
        index = first.year * 12 + first.month - 1 + interval * step
        targets = [(index // 12, index % 12 + 1)]
        if months and targets[0][1] not in months:
            return []
    else:
        year = first.year + interval * step
        targets = [
            (year, month)
            for month in sorted(months or (range(1, 13) if "BYMONTHDAY" in rule else {first.month}))
        ]
    result = []
    for year, month in targets:
        if year > 9998:
            return []
        result.extend(day for day in _month_days(year, month, rule, first.day) if day >= first)
    return result


def _cycle_steps(rule: Dict[str, str]) -> int:
    interval = int(rule.get("INTERVAL", "1"))
    if interval < 1:
        raise ValueError("INTERVAL")
    frequency = rule["FREQ"]
    if frequency == "DAILY":
        return 146097 // math.gcd(interval, 146097)
    if frequency == "WEEKLY":
        return 146097 // math.gcd(7 * interval, 146097)
    if frequency == "MONTHLY":
        return 4800 // math.gcd(interval, 4800)
    return 400 // math.gcd(interval, 400)


def _step_at_or_before(rule: Dict[str, str], first: date, target: date) -> int:
    interval = int(rule.get("INTERVAL", "1"))
    if interval < 1:
        raise ValueError("INTERVAL")
    frequency = rule["FREQ"]
    if frequency == "DAILY":
        return max(0, (target - first).days // interval)
    if frequency == "WEEKLY":
        offset = (first.weekday() - _WEEKDAYS[rule.get("WKST", "MO")]) % 7
        week = first - timedelta(days=offset)
        return max(0, (target - week).days // (7 * interval))
    if frequency == "MONTHLY":
        distance = (target.year - first.year) * 12 + target.month - first.month
        return max(0, distance // interval)
    return max(0, (target.year - first.year) // interval)


def _count_before_step(rule: Dict[str, str], first: date, steps: int) -> int:
    """Count recurrence instances in skipped periods without expanding each one."""

    if not steps:
        return 0
    if rule["FREQ"] == "DAILY" and not {"BYDAY", "BYMONTHDAY", "BYMONTH"} & rule.keys():
        return steps
    count = len(_period_days(rule, first, 0))
    remaining = steps - 1
    cycle = _cycle_steps(rule)
    if remaining < cycle:
        return count + sum(len(_period_days(rule, first, step)) for step in range(1, steps))
    cycle_count = sum(len(_period_days(rule, first, step)) for step in range(1, cycle + 1))
    cycles, remainder = divmod(remaining, cycle)
    count += cycles * cycle_count
    first_remainder_step = 1 + cycles * cycle
    return count + sum(
        len(_period_days(rule, first, step))
        for step in range(first_remainder_step, first_remainder_step + remainder)
    )


def _repeat_days(rule: Dict[str, str], first: date, from_day: Optional[date] = None) -> Iterator[date]:
    """Every day the rule names, from ``first`` on, in order and without an end."""

    interval = int(rule.get("INTERVAL", "1"))
    if interval < 1:
        raise ValueError("INTERVAL")
    first_step = _step_at_or_before(rule, first, from_day) if from_day else 0
    for step in range(first_step, first_step + MAX_STEPS):
        if rule["FREQ"] == "MONTHLY" and (first.year * 12 + first.month - 1 + interval * step) // 12 > 9998:
            return
        if rule["FREQ"] == "YEARLY" and first.year + interval * step > 9998:
            return
        yield from _period_days(rule, first, step)


def _starts(
    entry: _Entry, until: datetime, problems: List[str], from_: Optional[datetime] = None
) -> Iterator[datetime]:
    """Each start of ``entry`` in its own zone, up to the local time ``until``."""

    start = entry.event.start
    rule = entry.rule
    if not rule:
        yield start
        yield from entry.extra
        return
    unsupported = (
        rule.get("FREQ") not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY")
        or not set(rule) <= _RULE_PARTS
        # "The 20th Monday of the year" counts weeks of the year, not of a month.
        or (rule.get("FREQ") == "YEARLY" and "BYDAY" in rule and "BYMONTH" not in rule)
        or (rule.get("FREQ") == "WEEKLY" and "BYMONTHDAY" in rule)
    )
    note = f"'{entry.event.title}' repeats in a way I cannot work out, so only its first date is included."
    if unsupported:
        problems.append(note)
        yield start
        return
    try:
        count = int(rule["COUNT"]) if "COUNT" in rule else None
        last = None
        last_instant = None
        if "UNTIL" in rule:
            moment, is_date = _moment(rule["UNTIL"], entry.zone)
            if entry.exact_duration is not None and not is_date:
                last_instant = moment.astimezone(timezone.utc)
            else:
                last = _local(moment) + (timedelta(days=1, seconds=-1) if is_date else timedelta(0))
        from_day = None
        if from_ is not None:
            try:
                if entry.exact_duration is not None:
                    lower = (from_.astimezone(timezone.utc) - entry.exact_duration).astimezone(entry.zone)
                else:
                    lower = from_.astimezone(entry.zone).replace(tzinfo=None) if entry.zone else _local(from_)
                    lower -= entry.event.end - start
                from_day = (lower - timedelta(days=1)).date()
            except OverflowError:
                from_day = date.min
        first_step = _step_at_or_before(rule, start.date(), from_day) if from_day else 0
        seen = _count_before_step(rule, start.date(), first_step) if count is not None else 0
        if count is None or seen < count:
            days = _repeat_days(rule, start.date(), from_day)
        else:
            days = ()
        for day in days:
            moment = datetime.combine(day, start.time(), start.tzinfo)
            here = _local(moment)
            past_end = (
                moment.astimezone(timezone.utc) > until.astimezone(timezone.utc)
                if entry.exact_duration is not None else here > until
            )
            past_last = (last and here > last) or (
                last_instant is not None and moment.astimezone(timezone.utc) > last_instant
            )
            if (count is not None and seen >= count) or past_last or past_end:
                break
            seen += 1
            yield moment
    except (ValueError, KeyError, OverflowError, OSError):
        problems.append(note)
        yield start
    yield from entry.extra


def between(calendar_: Calendar, start: datetime, end: datetime) -> Tuple[List[Event], List[str]]:
    """The events that overlap ``start`` to ``end`` (local time), and what was left out."""

    problems = list(calendar_.problems)
    replaced = {(entry.uid, entry.replaces) for entry in calendar_.entries if entry.replaces}
    replaced_instants = {
        (entry.uid, entry.replaces_instant) for entry in calendar_.entries
        if entry.replaces_instant is not None
    }
    replaced_floating = {
        (entry.uid, entry.replaces) for entry in calendar_.entries
        if entry.replaces is not None and entry.replaces_instant is None
    }
    found = []
    for entry_index, entry in enumerate(calendar_.entries):
        if entry.cancelled:
            continue
        span = entry.event.end - entry.event.start
        noted: List[str] = []
        try:
            for moment in _starts(entry, end, noted, start):
                here = _local(moment)
                if entry.exact_duration is not None and moment.tzinfo is not None:
                    instant = moment.astimezone(timezone.utc)
                    if instant in entry.skipped_instants or here in entry.skipped_floating or (
                        entry.replaces is None and (
                            (entry.uid, instant) in replaced_instants
                            or (entry.uid, here) in replaced_floating
                        )
                    ):
                        continue
                    end_instant = instant + entry.exact_duration
                    finish = _local(end_instant)
                    lower, upper = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
                    overlaps = instant < upper and (
                        end_instant > lower or (end_instant == instant and instant >= lower)
                    )
                    occurrence = (instant, end_instant)
                else:
                    if here in entry.skipped or (entry.replaces is None and (entry.uid, here) in replaced):
                        continue
                    finish = _local(moment + span)
                    overlaps = here < end and (finish > start or (finish == here and here >= start))
                    occurrence = (here, finish)
                if overlaps:
                    event = entry.event
                    found.append((
                        ("uid", entry.uid) if entry.uid else ("entry", entry_index),
                        Event(event.title, here, finish, event.all_day, event.place),
                        occurrence,
                    ))
        except (OverflowError, ValueError, OSError):
            noted.append(f"'{entry.event.title}' has a date I cannot use, so I left it out.")
        problems += [note for note in noted if note not in problems]
    unique = {}
    for identity, event, occurrence in found:
        unique[(identity, *occurrence, event.title, event.place)] = event
    return sorted(unique.values(), key=lambda e: (e.start.date(), not e.all_day, e.start)), problems


def calendar_path(memory: Memory, environ: Optional[Mapping[str, str]] = None) -> str:
    saved = memory.get(KEY)
    configured = (os.environ if environ is None else environ).get(ENV_VAR, "").strip()
    return saved if isinstance(saved, str) and saved else configured


def load(path: str) -> Calendar:
    file = Path(path).expanduser()
    try:
        if not file.is_file():
            raise CalendarError(f"There is no calendar file at {file}.")
        if file.stat().st_size > MAX_BYTES:
            raise CalendarError("That calendar file is too big for me (over 20 MB).")
        text = file.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        raise CalendarError(f"I could not read {file}: {exc.strerror or exc}.") from None
    return parse(text)


def line(event: Event, day: Optional[date] = None) -> str:
    """One event, such as "09:30–10:00 Stand-up (Room 2)"."""

    place = f" ({event.place})" if event.place else ""
    if event.all_day or (day and event.start.date() < day < event.end.date()):
        return f"All day: {event.title}{place}"
    start = "until " if day and event.start.date() < day else f"{event.start:%H:%M}"
    if start == "until ":
        return f"until {event.end:%H:%M} {event.title}{place}"
    if event.end == event.start and event.end.fold == event.start.fold:
        end = ""
    elif event.end.date() == event.start.date():
        end = f"–{event.end:%H:%M}"
        if event.end.fold > event.start.fold:
            end += " (clock goes back)"
    else:
        end = f"–{event.end:%a %H:%M}"
    return f"{start}{end} {event.title}{place}"


def day_range(text: str, today: date) -> Optional[Tuple[date, date]]:
    """The days a phrase such as "next week" covers."""

    key = re.sub(r"^on\s+", "", flatten(text or "today").lower())
    if key in ("today", "tonight"):
        return today, today
    monday = today - timedelta(days=today.weekday())
    if key == "this week":
        return today, monday + timedelta(days=6)
    if key == "next week":
        return monday + timedelta(days=7), monday + timedelta(days=13)
    if key.endswith("weekend"):
        saturday = today if today.weekday() == 6 else monday + timedelta(days=5)
        return max(saturday, today), monday + timedelta(days=6)
    found = dates.parse_date(key, today)
    return (found.value, found.value) if found else None


def day_lines(events: List[Event], day: date) -> List[str]:
    start = datetime.combine(day, time())
    end = start + timedelta(days=1)
    return [
        line(event, day)
        for event in events
        if event.start < end and (event.end > start or event.end == event.start >= start)
    ]


def _calendar_path_text(path: str) -> str:
    path = path.strip()
    while path.startswith(("\"", "'")):
        path = path[1:].strip()
    while path.endswith(("\"", "'")):
        path = path[:-1].strip()
    return os.path.abspath(os.path.expanduser(path))


def _use(path: str, context: Any) -> str:
    path = _calendar_path_text(path)
    try:
        found = load(path)
    except CalendarError as exc:
        return str(exc)
    context.memory.set(KEY, path)
    count = len(found.entries)
    return (
        f"I will read your calendar from {path} ({count} event{'' if count == 1 else 's'}). "
        "Only the path is remembered; say 'forget my calendar' to stop."
    )


def handle(match: "re.Match[str]", context: Any) -> str:
    memory, now = context.memory, when.local(context.now())
    groups = match.groupdict()
    if groups.get("file"):
        return _use(groups["file"], context)
    if groups.get("forget"):
        memory.clear(KEY)
        still = " JARVIS_CALENDAR still names one." if calendar_path(memory) else ""
        return f"Done. I have forgotten where your calendar is; the file is untouched.{still}"
    try:
        days = day_range(groups.get("day") or "", now.date())
    except ValueError as exc:
        return str(exc)
    if days is None:
        from jarvis.skills import _continue_after

        return _continue_after(SKILL, match, context)
    first, last = days
    path = calendar_path(memory)
    if not path:
        due = reminders.on_day(memory, now, first) if first == last else []
        question = "Which calendar file should I read? Give me the path of an .ics file."
        if due:
            question = "Reminders:\n" + "\n".join(f"- {item}" for item in due) + f"\n{question}"
        return context.ask(question, SKILL, slot="file", text=match.string)
    try:
        found = load(path)
    except CalendarError as exc:
        return str(exc)
    if groups.get("next"):
        events, problems = between(found, now, now + timedelta(days=NEXT_DAYS))
        events = [event for event in events if event.start > now]
        if not events:
            reply = "There is nothing in your calendar in the next year."
        else:
            event = events[0]
            clock = "" if event.all_day else f" at {event.start:%H:%M}"
            place = f" ({event.place})" if event.place else ""
            day = when.describe(event.start, now).rsplit(" at ", 1)[0]
            reply = f"Next is {event.title}{place}, {day}{clock}."
        return "\n".join([reply, *_problem_lines(problems)])
    start = datetime.combine(first, time())
    events, problems = between(found, start, datetime.combine(last, time()) + timedelta(days=1))
    lines, count = [], 0
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        entries = day_lines(events, day) + [
            f"{item} (in Jarvis)" for item in reminders.on_day(memory, now, day)
        ]
        count += len(entries)
        if entries:
            if first != last:
                lines.append(f"{dates.format_date(day)}:")
            lines += [f"- {entry}" for entry in entries]
    name = when.describe(start, now).rsplit(" at ", 1)[0] if first == last else (
        f"from {dates.format_date(first)} to {dates.format_date(last)}"
    )
    if not lines:
        reply = f"You have nothing in your calendar {name}."
        if groups.get("free"):
            reply = (
                f"I can't tell whether you are free {name}: calendar data is incomplete."
                if problems else f"You look free {name}: nothing is in your calendar."
            )
        return "\n".join([reply, *_problem_lines(problems)])
    if len(lines) > MAX_SHOWN:
        lines = [*lines[:MAX_SHOWN], f"... and more; I found {count} in all."]
    heading = f"Your calendar {name}:"
    if groups.get("free"):
        heading = f"You have {count} thing{'' if count == 1 else 's'} {name}:"
        if problems:
            heading = f"I can't tell whether you are free {name}: calendar data is incomplete.\n{heading}"
    return "\n".join([heading, *lines, *_problem_lines(problems)])


def _problem_lines(problems: List[str]) -> List[str]:
    return [f"Note: {problem}" for problem in problems[:5]]


def follow_up(text: str, data: Dict[str, Any], context: Any) -> Optional[str]:
    """Take the path of the calendar file, then answer the first question."""

    path = _calendar_path_text(text)
    if not path.lower().rstrip(".").endswith(".ics"):
        return None
    reply = _use(path.rstrip("."), context)
    if not calendar_path(context.memory):
        return context.ask(f"{reply} Which file should I read?", SKILL, slot="file", text=data["text"])
    skill = context.registry.get(SKILL)
    match = skill.match(data["text"]) if skill else None
    return f"{reply}\n{handle(match, context)}" if match else reply
