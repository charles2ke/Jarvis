"""The Jarvis assistant engine."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import datetime
from typing import Callable, List, Optional

from jarvis import (
    briefing,
    companion,
    contacts,
    dialogue,
    listen,
    notifications,
    reminders,
    signalmessenger,
    websearch,
)
from jarvis.memory import Memory
from jarvis.nl import normalize
from jarvis.skills import (
    CRISIS_RESPONSE,
    FALLBACK_RESPONSE,
    SkillContext,
    SkillRegistry,
    _SIGNAL_SAVED,
    _never_search,
    _signal_message,
    answer_unknown,
    build_default_registry,
)


# These intents have fixed conversational inputs rather than user-supplied payloads.
_TRAILING_WAKE_CONVERSATION_SKILLS = frozenset(
    {"about-jarvis", "date", "greeting", "joke", "time"}
)

# Skills about the conversation itself: "why" explains the message before them.
_META_SKILLS = frozenset({"why", "correct-route", "never-mind", "listen"})

# Messages to other people and calls for help are never the answer to a question.
_NEVER_AN_ANSWER = frozenset(
    {
        "crisis-support",
        "signal-message",
        "emergency-numbers",
        "emergency-call",
        "emergency-text",
        "emergency-share",
    }
)


class _FollowUpPrivateTurns(set):
    """Track privacy marks made while a follow-up is being considered."""

    def __init__(self, turns):
        super().__init__(turns)
        self.added = set()

    def add(self, turn):
        self.added.add(turn)
        super().add(turn)

    def update(self, *others):
        for other in others:
            for turn in other:
                self.add(turn)

    def __ior__(self, other):
        self.update(other)
        return self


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
            dispatch=self._route,
        )
        # Reminders are checked from a background thread while a session waits.
        self._lock = threading.RLock()
        # A reply remains one conversation turn even when recording releases _lock.
        self._response_lock = threading.RLock()
        self._private = False
        self._notifications_failed = False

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

    def _strip_wake_name(self, text: str) -> str:
        return companion.strip_wake_name(text, {companion.NAME_KEY: self.name})

    def respond(self, message: str) -> str:
        """Return the assistant reply for ``message``."""

        text = (message or "").strip()
        if not text:
            return "I am listening."
        with self._response_lock, self._lock:
            text = self._strip_wake_name(text)
            self._private = False
            previous = self.memory.get_session(dialogue.LAST_ROUTE_KEY)
            reply = self._follow_up(text)
            if self._private:
                self._context.private_turns.add(len(self.history))
            # The mark goes with the route, which may outlast this history.
            route = self.memory.get_session(dialogue.LAST_ROUTE_KEY)
            if route is not previous and len(self.history) in self._context.private_turns:
                route.private = True
            # A re-routed message is remembered as the message that was answered.
            self.history.append((self._context.text, reply))
        return reply

    def _follow_up(self, text: str) -> str:
        """Answer ``text``, as the reply to an open question when there is one."""

        context = self._context
        context.text = text
        resolved = self._resolve(text)
        if resolved is not None and resolved[0].name == "listen":
            dispatch = context.dispatch

            def follow_transcript(message: str) -> str:
                context.dispatch = dispatch
                message = self._strip_wake_name(message)
                transcript_skill = self._resolve(message)
                if transcript_skill is not None and transcript_skill[0].name == "listen":
                    return "I will not start another recording from a transcript."
                return self._follow_up(message)

            context.dispatch = follow_transcript
            try:
                return self._route(text)
            finally:
                context.dispatch = dispatch
        pending = dialogue.take(self.memory, context.now())
        if pending is None or _never_search(context, text):
            return self._route(text)
        resolved = self._resolve(text)
        urgent = resolved is not None and resolved[0].name in _NEVER_AN_ANSWER
        if dialogue.is_cancel(text):
            return "Okay, never mind."
        skill = self.registry.get(pending.skill)
        if skill is not None and skill.follow_up is not None and not urgent:
            # A callback may delegate before deciding whether it accepted the answer.
            turn = len(context.history)
            private_turns = context.private_turns
            scoped_turns = _FollowUpPrivateTurns(private_turns)
            set.add(scoped_turns, turn)
            context.private_turns = scoped_turns
            reply = None
            completed = False
            context.answered_by = None
            try:
                reply = skill.follow_up(text, pending.data, context)
                completed = True
            finally:
                context.private_turns = private_turns
                if completed:
                    private_turns.update(index for index in scoped_turns if index != turn)
                    if reply is not None or turn in scoped_turns.added:
                        private_turns.add(turn)
            if reply is not None:
                self._private = True
                answered = skill.name if context.answered_by is None else context.answered_by or None
                self.memory.set_session(
                    dialogue.LAST_ROUTE_KEY,
                    dialogue.Route(text, answered, pending.question, follow_up=True),
                )
                return reply
        reply = self._route(text)
        if self.memory.get_session(dialogue.PENDING_KEY) is not None:
            return reply  # A newer question took the place of the old one.
        return (
            f"{reply}\n(I took that as a new request and dropped my question: "
            f"{pending.question.splitlines()[0]})"
        )

    def _route(self, text: str, skill_name: str = "") -> str:
        """Answer ``text`` with the skill it matches, or with ``skill_name``."""

        context = self._context
        context.text = text
        context.answered_by = None
        if skill_name:
            skill = self.registry.get(skill_name)
            match = skill and (skill.match(text) or skill.match(normalize(text)))
            resolved = (skill, match) if match else None
        else:
            resolved = self._resolve(text)
        if resolved is None:
            context.answered_by = ""
            self.memory.set_session(dialogue.LAST_ROUTE_KEY, dialogue.Route(text, None))
            if len(context.history) in context.private_turns:
                if _never_search(context, text):
                    return CRISIS_RESPONSE
            return answer_unknown(text, context) or FALLBACK_RESPONSE
        skill, match = resolved
        skill_private = skill.private
        self._private = skill_private
        if skill_private:
            context.private_turns.add(len(context.history))
        if skill.name == "listen" and getattr(skill.handler, "__wrapped__", None) is listen.handle:
            dispatch = context.dispatch

            def dispatch_transcript(*args, **kwargs):
                with self._lock:
                    return dispatch(*args, **kwargs)

            recording_context = replace(
                context,
                history=list(context.history),
                private_turns=set(context.private_turns),
                dispatch=dispatch_transcript if dispatch is not None else None,
            )
            self._lock.release()
            try:
                return skill.handler(match, recording_context)
            finally:
                self._lock.acquire()
        if skill.name in _META_SKILLS:
            return skill.handler(match, context)
        reply = skill.handler(match, context)
        answered = skill.name if context.answered_by is None else context.answered_by or None
        context.answered_by = answered or ""
        answered_skill = self.registry.get(answered) if answered is not None else None
        self._private = self._private or skill_private or bool(
            answered_skill and answered_skill.private
        )
        self.memory.set_session(
            dialogue.LAST_ROUTE_KEY, dialogue.Route(text, answered, match.group(0).strip())
        )
        return reply

    def due_notices(self) -> List[str]:
        """Return the reminders and the briefing that are due, and notify about them.

        This waits for the briefing and for the desktop notifications; a live
        session polls :meth:`due_reminders` and :meth:`due_briefing` instead.
        Safe to call from another thread; returns nothing while a reply is being
        prepared, so call it again later. A briefing waits until no reminder is
        due, because its weather can take a while; call until nothing is returned.
        """

        notices = self.due_reminders() or self.due_briefing()
        problems = [self.notify_desktop(notice) for notice in notices]
        return notices + [problem for problem in problems if problem]

    def due_reminders(self) -> List[str]:
        """Return the reminders that are due, without waiting for anything slow.

        Safe to call from another thread; returns nothing while a reply is being
        prepared, so call it again later.
        """

        if not self._lock.acquire(blocking=False):
            return []
        try:
            return reminders.fire(self.memory, self._context.now())
        finally:
            self._lock.release()

    def due_briefing(self) -> List[str]:
        """Return the briefing if it is due; reading its weather can take a while.

        It stays due while a reminder is waiting for :meth:`due_reminders`.
        Safe to call from another thread, as :meth:`due_reminders` is.
        """

        context = self._context
        if not self._lock.acquire(blocking=False):
            return []
        try:
            now = context.now()
            if reminders.any_due(self.memory, now):
                return []
            brief = briefing.claim(self.memory, now)
        finally:
            self._lock.release()
        if brief is None:
            return []
        try:  # Reads the weather, so the lock is not held.
            text = briefing.compose(
                self.memory, now, web=context.web_search != "off", only_if_needed=brief
            )
        except Exception as exc:  # never let a briefing stop the reminders
            text = f"Briefing: I could not prepare it ({exc})."
        return [text] if text else []

    def notify_desktop(self, notice: str) -> Optional[str]:
        """Show ``notice`` on the desktop if enabled; the first failure is returned as text."""

        title, _, body = notice.partition(": ")
        try:
            notifications.send(f"{self.name}: {title}" if body else self.name, body or title)
        except notifications.NotificationError as exc:
            if not self._notifications_failed:
                self._notifications_failed = True
                return f"(I could not show a desktop notification: {exc}.)"
        return None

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
        rewritten = self.registry.resolve(normalized) if normalized and normalized != text else None
        order = {skill.name: index for index, skill in enumerate(self.registry)}
        resolved = direct
        if rewritten is not None and (
            resolved is None or order[rewritten[0].name] < order[resolved[0].name]
        ):
            resolved = rewritten
        signal = self.registry.get("signal-message")
        if resolved is not None and resolved[0].name == "signal-message":
            try:
                signalmessenger.parse_recipient(resolved[1].groupdict().get("recipient") or "")
            except signalmessenger.SignalError:
                recipient = resolved[1].groupdict().get("recipient") or ""
                if signalmessenger.is_explicit_username(recipient):
                    return resolved
            else:
                return resolved
        if (
            signal is not None
            and signal.handler is _signal_message
            and (resolved is None or order[signal.name] <= order[resolved[0].name])
        ):
            for pattern in _SIGNAL_SAVED:
                match = pattern.match(text)
                if match is not None and contacts.find(self.memory, match.group("recipient")):
                    return signal, match
        return resolved
