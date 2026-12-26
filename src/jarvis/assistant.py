"""The Jarvis assistant engine."""

from __future__ import annotations

from datetime import datetime
from typing import Callable, List, Optional

from jarvis import companion, websearch
from jarvis.memory import Memory
from jarvis.nl import normalize
from jarvis.skills import (
    FALLBACK_RESPONSE,
    SkillContext,
    SkillRegistry,
    answer_unknown,
    build_default_registry,
)


# These intents have fixed conversational inputs rather than user-supplied payloads.
_TRAILING_WAKE_CONVERSATION_SKILLS = frozenset(
    {"about-jarvis", "date", "greeting", "joke", "time"}
)


class Assistant:
    """Routes user requests to the first skill that understands them.

    ``web_search`` says when the web may be searched: ``"auto"`` also looks up
    factual questions that no skill answers, ``"manual"`` (the default) only
    when asked, and ``"off"`` never. ``notify`` receives progress notes, such
    as "(searching Wikipedia...)", while a slow skill works.
    """

    def __init__(
        self,
        registry: Optional[SkillRegistry] = None,
        memory: Optional[Memory] = None,
        now: Callable[[], datetime] = datetime.now,
        name: str = "Jarvis",
        web_search: str = "manual",
        notify: Optional[Callable[[str], None]] = None,
    ) -> None:
        if web_search not in websearch.MODES:
            raise ValueError(
                f"web_search must be one of {', '.join(websearch.MODES)}, not {web_search!r}."
            )
        self._default_name = name
        self.memory = memory if memory is not None else Memory()
        self.registry = registry if registry is not None else build_default_registry()
        self.history: List[tuple[str, str]] = []
        self._context = SkillContext(
            memory=self.memory,
            registry=self.registry,
            now=now,
            history=self.history,
            web_search=web_search,
            notify=notify,
        )

    @property
    def name(self) -> str:
        """The name chosen with 'call yourself ...', else the constructor's."""

        chosen = self.memory.get(companion.NAME_KEY)
        return companion.assistant_name(self.memory) if chosen else self._default_name

    def greet(self) -> str:
        user = self.memory.get("user_name")
        who = f" {user}" if user else ""
        greeting = (
            f"{self.name} online.{who and ' Welcome back' + who + '.'}"
            " Type 'help' to see what I can do, 'help <topic>' to narrow it down,"
            " or 'exit' to leave."
        )
        ideas = companion.greeting_suggestions(self.memory, self._context.now())
        if ideas:
            greeting += "\n" + "\n".join(f"Suggestion: {idea}" for idea in ideas)
        return greeting

    def respond(self, message: str) -> str:
        """Return the assistant reply for ``message``."""

        text = (message or "").strip()
        if not text:
            return "I am listening."
        text = companion.strip_wake_name(text, self.memory)
        self._context.text = text
        resolved = self._resolve(text)
        if resolved is None:
            reply = answer_unknown(text, self._context) or FALLBACK_RESPONSE
        else:
            skill, match = resolved
            reply = skill.handler(match, self._context)
        self.history.append((text, reply))
        return reply

    def _resolve(self, text: str):
        """Resolve ``text``, falling back to its normalized form.

        The normalized form only wins when it reaches a skill that was
        registered earlier — that is, a more specific one — so plain text
        keeps its usual routing. A trailing custom name is tried only as a
        fallback for fixed conversational intents. An identity question can
        also take precedence over a generic encyclopedia match.
        """

        resolved = self._resolve_command(text)
        addressed = companion.strip_trailing_wake_name(text, self.memory)
        if addressed != text:
            conversation = self._resolve_command(addressed)
            if (
                conversation is not None
                and conversation[0].name in _TRAILING_WAKE_CONVERSATION_SKILLS
                and (
                    resolved is None
                    or resolved[0].name in _TRAILING_WAKE_CONVERSATION_SKILLS
                    or (resolved[0].name == "encyclopedia" and conversation[0].name == "about-jarvis")
                )
            ):
                return conversation
        return resolved

    def _resolve_command(self, text: str):
        direct = self.registry.resolve(text)
        normalized = normalize(text)
        if not normalized or normalized == text:
            return direct
        rewritten = self.registry.resolve(normalized)
        if rewritten is None:
            return direct
        if direct is None:
            return rewritten
        order = {skill.name: index for index, skill in enumerate(self.registry)}
        if order[rewritten[0].name] < order[direct[0].name]:
            return rewritten
        return direct
