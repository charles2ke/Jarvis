"""An opt-in home place, so "weather near me" works. It never leaves the memory
file except as the place name in a weather or alerts lookup the user asks for."""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any, Optional, Tuple

from jarvis import alerts, dates
from jarvis.memory import Memory
from jarvis.nl import VERBATIM_POLITE, flatten

KEY = "home_location"
_END = r"\s*[?!.]*\s*$"
_LOCATION_END = r"(?:\s*,?\s+please)?\s*[?!.]*\s*$"
_HOME = r"(?:my\s+)?(?:home\s+)?(?:location|town|city|home|place)"

PATTERNS = (
    VERBATIM_POLITE + r"(?:set|save|change)\s+(?:my\s+)(?:home\s+)?(?:location|town|city"
    r"|home)\s+(?:to|as|is)\s+(?P<set>.+?)" + _LOCATION_END,
    VERBATIM_POLITE + r"(?P<forget>forget|delete|clear|remove)\s+my\s+(?:home\s+)?"
    r"(?:location|town|city|home)" + _LOCATION_END,
    r"^\s*(?:what(?:'s|\s+is)|show(?:\s+me)?)\s+my\s+(?:saved\s+|home\s+)?(?:location|town)"
    + _LOCATION_END,
    r"^\s*where\s+(?:am\s+i|do\s+i\s+live)" + _LOCATION_END,
)
_NEAR_ME = re.compile(
    r"(?:near\s+|around\s+|close\s+to\s+)?(?:me|here|home|my\s+(?:home|house|place|location|area"
    r"|city|town))|where\s+i\s+(?:am|live)|outside",
    re.IGNORECASE,
)
_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)day"
_WHEN = (
    r"(?P<when>tomorrow|(?:the\s+)?day\s+after\s+tomorrow|(?:on\s+|this\s+|next\s+)?" + _DAY
    + r"|(?:this\s+|(?:on|at|over)\s+the\s+)weekend|(?:this|next)\s+week"
    r"|(?:(?:for|over|in)\s+)?the\s+(?:next|coming)\s+(?:(?:\w+)\s+days|few\s+days|week))"
)
_ASK = (
    r"^\s*(?:(?:what(?:'s|\s+is|\s+will)|how(?:'s|\s+is|\s+will)|show(?:\s+me)?|tell\s+me|give\s+me"
    r"|get|check)\s+)?(?:the\s+)?(?:weather(?:\s+(?:forecast|report))?|forecast)"
    r"(?:\s+(?:going\s+to\s+)?be)?(?:\s+like)?"
)
_IN = r"\s+(?:in|for|at|near|around)\s+(?P<place>[^?!]+?)"
_WILL = (
    r"^\s*(?:will\s+it|is\s+it\s+going\s+to)\s+(?:rain|snow|be\s+(?:hot|cold|warm|sunny|windy|wet"
    r"|dry|stormy|cloudy|freezing))"
)

FORECAST_PATTERNS = (
    _ASK + r"\s+" + _WHEN + r"(?:" + _IN + r")?" + _END,
    _ASK + _IN + r",?\s+" + _WHEN + _END,
    r"^\s*(?:(?:what(?:'s|\s+is)|show(?:\s+me)?|give\s+me|get)\s+)?(?:the\s+|an?\s+)?"
    r"(?P<days>\w+)[\s-]days?\s+(?:weather\s+)?(?:forecast|weather)(?:" + _IN + r")?" + _END,
    _WILL + r"\s+" + _WHEN + r"(?:" + _IN + r")?" + _END,
    _WILL + _IN + r",?\s+" + _WHEN + _END,
)


def home(memory: Memory) -> str:
    saved = memory.get(KEY)
    return saved if isinstance(saved, str) else ""


def resolve(memory: Memory, place: str) -> str:
    """``place``, or the saved home when it is missing or means "near me"."""

    if not place or _NEAR_ME.fullmatch(flatten(place)):
        return home(memory) or place
    return place


def handle(match: "re.Match[str]", context: Any) -> str:
    memory = context.memory
    groups = match.groupdict()
    if groups.get("set"):
        place = flatten(groups["set"]).strip(" .!?\"'")
        if _NEAR_ME.fullmatch(place):
            return "I cannot tell where that is. Name a place, such as 'set my location to Nairobi'."
        if len(place) > alerts.MAX_PLACE_CHARS:
            return "That place name is too long."
        memory.set(KEY, place)
        return (
            f"Saved {place} as your location, for weather and hazard alerts near you. "
            "I have not checked the spelling. Say 'forget my location' to delete it."
        )
    saved = home(memory)
    if groups.get("forget"):
        if not saved:
            return "I have no location saved for you."
        memory.clear(KEY)
        return "Done. I have forgotten your location."
    if not saved:
        return (
            "I do not know where you are. If you like, tell me with "
            "'set my location to Nairobi'; it is only kept in your memory file."
        )
    return f"You told me your location is {saved}."


def forecast_days(when: Optional[str], count: Optional[str], today: date) -> Optional[Tuple[date, date]]:
    """The first and last day of a forecast request, or ``None`` when it is unclear."""

    from jarvis.nl import words_to_number

    text = flatten(when or "").lower()
    number = re.search(r"\bthe\s+(?:next|coming)\s+(\w+)(?:\s+days)?$", text)
    amount = count or (number[1] if number else "")
    if amount:
        named = {"few": 3, "week": 7}.get(amount.lower())
        value = named or (int(amount[:6]) if amount.isdecimal() else words_to_number(amount))
        value = min(value or 0, 366)
        return (today, today + timedelta(days=int(value) - 1)) if value > 0 else None
    if "weekend" in text:
        saturday = today + timedelta(days=(5 - today.weekday()) % 7)
        return (today, today) if today.weekday() == 6 else (saturday, saturday + timedelta(days=1))
    if text.endswith("week"):
        monday = today - timedelta(days=today.weekday())
        if text.startswith("next"):
            return monday + timedelta(days=7), monday + timedelta(days=13)
        return today, monday + timedelta(days=6)
    found = dates.parse_date(re.sub(r"^on\s+", "", text), today)
    return (found.value, found.value) if found else None
