"""The everyday skills: reminders, lists, calendar and the conversation itself.

They are registered after crisis support, Signal and the emergency skills, and
each handler checks for a crisis first, so "remind me to ..." can never hide
one. The work is done in one module per skill; this one only registers them.
"""

from __future__ import annotations

import re
from functools import wraps
from typing import Any, Callable, List, Match

from jarvis import (
    agenda,
    briefing,
    checklists,
    contacts,
    dialogue,
    homeassistant,
    listen,
    places,
    reminders,
    translate,
)
from jarvis.nl import VERBATIM_POLITE, normalize
from jarvis.skills import CRISIS_RESPONSE, Skill, SkillContext, _never_search, _weather_forecast

_END = r"\s*[?!.]*\s*$"
_MAX_QUOTE = 80


def _safely(handler: Callable[..., Any], text_of: Callable[[Any], str]) -> Callable[..., Any]:
    """Answer with the crisis help lines when the message is about self-harm."""

    @wraps(handler)
    def run(first: Any, *rest: Any) -> Any:
        if _never_search(rest[-1], text_of(first)):
            rest[-1].answered_by = "crisis-support"
            return CRISIS_RESPONSE
        return handler(first, *rest)

    return run


def _skill(
    name: str, description: str, module: Any, examples: List[str], private: bool = True
) -> Skill:
    follow_up = getattr(module, "follow_up", None)
    return Skill(
        name=name,
        description=description,
        patterns=module.PATTERNS,
        handler=_safely(module.handle, lambda match: match.string),
        examples=examples,
        follow_up=follow_up and _safely(follow_up, str),
        private=private,
    )


def _never_mind(match: Match[str], context: SkillContext) -> str:
    return (
        "Nothing is waiting for an answer. To stop something that is set, say 'cancel my timer', "
        "'cancel all reminders' or 'cancel my briefing'."
    )


def _shorten(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _MAX_QUOTE else text[: _MAX_QUOTE - 1] + "…"


def _why(match: Match[str], context: SkillContext) -> str:
    route = context.memory.get_session(dialogue.LAST_ROUTE_KEY)
    if not isinstance(route, dialogue.Route):
        return "You have not asked me anything yet."
    text = _shorten(route.text)
    if route.follow_up:
        return (
            f"I took '{text}' as the answer to my question '{_shorten(route.matched)}', so the "
            f"'{route.skill}' skill used it. Say 'no, I meant ...' if that was wrong."
        )
    if route.skill is None:
        return (
            f"No skill answered '{text}', so the reply came from what you taught me, a web "
            "search or my standard answer. Say 'no, I meant ...' to put it another way."
        )
    skill = context.registry.get(route.skill)
    others = [
        other.name
        for other in context.registry
        if other.name != route.skill
        and (other.match(route.text) or other.match(normalize(route.text)))
    ]
    description = f": {skill.description}" if skill else "."
    reply = f"The '{route.skill}' skill answered '{text}'{description}"
    if route.matched and " ".join(route.matched.split()) != " ".join(route.text.split()):
        reply += f"\nIt was chosen for the words '{_shorten(route.matched)}'."
    if others:
        reply += (
            f"\nThese also fit, but the first in my list wins: {', '.join(others[:6])}. "
            f"Say 'no, I meant {others[0]}' to use that one."
        )
    else:
        reply += "\nNo other skill fits. Say 'no, I meant ...' to put it another way."
    return reply


def _correct_route(match: Match[str], context: SkillContext) -> str:
    wanted = match["meant"].strip().strip("\"'“”")
    name = re.sub(
        r"^(?:the\s+)?(.+?)(?:\s+skill)?[.!?]*$", r"\1", wanted, flags=re.IGNORECASE | re.DOTALL
    ).lower().replace(" ", "-")
    skill = context.registry.get(name)
    if context.dispatch is None:
        return "I cannot do that here."
    if skill is None:
        return context.dispatch(wanted)
    route = context.memory.get_session(dialogue.LAST_ROUTE_KEY)
    if not isinstance(route, dialogue.Route):
        return "There is no earlier message to try again."
    fits = skill.match(route.text) or skill.match(normalize(route.text))
    if not fits and context.registry.resolve(wanted) is not None:
        return context.dispatch(wanted)  # "no, I meant time" is a message as well.
    if route.skill == "crisis-support" or _never_search(context, route.text):
        return CRISIS_RESPONSE
    if route.skill == "signal-message":
        return "That was a private Signal message, so I will not pass it to another skill."
    if route.follow_up or not fits:
        example = f" It understands messages such as '{skill.examples[0]}'." if skill.examples else ""
        return f"The '{name}' skill cannot read '{_shorten(route.text)}'.{example}"
    if name in ("why", "correct-route", "listen"):
        return f"The '{name}' skill cannot answer an earlier message."
    if route.private:
        # The same words again must stay out of later web searches.
        context.private_turns.add(len(context.history))
    return context.dispatch(route.text, name)


def everyday_skills() -> List[Skill]:
    """The skills to register after the emergency ones, in order."""

    return [
        Skill(
            name="never-mind",
            description="Drop the question Jarvis just asked, or cancel a follow-up.",
            patterns=[dialogue.CANCEL_PATTERN],
            handler=_never_mind,
            examples=["never mind"],
        ),
        Skill(
            name="why",
            description="Explain which skill answered your last message, and which others fit (routing).",
            patterns=[
                r"^\s*why" + _END,
                r"^\s*why\s+did\s+you\s+(?:answer|say|reply|tell\s+me)\s+(?:that|this|so|with\s+that)"
                + _END,
                r"^\s*(?:which|what)\s+skill\s+(?:was\s+that|did\s+(?:you\s+use|that)|answered"
                r"(?:\s+that)?)" + _END,
            ],
            handler=_why,
            examples=["why did you answer that?"],
        ),
        Skill(
            name="correct-route",
            description="Correct Jarvis when the wrong skill answered (routing).",
            patterns=[
                VERBATIM_POLITE
                + r"(?:no|nope|sorry)[,.!]?\s+(?:that(?:'s|\s+is)\s+(?:wrong|not\s+it)[,.!]?\s+)?"
                r"i\s+(?:meant|mean)(?:\s+to\s+(?:say|ask))?[:,]?\s+(?P<meant>(?s:.+))$",
                VERBATIM_POLITE
                + r"i\s+meant(?:\s+to\s+(?:say|ask))?[:,]?\s+(?P<meant>(?s:.+))$",
            ],
            handler=_correct_route,
            examples=["no, I meant weather in Paris"],
        ),
        _skill(
            "briefing",
            "Give a briefing with your calendar, reminders, to-do list and weather, on a schedule "
            "if you set one (off by default).",
            briefing,
            ["brief me", "schedule a briefing every weekday at 7:30am"],
        ),
        _skill(
            "reminders",
            "Set timers, alarms and reminders, list them, snooze them and cancel them.",
            reminders,
            ["remind me to call Mum in 20 minutes", "set an alarm for 7am", "set a 10 minute timer"],
        ),
        _skill(
            "contacts",
            "Keep a small contact book, only on this computer, for Signal messages.",
            contacts,
            ["add contact Mom +15551234567", "show my contacts"],
        ),
        _skill(
            "checklists",
            "Keep to-do, shopping and other lists whose items you can tick off.",
            checklists,
            ["add call the bank to my to-do list", "tick off milk", "show my to-do list"],
        ),
        _skill(
            "calendar",
            "Read your calendar or agenda from a local .ics file, offline.",
            agenda,
            ["what's on today?", "what is my next meeting?"],
        ),
        _skill(
            "home-location",
            "Remember your home location, if you like, for the weather near me.",
            places,
            ["set my location to Nairobi", "where am I?"],
        ),
        _skill(
            "home-assistant",
            "Pass smart-home commands to your own Home Assistant (opt-in; needs its address).",
            homeassistant,
            ["turn off the stairs light"],
        ),
        _skill(
            "listen",
            "Listen once through your own speech-to-text program for voice input (opt-in).",
            listen,
            ["listen"],
            private=False,
        ),
        _skill(
            "translate-phrase",
            "Translate common phrases offline to and from Spanish, French, German, Italian, "
            "Portuguese and Swahili (translation).",
            translate,
            ["how do you say thank you in French?", "translate gracias to English"],
            private=False,
        ),
        Skill(
            name="weather-forecast",
            description="Give the weather forecast for the coming days at a place (online).",
            patterns=places.FORECAST_PATTERNS,
            handler=_safely(_weather_forecast, lambda match: match.string),
            examples=["weather in Paris tomorrow", "5-day forecast for Nairobi"],
            private=False,
        ),
    ]
