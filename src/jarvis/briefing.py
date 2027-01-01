"""A short briefing: calendar, reminders, to-do list, weather and hazards.

It is prepared when the user says "brief me". Jarvis never offers one by
itself unless the user schedules it, and then once a day while Jarvis runs.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta
from typing import Any, Dict, List, Optional

from jarvis import agenda, alerts, checklists, dates, places, projects, reminders, when
from jarvis.memory import Memory
from jarvis.nl import VERBATIM_POLITE

SKILL = "briefing"
KEY = "briefing"
_END = r"\s*[?!.]*\s*$"
_BRIEF = r"(?:(?P<brief_period>morning|daily|evening)\s+)?(?:briefing|brief)"
PATTERNS = (
    VERBATIM_POLITE + r"(?P<off>cancel|stop|turn\s+off|disable|delete|remove)\s+(?:my\s+|the\s+)?"
    r"(?:scheduled\s+)?" + _BRIEF + r"s?" + _END,
    VERBATIM_POLITE + r"(?:schedule|set\s+up|start|give\s+me|send\s+me)\s+(?:me\s+)?(?:an?\s+|my\s+"
    r"|the\s+)?" + _BRIEF + r"\s+(?P<when>(?:every|each|daily|at|on\s+weekdays).*?)"
    r"(?P<needed>,?\s+(?:but\s+)?only\s+(?:if|when)\s+(?:something|anything)\s+.+?)?" + _END,
    VERBATIM_POLITE + r"(?P<ask>schedule|set\s+up)\s+(?:an?\s+|my\s+|the\s+)?" + _BRIEF + _END,
    r"^\s*(?:when\s+is|show)\s+(?P<show>my\s+(?:scheduled\s+)?" + _BRIEF + r"(?:\s+schedule)?)" + _END,
    VERBATIM_POLITE + r"(?:brief\s+me|(?:give\s+me\s+|read\s+(?:me\s+)?)?(?:my\s+|the\s+|an?\s+)?"
    + _BRIEF + r")(?:\s+(?:now|today|for\s+today))?" + _END,
)


def _saved(memory: Memory) -> Optional[Dict[str, Any]]:
    entry = memory.get(KEY)
    try:
        due = datetime.fromisoformat(entry["due"]).replace(tzinfo=None)
        if entry["repeat"] in (
            when.DAILY, when.WEEKDAYS, when.WEEKLY, when.WEEKDAYS_END, when.WEEKLY_END
        ):
            return {"due": due, "repeat": entry["repeat"], "only_if_needed": bool(entry["only_if_needed"])}
    except (TypeError, KeyError, ValueError):
        pass
    return None


def claim(memory: Memory, now: datetime) -> Optional[bool]:
    """When the briefing is due, move it to its next time and return ``only_if_needed``.

    A briefing missed by more than three hours is skipped, so an evening start
    does not bring the morning's.
    """

    entry = _saved(memory)
    now = when.local(now)
    if entry is None or entry["due"] > now:
        return None
    grace = timedelta(hours=3)
    last_recent = when.following(
        entry["due"], entry["repeat"], now - grace - timedelta(microseconds=1)
    )
    late = last_recent is None or last_recent > now
    following = when.following(entry["due"], entry["repeat"], now)
    try:
        memory.set(KEY, {**entry, "due": (following or now).isoformat()})
    except OSError:
        pass  # Moved on in RAM at least, so this session briefs once.
    return None if late else entry["only_if_needed"]


def compose(
    memory: Memory, now: datetime, web: bool = True, only_if_needed: bool = False
) -> str:
    """The briefing, or ``""`` when nothing needs attention and that was asked for."""

    now = when.local(now)
    today = now.date()
    lines: List[str] = []
    needs = False
    path = agenda.calendar_path(memory)
    if path:
        try:
            midnight = datetime.combine(today, time())
            events, warnings = agenda.between(agenda.load(path), midnight, midnight + timedelta(days=1))
            entries = agenda.day_lines(events, today)
            if warnings:
                summary = "; ".join(entries) if entries else "calendar data is incomplete"
                lines.append("Calendar: " + summary + ". " + " ".join(warnings))
                needs = True
            else:
                lines.append("Calendar: " + ("; ".join(entries) or "nothing today") + ".")
                needs = needs or bool(entries)
        except agenda.CalendarError as exc:
            lines.append(f"Calendar: {exc}")
            needs = True
    due = reminders.on_day(memory, now, today)
    if due:
        lines.append("Reminders: " + "; ".join(due) + ".")
        needs = True
    todo = checklists.open_items(memory)
    if todo:
        more = f" and {len(todo) - 5} more" if len(todo) > 5 else ""
        lines.append(f"To do: {', '.join(todo[:5])}{more}.")
        needs = True
    home = places.home(memory)
    if home and web:
        for title, read in (("Weather", alerts.weather), ("Hazards", alerts.hazards)):
            try:
                reply = read(home)
                if title == "Hazards":
                    incomplete = any(
                        marker in reply
                        for marker in ("may be incomplete", "because none of the feeds answered")
                    )
                    needs = needs or not reply.startswith("No hazard alerts") or incomplete
                lines.append(reply)
            except (alerts.AlertsError, projects.ProjectError, projects.ProjectUnavailable) as exc:
                lines.append(f"{title}: not available ({str(exc).splitlines()[0]})")
                needs = needs or title == "Hazards"
    elif home:
        lines.append("Weather: web access is off, so I did not check.")
    if only_if_needed and not needs:
        return ""
    if not lines:
        lines.append("Nothing is planned, and there is nothing on your to-do list.")
    if not home:
        lines.append("(Say 'set my location to ...' to add the weather and hazard alerts.)")
    return f"Briefing: {dates.format_date(today)}\n" + "\n".join(lines)


def _schedule(
    text: str, only_if_needed: bool, context: Any, period: Optional[str] = None
) -> str:
    now = context.now()
    # A plain "at 7:30" is a morning briefing unless the user says otherwise.
    if re.search(r"\bmorning\b", text, re.I):
        meridiem = "am"
    elif re.search(r"\b(?:evening|night|afternoon)\b", text, re.I):
        meridiem = "pm"
    else:
        meridiem = "pm" if period and period.lower() == "evening" else "am"
    try:
        moment = when.parse(text, now, meridiem)
    except when.WhenError as exc:
        return str(exc)
    if moment is None:
        return "I could not read that time. Try 'schedule a briefing every day at 7:30am'."
    repeat = moment.repeat or when.DAILY
    context.memory.set(
        KEY, {"due": moment.at.isoformat(), "repeat": repeat, "only_if_needed": only_if_needed}
    )
    quiet = ", only when something needs attention" if only_if_needed else ""
    return (
        f"I will brief you {when.describe_repeat(moment.at, repeat)}{quiet}, while I am running. "
        "Say 'cancel my briefing' to stop."
    )


def handle(match: "re.Match[str]", context: Any) -> str:
    memory = context.memory
    groups = match.groupdict()
    if groups.get("off"):
        if _saved(memory) is None:
            return "No briefing is scheduled."
        memory.clear(KEY)
        return "Done. I will not brief you unless you ask."
    if groups.get("ask"):
        return context.ask(
            "When should I brief you, for example 'every weekday at 7:30am'?",
            SKILL,
            period=groups.get("brief_period"),
        )
    if groups.get("when"):
        return _schedule(
            groups["when"], bool(groups.get("needed")), context, groups.get("brief_period")
        )
    if groups.get("show"):
        entry = _saved(memory)
        if entry is None:
            return "No briefing is scheduled. Try 'schedule a briefing every day at 7:30am'."
        return f"Your briefing is {when.describe_repeat(entry['due'], entry['repeat'])}."
    if context.notify is not None and places.home(memory) and context.web_search != "off":
        context.notify("(preparing your briefing...)")
    return compose(memory, context.now(), web=context.web_search != "off")


def follow_up(text: str, data: Dict[str, Any], context: Any) -> Optional[str]:
    meridiem = "pm" if data.get("period") == "evening" else "am"
    qualifier = re.search(
        r"\s*,?\s*(?:but\s+)?only\s+(?:if|when)\s+(?:something|anything)\s+.*",
        text,
        re.IGNORECASE,
    )
    only_if_needed = bool(data.get("only_if_needed")) or qualifier is not None
    time_text = text[:qualifier.start()].rstrip(" ,") if qualifier else text
    if not when.answers(time_text, context.now(), context.is_request, meridiem):
        return None
    return _schedule(time_text, only_if_needed, context, data.get("period"))
