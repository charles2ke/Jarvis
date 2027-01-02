"""One clarifying question at a time, kept in RAM only.

A skill that is missing something, such as the time of an alarm, calls
``SkillContext.ask``. The next message is offered to that skill's
``follow_up`` first; when it is not an answer, it is treated as a new request,
so a question never traps the conversation. Questions expire after
:data:`TIMEOUT` and are dropped by "never mind".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from jarvis.memory import Memory

PENDING_KEY = "pending_question"
LAST_ROUTE_KEY = "last_route"
TIMEOUT = timedelta(minutes=5)

CANCEL_PATTERN = (
    r"^\s*(?:(?:no|oh|actually)[,.]?\s+)?(?:never\s*mind|cancel(?:\s+(?:that|it))?"
    r"|forget\s+(?:about\s+)?(?:it|that)|leave\s+it|don'?t\s+bother|stop)\s*[.!]*\s*$"
)
_CANCEL = re.compile(CANCEL_PATTERN + r"|^\s*(?:no|nope|none|no\s+thanks?(?:\s+you)?)\s*[.!]*\s*$", re.I)


@dataclass
class Pending:
    """A question Jarvis asked and what it already knows."""

    skill: str
    question: str
    asked: datetime
    data: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Route:
    """How the last message was answered."""

    text: str
    skill: Optional[str]
    matched: str = ""
    follow_up: bool = False
    private: bool = False  # Never to be sent to a web search, even when re-routed.


def ask(memory: Memory, now: datetime, skill: str, question: str, data: Dict[str, Any]) -> str:
    memory.set_session(PENDING_KEY, Pending(skill, question, now, data))
    return question


def take(memory: Memory, now: datetime) -> Optional[Pending]:
    """Remove and return the open question, or ``None`` when it is missing or expired."""

    pending = memory.get_session(PENDING_KEY)
    memory.clear_session(PENDING_KEY)
    if not isinstance(pending, Pending) or not timedelta(0) <= now - pending.asked <= TIMEOUT:
        return None
    return pending


def is_cancel(text: str) -> bool:
    return bool(_CANCEL.match(text))
