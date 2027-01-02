"""An opt-in contact book for Signal: names the user typed in, and nothing else.

"signal mom: running late" looks the name up here. The book lives in the
memory file, is never synchronised, and never overrides an emergency service.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from jarvis import signalmessenger
from jarvis.memory import Memory
from jarvis.nl import VERBATIM_POLITE, flatten

KEY = "contacts"
MAX_CONTACTS = 200
_END = r"(?:\s*,?\s+please)?\s*[?!.]*\s*$"
_NAME = r"(?P<name>[^\W\d_][\w'’. -]{0,39}?)"
_ADDRESS = r"(?P<address>(?:\+|plus\s*)?\(?\d[\d\s().\-]*\d|(?:u:|@)\S+)"
_EXPLICIT_ADDRESS = r"(?P<address>\+\(?\d[\d\s().\-]*\d|plus\s+\(?\d[\d\s().\-]*\d|(?:u:|@)\S+)"

PATTERNS = (
    VERBATIM_POLITE + r"(?:add|save|set|store)\s+(?:a\s+)?(?:new\s+)?(?:signal\s+)?contact[:,]?\s+"
    + _NAME + r"(?:\s*[:,=]\s*|\s+(?:as|is|at|on|with)\s+|\s+)" + _ADDRESS + _END,
    VERBATIM_POLITE + r"(?:add|save|set|store)\s+" + _NAME
    + r"\s+(?:as|is|at|on|with)\s+" + _EXPLICIT_ADDRESS
    + r"(?:\s+(?:to|in)\s+my\s+contacts)?\s*" + _END,
    VERBATIM_POLITE + r"(?:add|save|store)\s+" + _NAME
    + r"\s+as\s+" + _ADDRESS + r"\s+(?:to|in)\s+my\s+contacts" + _END,
    VERBATIM_POLITE + r"(?:add|save|store)\s+" + _NAME
    + r"\s+to\s+my\s+contacts\s+(?:as|at|with)\s+" + _ADDRESS + _END,
    VERBATIM_POLITE + r"(?:save|set|add)\s+" + _NAME + r"(?:'s|’s)\s+(?:signal\s+|phone\s+)?"
    r"(?:number|username)\s+(?:as|to|is)\s+" + _ADDRESS + _END,
    VERBATIM_POLITE + r"(?P<forget>forget|delete|remove)\s+(?:the\s+|my\s+)?contact\s+" + _NAME + _END,
    VERBATIM_POLITE + r"(?P<forget>delete|remove)\s+" + _NAME + r"\s+from\s+my\s+contacts" + _END,
    VERBATIM_POLITE + r"(?P<clear>forget|delete|clear)\s+(?:all\s+)?my\s+contacts" + _END,
    r"^\s*(?:(?:show|list)\s+(?:me\s+)?|what\s+are\s+)?my\s+contacts" + _END,
)


def _key(name: str) -> str:
    name = flatten(name).strip(" .,!?\"'").lower()
    return re.sub(r"^my\s+", "", name)


def book(memory: Memory) -> Dict[str, Dict[str, str]]:
    saved = memory.get(KEY)
    return {
        key: entry
        for key, entry in (saved.items() if isinstance(saved, dict) else ())
        if isinstance(entry, dict)
        and isinstance(entry.get("name"), str)
        and isinstance(entry.get("address"), str)
    }


def find(memory: Optional[Memory], name: str) -> Optional[signalmessenger.Recipient]:
    """The saved recipient called ``name``, or ``None``."""

    if signalmessenger.is_explicit_username(name):
        return None
    try:
        signalmessenger.parse_recipient(name)
        return None  # A number, a username or Note to Self is not a name.
    except signalmessenger.EmergencyServiceError:
        return None
    except signalmessenger.SignalError:
        entry = book(memory).get(_key(name)) if memory is not None else None
    if entry is None:
        return None
    try:
        return signalmessenger.parse_recipient(entry["address"])
    except signalmessenger.SignalError:  # edited by hand into something unusable
        return None


def handle(match: "re.Match[str]", context: Any) -> str:
    memory = context.memory
    groups = match.groupdict()
    entries = book(memory)
    if groups.get("clear"):
        memory.clear(KEY)
        return "Done. I have forgotten all your contacts." if entries else "You have no contacts saved."
    name = flatten(groups.get("name") or "").strip(" .,!?\"'")
    if groups.get("forget"):
        if _key(name) not in entries:
            return f"You have no contact called {name}."
        del entries[_key(name)]
        memory.set(KEY, entries) if entries else memory.clear(KEY)
        return f"Done. I have forgotten {name}."
    if groups.get("address"):
        try:
            signalmessenger.parse_recipient(name)
        except signalmessenger.EmergencyServiceError:
            return f"'{name}' names an emergency service, so I will not save it as a contact."
        except signalmessenger.SignalError:
            pass  # An ordinary name, which is what a contact needs.
        else:
            return f"'{name}' already means something to Signal. Please choose another name."
        try:
            recipient = signalmessenger.parse_recipient(groups["address"])
        except signalmessenger.SignalError as exc:
            return str(exc)
        if _key(name) not in entries and len(entries) >= MAX_CONTACTS:
            return f"Your contact book is full ({MAX_CONTACTS})."
        display = re.sub(r"^my\s+", "", name, flags=re.IGNORECASE)
        entries[_key(name)] = {"name": display, "address": recipient.address()}
        memory.set(KEY, entries)
        return (
            f"Saved {display} as {recipient.address()}. "
            f"Now 'signal {display}: your message' reaches them."
        )
    if not entries:
        return "You have no contacts saved. Add one with 'add contact Mom +254712345678'."
    lines = [f"- {entry['name']}: {entry['address']}" for _, entry in sorted(entries.items())]
    return "Your contacts, kept only in your memory file:\n" + "\n".join(lines)
