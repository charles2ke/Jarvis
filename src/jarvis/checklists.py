"""To-do and other named lists whose items can be ticked off.

The shopping list is the grocery list that :mod:`jarvis.companion` keeps, so
recipes and menus still add to it; only the ticks are stored here.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from jarvis import companion
from jarvis.memory import Memory
from jarvis.nl import VERBATIM_POLITE, flatten

SKILL = "checklists"
KEY = "checklists"
TICKED_KEY = companion.GROCERY_TICKED_KEY
SHOPPING, TODO = "shopping", "to-do"
MAX_LISTS = 30
MAX_ITEMS = 200
MAX_TEXT = 200
_LAST_LIST = companion.LAST_LIST_KEY

_NUMBER = r"(?:item\s+|number\s+|#)?(\d{1,3})"
_END = r"(?:\s+(?:please|kindly))?\s*[?!.]*\s*$"
_OUR = r"(?:(?:my|the|our)\s+)"
_SHOPPING = r"(?:grocery|groceries|shopping)"
_TODO = r"(?:to[\s-]?dos?|tasks?)"
_NAME = (
    r"(?P<list>(?!(?:" + _SHOPPING + r"|note|reading\s+comprehension|braille|this|that|a|an|my|the|our|do)\b)"
    r"[a-z][\w'-]*(?:\s+[\w'-]+){0,2}?)\s+(?:check)?list"
)
_WHERE = rf"(?:{_OUR}?{_NAME}|{_OUR}?(?P<todo>{_TODO}(?:\s+list)?)|{_OUR}(?P<bare>list))"
_ANY_LIST = (
    rf"(?:{_OUR}?(?:{_NAME}|(?P<shop>{_SHOPPING}(?:\s+list)?)|(?P<todo>{_TODO}(?:\s+list)?))"
    rf"|{_OUR}(?P<bare>list))"
)

PATTERNS = (
    # Adding. "... to my shopping list" is left to the grocery-list skill.
    VERBATIM_POLITE + r"(?!add\s+an?\s+note\b|write\s+(?:me\s+)?(?:\S+\s+){0,2}?"
    r"(?:poem|haiku|limerick|acrostic|couplet|verse|ode)\s+(?:about|for|on|in)\b)"
    r"(?:add|put|write)\s+(?P<add>(?s:.+?))\s+(?:to|on(?:to)?)\s+" + _WHERE + _END,
    VERBATIM_POLITE + r"(?:add|create|new)\s+(?:an?\s+)?(?:new\s+)?(?P<todo>to[\s-]?do|task)"
    r"(?:\s+item)?\s*(?::|\bto\b)\s*(?P<add>(?s:.+?))" + _END,
    VERBATIM_POLITE + r"(?P<todo>to[\s-]?do)\s*:\s*(?P<add>(?s:.+?))" + _END,
    VERBATIM_POLITE + r"(?P<create>make|create|start)\s+(?:me\s+)?an?\s+(?:new\s+)?(?:" + _NAME
    + r"|(?P<todo>" + _TODO + r"\s+list)|list\s+(?:called|named)\s+(?P<named>[a-z][\w' -]{0,40}?))"
    + _END,
    # Ticking. "cross X off my grocery list" still removes it, as before.
    VERBATIM_POLITE + r"(?:tick|check|cross|mark)\s+off\s+(?P<tick>.+?)"
    r"(?:\s+(?:on|from|off|in)\s+" + _ANY_LIST + r")?" + _END,
    VERBATIM_POLITE + r"(?!cross\b.*\b" + _SHOPPING + r")(?:tick|check|cross)\s+(?P<tick>.+?)\s+off"
    r"(?:\s+(?:of\s+)?" + _ANY_LIST + r")?" + _END,
    VERBATIM_POLITE + r"tick\s+(?P<tick>.+?)(?:\s+(?:on|in)\s+" + _ANY_LIST + r")?" + _END,
    VERBATIM_POLITE + r"(?:untick|uncheck)\s+(?P<untick>.+?)(?:\s+(?:on|in|from)\s+" + _ANY_LIST
    + r")?" + _END,
    VERBATIM_POLITE + r"mark\s+(?P<untick>.+?)\s+(?:as\s+)?(?:not|un)[\s-]?(?:done|finished|bought)"
    + _END,
    VERBATIM_POLITE + r"mark\s+(?P<tick>.+?)\s+(?:as\s+)?(?:done|finished|complete|completed|bought)"
    r"(?:\s+(?:on|in)\s+" + _ANY_LIST + r")?" + _END,
    # Removing and clearing.
    VERBATIM_POLITE + r"(?:clear|remove|delete)\s+(?:all\s+)?(?:the\s+|my\s+)?"
    r"(?P<sweep>done|finished|ticked(?:\s+off)?|completed?|checked(?:\s+off)?)"
    r"(?:\s+(?:items?|things|tasks|to[\s-]?dos))?(?:\s+(?:from|on|off|in)\s+" + _ANY_LIST + r")?"
    + _END,
    VERBATIM_POLITE + r"(?:remove|delete|take)\s+(?P<remove>.+?)\s+(?:off|from)\s+" + _WHERE + _END,
    VERBATIM_POLITE + r"(?P<drop>clear|empty|delete|remove)\s+" + _OUR + r"(?:" + _NAME
    + r"|(?P<todo>" + _TODO + r"(?:\s+list)?))" + _END,
    # Showing.
    r"^\s*(?:(?:show|list)\s+(?:me\s+)?|what(?:'s|\s+are)\s+)?(?:all\s+)?(?:of\s+)?my\s+"
    r"(?P<lists>(?:check)?lists)" + _END,
    r"^\s*(?:what|which)\s+(?P<lists>(?:check)?lists)\s+do\s+i\s+have" + _END,
    r"^\s*(?P<todo>what\s+do\s+i\s+(?:have|need)\s+to\s+do)(?:\s+(?:today|next))?" + _END,
    r"^\s*(?:(?:show|read|open)\s+(?:me\s+)?|what(?:'s|\s+is|\s+are)\s+(?:(?:left\s+)?on\s+)?)?"
    + _OUR + r"?(?P<todo>to[\s-]?do(?:s|\s+list)|tasks|task\s+list)" + _END,
    r"^\s*(?:(?:show|read|open)\s+(?:me\s+)?|what(?:'s|\s+is)\s+(?:left\s+)?on\s+)"
    + _OUR + _NAME + _END,
)


def _load(memory: Memory) -> Dict[str, List[Dict[str, Any]]]:
    saved = memory.get(KEY)
    lists = {}
    for name, entries in saved.items() if isinstance(saved, dict) else ():
        lists[name] = [
            {"text": entry["text"], "done": entry.get("done") is True}
            for entry in (entries if isinstance(entries, list) else [])
            if isinstance(entry, dict) and isinstance(entry.get("text"), str)
        ]
    return lists


def _save(memory: Memory, name: str, entries: List[Dict[str, Any]]) -> None:
    if name == SHOPPING:
        memory.set(companion.GROCERY_KEY, [entry["text"] for entry in entries])
        memory.set(TICKED_KEY, [entry["text"] for entry in entries if entry["done"]])
        return
    memory.set(KEY, {**_load(memory), name: entries})


def _entries(memory: Memory, name: str) -> Optional[List[Dict[str, Any]]]:
    if name == SHOPPING:
        ticked = companion.ticked_groceries(memory)
        return [{"text": text, "done": text in ticked} for text in companion.grocery_list(memory)]
    return _load(memory).get(name)


def open_items(memory: Memory, name: str = TODO) -> List[str]:
    """What is still to be done on the list, for the briefing."""

    return [entry["text"] for entry in _entries(memory, name) or [] if not entry["done"]]


def _named(groups: Dict[str, Optional[str]], memory: Memory) -> str:
    """The list a message names, or ``""``."""

    if groups.get("todo"):
        return TODO
    if groups.get("shop"):
        return SHOPPING
    if groups.get("bare"):
        return str(memory.get_session(_LAST_LIST) or "")
    return _canonical(groups.get("list") or groups.get("named") or "")


def _canonical(text: str) -> str:
    name = flatten(text).lower().strip(" .!?\"'")
    name = re.sub(r"^(?:(?:on|to(?!\s+dos?\b))\s+)?(?:(?:my|the|our)\s+)?|\s+(?:check)?list$", "", name)
    if re.fullmatch(_TODO, name):
        return TODO
    return SHOPPING if re.fullmatch(_SHOPPING, name) else name


def _split(text: str, name: str) -> List[str]:
    """Items separated by commas; "and" joins two items except in a to-do."""

    separator = r"\s*[,;]\s*(?:and\s+)?" + ("" if name == TODO else r"|\s+and\s+")
    parts = re.split(separator, flatten(text), flags=re.IGNORECASE)
    items = [part.strip().strip("\"“”").rstrip(".!?") for part in parts]
    if name != TODO:
        items = [re.sub(r"^(?:some|an?|the)\s+", "", item, flags=re.I) for item in items]
    return [item[:MAX_TEXT] for item in items if item]


def _show(memory: Memory, name: str) -> str:
    if name == SHOPPING:
        return companion.show_groceries(memory)
    entries = _entries(memory, name) or []
    if not entries:
        return f"Your {name} list is empty. Add to it with 'add ... to my {name} list'."
    left = sum(not entry["done"] for entry in entries)
    lines = "\n".join(
        f"{index}. [{'x' if entry['done'] else ' '}] {entry['text']}"
        for index, entry in enumerate(entries, 1)
    )
    return f"Your {name} list ({left} of {len(entries)} left):\n{lines}"


def _add(memory: Memory, name: str, text: str) -> str:
    memory.set_session(_LAST_LIST, name)
    if name == SHOPPING:
        return companion.add_to_groceries(memory, text)
    entries = _entries(memory, name)
    if entries is None and len(_load(memory)) >= MAX_LISTS:
        return f"You already have {MAX_LISTS} lists. Delete one first."
    entries = list(entries or [])
    added, known = [], []
    for item in _split(text, name):
        found = next((entry for entry in entries if entry["text"].lower() == item.lower()), None)
        if found is not None and not found["done"]:
            known.append(item)
        elif found is not None:
            found["done"] = False
            added.append(item)
        elif len(entries) < MAX_ITEMS:
            entries.append({"text": item, "done": False})
            added.append(item)
        else:
            return f"Your {name} list is full ({MAX_ITEMS} items). Nothing was added."
    if added:
        _save(memory, name, entries)
    parts = [f"Added to your {name} list: {', '.join(added)}."] if added else []
    if known:
        parts.append(f"Already on it: {', '.join(known)}.")
    return " ".join(parts) or "There was nothing to add."


def _matches(entry: Dict[str, Any], text: str) -> int:
    """2 when ``text`` is the item, 1 when all its words are in it, else 0."""

    key = re.sub(r"^(?:the|my|an?|some)\s+", "", flatten(text).lower())
    item = entry["text"].lower()
    if item == key:
        return 2
    words = re.findall(r"\w+", key)
    return int(bool(words) and set(words) <= set(re.findall(r"\w+", item)))


def _find(memory: Memory, text: str, name: str) -> List[Tuple[str, int]]:
    """Where the item is: exact matches when there are any, else partial ones."""

    names = [name] if name else [SHOPPING, *_load(memory)]
    number = re.fullmatch(_NUMBER, text.strip(), re.IGNORECASE)
    found = []
    for candidate in names:
        entries = _entries(memory, candidate) or []
        if number and name:
            index = int(number[1]) - 1
            return [(name, index)] if 0 <= index < len(entries) else []
        found += [
            (_matches(entry, text), candidate, index) for index, entry in enumerate(entries)
        ]
    best = max((score for score, *_ in found), default=0)
    return [(where, index) for score, where, index in found if best and score == best]


def _change(memory: Memory, action: str, where: str, indexes: List[int]) -> str:
    entries = list(_entries(memory, where) or [])
    texts = [entries[index]["text"] for index in indexes]
    if action == "remove":
        entries = [entry for index, entry in enumerate(entries) if index not in indexes]
    else:
        for index in indexes:
            entries[index]["done"] = action == "tick"
    _save(memory, where, entries)
    memory.set_session(_LAST_LIST, where)
    left = sum(not entry["done"] for entry in entries)
    done = {"tick": "Ticked off", "untick": "Unticked", "remove": "Removed"}[action]
    return f"{done} {', '.join(texts)} on your {where} list. {left} left.".replace(
        "Removed " + ", ".join(texts) + " on", "Removed " + ", ".join(texts) + " from"
    )


def _edit(action: str, text: str, name: str, context: Any) -> str:
    """Tick, untick or remove the items in ``text``."""

    memory = context.memory
    if not name and re.fullmatch(_NUMBER, text.strip(), re.IGNORECASE):
        name = str(memory.get_session(_LAST_LIST) or "")
    whole = _find(memory, text, name)
    wanted = [text] if len(whole) == 1 else (_split(text, "") or [text])
    chosen: Dict[str, List[int]] = {}
    missing = []
    for item in wanted:
        found = _find(memory, item, name)
        if not found:
            missing.append(item)
            continue
        places = list(dict.fromkeys(where for where, _ in found))
        if len(places) > 1:
            return context.ask(
                f"'{item}' is on your {' and '.join(places)} lists. Which list do you mean?",
                SKILL, slot="which", action=action, text=text,
            )
        if len(found) > 1:
            entries = _entries(memory, places[0]) or []
            options = "\n".join(f"{index + 1}. {entries[index]['text']}" for _, index in found)
            return context.ask(
                f"Which one do you mean?\n{options}",
                SKILL, slot="item", action=action, list=places[0],
                choices=[
                    {"index": index, "number": index + 1, "text": entries[index]["text"]}
                    for _, index in found
                ],
            )
        chosen.setdefault(places[0], []).append(found[0][1])
    replies = [_change(memory, action, where, indexes) for where, indexes in chosen.items()]
    if missing:
        place = f"your {name} list" if name else "any of your lists"
        replies.append(f"I could not find {', '.join(repr(item) for item in missing)} on {place}.")
    return " ".join(replies)


def handle(match: "re.Match[str]", context: Any) -> str:
    memory = context.memory
    groups = match.groupdict()
    name = _named(groups, memory)
    if groups.get("add"):
        if not name:
            return context.ask("Which list should that go on?", SKILL, slot="add", text=groups["add"])
        return _add(memory, name, groups["add"])
    if groups.get("create"):
        if _entries(memory, name):
            memory.set_session(_LAST_LIST, name)
            return _show(memory, name)
        if name != SHOPPING:
            if len(_load(memory)) >= MAX_LISTS:
                return f"You already have {MAX_LISTS} lists. Delete one first."
            _save(memory, name, [])
        memory.set_session(_LAST_LIST, name)
        return f"Your {name} list is ready. What should go on it? Say 'add ... to my {name} list'."
    for action in ("tick", "untick", "remove"):
        if groups.get(action):
            return _edit(action, groups[action], name, context)
    if groups.get("sweep"):
        names = [name] if name else [SHOPPING, *_load(memory)]
        count = 0
        for where in names:
            entries = _entries(memory, where) or []
            keep = [entry for entry in entries if not entry["done"]]
            count += len(entries) - len(keep)
            if len(keep) != len(entries):
                _save(memory, where, keep)
        return f"Cleared {count} finished item{'' if count == 1 else 's'}."
    if groups.get("lists"):
        lines = []
        for where in [SHOPPING, *_load(memory)]:
            entries = _entries(memory, where) or []
            if entries or where != SHOPPING:
                left = sum(not entry["done"] for entry in entries)
                lines.append(f"- {where}: {left} of {len(entries)} left")
        if not lines:
            return "You have no lists yet. Start one with 'add call the bank to my to-do list'."
        return "Your lists:\n" + "\n".join(lines)
    if name != TODO and _entries(memory, name) is None:
        unknown = f"You have no {name} list. Start it with 'add ... to my {name} list'."
        if re.search(r"\bon\s+(?:my|our)\s", match.string, re.IGNORECASE):
            return unknown
        # "what's on the A list" may be meant for another skill.
        from jarvis.skills import _continue_after

        return _continue_after(SKILL, match, context, default=unknown)
    if groups.get("drop"):
        lists = _load(memory)
        lists.pop(name, None)
        memory.set(KEY, lists) if lists else memory.clear(KEY)
        return f"Your {name} list is gone."
    memory.set_session(_LAST_LIST, name)
    return _show(memory, name)


def follow_up(text: str, data: Dict[str, Any], context: Any) -> Optional[str]:
    """Take the list or the item Jarvis asked about."""

    memory = context.memory
    if data["slot"] == "item":
        choices = data.get("choices") or []
        entries = _entries(memory, data["list"]) or []
        available = []
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            original = choice.get("text")
            if not isinstance(original, str):
                continue
            index = next(
                (i for i, entry in enumerate(entries)
                 if entry["text"].lower() == original.lower()),
                None,
            )
            if index is not None:
                available.append({
                    "index": index,
                    "number": choice.get("number", index + 1),
                    "text": entries[index]["text"],
                })

        if not available:
            return None

        def reask() -> str:
            options = "\n".join(
                f"{choice['number']}. {choice['text']}"
                for choice in available
            )
            question = f"Please choose one:\n{options}"
            return context.ask(
                question, SKILL, slot="item", action=data["action"],
                list=data["list"], choices=available,
            )

        cleaned = re.sub(r"\s+(?:please|kindly)$", "", text.strip().rstrip(".!?"), flags=re.I)
        number = re.fullmatch(r"(?:item\s+|number\s+|#)?(\d{1,3})", cleaned, re.I)
        if number:
            position = int(number[1])
            selected = next(
                (choice for choice in available if choice["number"] == position),
                None,
            )
            if selected is not None:
                return _change(memory, data["action"], data["list"], [selected["index"]])
            return reask()

        lower = cleaned.lower()
        exact = [
            choice for choice in available
            if choice["text"].lower() == lower
        ]
        if len(exact) == 1:
            return _change(memory, data["action"], data["list"], [exact[0]["index"]])

        partial = [
            choice for choice in available
            if _matches({"text": choice["text"], "done": False}, cleaned)
            and choice["text"].lower() != lower
        ]
        if len(partial) == 1:
            return _change(memory, data["action"], data["list"], [partial[0]["index"]])
        return None
    name = _canonical(text)
    if data["slot"] == "add":
        known = name in (TODO, SHOPPING) or _entries(memory, name) is not None
        if not known and not re.fullmatch(r"[a-z][\w'-]*(?:\s+[\w'-]+){0,2}", name):
            return None
        if not known and context.is_request(text):
            return None
        if not known and not re.search(r"\blist\W*$", text, re.IGNORECASE):
            if " " in name:
                return None
            return context.ask(
                f"You have no {name} list yet. Say '{name} list' to start one, or 'never mind'.",
                SKILL, slot="add", text=data["text"],
            )
        return _add(memory, name, data["text"])
    if name != SHOPPING and _entries(memory, name) is None:
        return None
    return _edit(data["action"], data["text"], name, context)
