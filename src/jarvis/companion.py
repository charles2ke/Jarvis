"""Personal companion features for Jarvis.

Rename Jarvis, dress up its armoured hero avatar, tune its personality and
how proactive it is, and lean on it for everyday life: it remembers friends'
dietary restrictions, turns recipes into grocery lists, plans dinner-party
menus, logs meals and offers suggestions unprompted. Everything works offline
and is backed by the JSON memory you own.

Everything here is plain data plus small helpers; the skills in
``jarvis/skills.py`` call the ``handle_*`` functions.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

DEFAULT_NAME = "Jarvis"

NAME_KEY = "assistant_name"
AVATAR_KEY = "avatar"
PERSONALITY_KEY = "personality"
PROACTIVITY_KEY = "proactivity"
GROCERY_KEY = "grocery_list"
GROCERY_TICKED_KEY = "grocery_ticked"
#: Session key: the list shown last, which "tick off 2" refers to.
LAST_LIST_KEY = "last_checklist"
MEALS_KEY = "meal_log"
DIETS_KEY = "dietary_restrictions"
#: The last dinner-party menu, kept for this session only.
MENU_SESSION_KEY = "dinner_party_menu"

MAX_NAME_LENGTH = 32
MAX_MEALS = 500
MAX_GROCERIES = 200


# Naming ---------------------------------------------------------------------

_NAME_WORD = r"[^\W\d_][\w'-]*"
NAME_PATTERN = rf"(?P<name>{_NAME_WORD}(?:\s+{_NAME_WORD}){{0,2}})"
_BAD_NAMES = {
    "me", "you", "yourself", "it", "that", "this", "something", "anything",
    "nothing", "whatever", "what", "who", "him", "her", "them", "please",
}


def assistant_name(memory) -> str:
    """The name the assistant answers to: the user's choice or ``Jarvis``."""

    name = memory.get(NAME_KEY) if memory is not None else None
    return name if isinstance(name, str) and name.strip() else DEFAULT_NAME


def clean_name(raw: str) -> Optional[str]:
    """Tidy a requested assistant name, or ``None`` when it is not usable."""

    name = re.sub(r"\s+", " ", raw or "").strip().strip(".!?,;:\"'")
    name = re.sub(
        r"\s+(?:please|instead|from\s+now\s+on|thanks|thank\s+you)$", "", name, flags=re.I
    ).strip()
    if not name or len(name) > MAX_NAME_LENGTH or name.lower() in _BAD_NAMES:
        return None
    if not re.fullmatch(rf"{_NAME_WORD}(?:\s+{_NAME_WORD}){{0,2}}", name):
        return None
    if name.islower():
        name = " ".join(part[:1].upper() + part[1:] for part in name.split(" "))
    return name


def strip_wake_name(text: str, memory) -> str:
    """Drop a custom wake name, as in "hey Friday, what time is it?".

    ``nl.normalize`` already drops "Jarvis"; this does the same for the name
    the user chose. A bare leading name needs a comma or colon after it (or a
    greeting before it), so a name such as "Friday" never eats "Friday workout".
    """

    name = assistant_name(memory)
    if name == DEFAULT_NAME:
        return text
    escaped = re.escape(name)
    stripped = re.sub(
        rf"^\s*(?:(?:(?:hey|hi|hello|ok|okay)\s+{escaped}[,:!]?\s+)|(?:{escaped}[,:]\s*))(?=\S)",
        "",
        text,
        count=1,
        flags=re.IGNORECASE,
    )
    return stripped.strip() or text


def strip_trailing_wake_name(text: str, memory) -> str:
    """Return ``text`` without a trailing custom name, if present.

    The assistant uses this only as a candidate for resolving a fixed
    conversation with no free-text payload; all other skills receive the
    original text.
    """

    name = assistant_name(memory)
    if name == DEFAULT_NAME:
        return text
    return re.sub(
        rf",\s*(?:hey\s+)?{re.escape(name)}\s*([?!.]*)\s*$",
        r"\1",
        text,
        count=1,
        flags=re.IGNORECASE,
    )


def handle_name(match, context) -> str:
    memory = context.memory
    current = assistant_name(memory)
    groups = match.groupdict()
    if groups.get("ask"):
        if current == DEFAULT_NAME:
            return (
                f"My name is {DEFAULT_NAME}, but you can rename me: say "
                "'call yourself Friday'."
            )
        return f"You named me {current}. Say 'reset your name' to call me {DEFAULT_NAME} again."
    if groups.get("reset") is not None or groups.get("name") is None:
        if current == DEFAULT_NAME:
            return f"I am already called {DEFAULT_NAME}."
        memory.clear(NAME_KEY)
        return f"Back to basics: I am {DEFAULT_NAME} again."
    name = clean_name(groups["name"])
    if name is None:
        return (
            "That name will not work for me. Pick one to three words, up to "
            f"{MAX_NAME_LENGTH} letters, for example 'call yourself Friday'."
        )
    if name.lower() == DEFAULT_NAME.lower():
        memory.clear(NAME_KEY)
        return f"{DEFAULT_NAME} it is. That is my original name."
    if name.lower() == current.lower():
        return f"I am already called {current}."
    memory.set(NAME_KEY, name)
    return (
        f"I love it. From now on I am {name}. Wake me with 'hey {name}, ...' and "
        "say 'reset your name' if you ever miss the old one."
    )


# Avatar -----------------------------------------------------------------------

#: Expression -> (left eye, right eye, mouth, extra decoration).
EXPRESSIONS: Dict[str, Tuple[str, str, str, str]] = {
    "happy": ("^", "^", "w", ""),
    "excited": ("*", "*", "D", "  !"),
    "sleepy": ("-", "-", "_", "  z Z"),
    "surprised": ("O", "O", "0", "  !?"),
    "wink": ("^", "-", "u", ""),
    "thinking": ("o", "o", "~", "  ..."),
    "loving": ("@", "@", "3", "  <3"),
}
EXPRESSION_ALIASES = {
    "smiley": "happy", "smiling": "happy", "cheerful": "happy", "glad": "happy",
    "tired": "sleepy", "sleep": "sleepy", "shocked": "surprised", "amazed": "surprised",
    "winking": "wink", "thoughtful": "thinking", "pensive": "thinking",
    "in love": "loving", "love": "loving", "lovestruck": "loving",
    "hyped": "excited", "thrilled": "excited",
}

#: Outfit -> (lines drawn above the head, line drawn at the neck, eyes override).
OUTFITS: Dict[str, Tuple[Sequence[str], str, Optional[Tuple[str, str]]]] = {
    "none": ((), "", None),
    "top hat": (("       _____", "      |     |", "     _|_____|_"), "", None),
    "party hat": (("         *", "        /.\\", "       /. .\\"), "", None),
    "crown": (("      .  .  .", "      |\\/V\\/|", "      |_____|"), "", None),
    "wizard hat": (("         /\\", "        /* \\", "       /____\\"), "", None),
    "chef's hat": (("      (`````)", "       |___|"), "", None),
    "toga and laurel wreath": (("     ~-~-~-~-~",), "     //~~~~~\\\\", None),
    "bow tie": ((), "        >o<", None),
    "scarf": ((), "     ~~~~~~~~~", None),
    "sunglasses": ((), "", ("#", "#")),
    "headphones": (("      .-----.",), "", None),
}
OUTFIT_ALIASES = {
    "nothing": "none", "no outfit": "none", "no hat": "none",
    "tophat": "top hat", "hat": "top hat",
    "birthday hat": "party hat", "party": "party hat",
    "tiara": "crown", "king": "crown", "queen": "crown",
    "wizard": "wizard hat", "wizard's hat": "wizard hat",
    "chef hat": "chef's hat", "chefs hat": "chef's hat", "chef": "chef's hat",
    "toga": "toga and laurel wreath", "laurel wreath": "toga and laurel wreath",
    "laurel": "toga and laurel wreath", "toga and laurel": "toga and laurel wreath",
    "toga with a laurel wreath": "toga and laurel wreath",
    "bowtie": "bow tie", "bow-tie": "bow tie",
    "shades": "sunglasses", "sunnies": "sunglasses", "glasses": "sunglasses",
    "headset": "headphones",
}

COLOURS: Tuple[str, ...] = (
    "cream", "white", "grey", "black", "red", "orange", "peach", "yellow", "gold",
    "green", "mint", "teal", "blue", "navy", "purple", "lavender", "pink", "rainbow",
)
COLOUR_ALIASES = {"gray": "grey", "violet": "purple", "turquoise": "teal", "golden": "gold"}

DEFAULT_AVATAR = {"colour": "navy", "outfit": "none", "expression": "happy"}

#: Ready-made looks that "redesign your avatar" cycles through.
PRESETS: Tuple[Dict[str, str], ...] = (
    {"colour": "lavender", "outfit": "wizard hat", "expression": "thinking"},
    {"colour": "gold", "outfit": "crown", "expression": "excited"},
    {"colour": "mint", "outfit": "chef's hat", "expression": "happy"},
    {"colour": "cream", "outfit": "toga and laurel wreath", "expression": "wink"},
    {"colour": "pink", "outfit": "party hat", "expression": "loving"},
    {"colour": "navy", "outfit": "bow tie", "expression": "wink"},
    {"colour": "teal", "outfit": "headphones", "expression": "sleepy"},
)


def _alternation(values: Iterable[str]) -> str:
    ordered = sorted(set(values), key=len, reverse=True)
    return "|".join(re.escape(value).replace(r"\ ", r"\s+") for value in ordered)


EXPRESSION_WORDS = _alternation([*EXPRESSIONS, *EXPRESSION_ALIASES])
OUTFIT_WORDS = _alternation([*OUTFITS, *OUTFIT_ALIASES])
COLOUR_WORDS = _alternation([*COLOURS, *COLOUR_ALIASES])


def _lookup(value: str, choices: Iterable[str], aliases: Dict[str, str]) -> Optional[str]:
    key = re.sub(r"\s+", " ", (value or "").strip().lower())
    if key in choices:
        return key
    return aliases.get(key)


def avatar_settings(memory) -> Dict[str, str]:
    stored = memory.get(AVATAR_KEY) if memory is not None else None
    settings = dict(DEFAULT_AVATAR)
    if isinstance(stored, dict):
        for key in settings:
            value = stored.get(key)
            if isinstance(value, str):
                settings[key] = value
    if settings["expression"] not in EXPRESSIONS:
        settings["expression"] = DEFAULT_AVATAR["expression"]
    if settings["outfit"] not in OUTFITS:
        settings["outfit"] = DEFAULT_AVATAR["outfit"]
    if settings["colour"] not in COLOURS:
        settings["colour"] = DEFAULT_AVATAR["colour"]
    return settings


def draw_avatar(colour: str = "navy", outfit: str = "none", expression: str = "happy") -> str:
    """Return the armoured ASCII avatar wearing ``outfit`` with ``expression``."""

    left, right, mouth, extra = EXPRESSIONS.get(expression, EXPRESSIONS["happy"])
    hat, neck, eyes = OUTFITS.get(outfit, OUTFITS["none"])
    if eyes:
        left, right = eyes
    head = [
        "     .-=====-.",
        "    /  _____  \\",
        f"   | [ {left}   {right} ] |{extra}",
        f"   |  \\  {mouth}  /  |",
        "    \\  '---'  /",
        "     '-.___.-'",
    ]
    body = [neck] if neck else []
    body += ["     _/|(O)|\\_", "    (_ |   | _)", "       d   b"]
    return "\n".join([*hat, *head, *body])


def _set_avatar(memory, **changes: str) -> Dict[str, str]:
    settings = avatar_settings(memory)
    settings.update(changes)
    memory.set(AVATAR_KEY, settings)
    return settings


def _avatar_card(memory, intro: str) -> str:
    settings = avatar_settings(memory)
    name = assistant_name(memory)
    outfit = settings["outfit"]
    wearing = "nothing but a smile" if outfit == "none" else f"a {outfit}" if outfit not in (
        "sunglasses", "headphones"
    ) else outfit
    art = draw_avatar(**settings)
    personality = personality_of(memory)
    return (
        f"{intro}\n\n{art}\n\n"
        f"{name}: a {settings['colour']} companion, looking {settings['expression']}, "
        f"wearing {wearing}. Personality: {personality} - \"{PERSONALITIES[personality][1]}\" "
        f"Proactivity: {proactivity_of(memory)}.\n"
        "Customise me: 'make your avatar blue', 'wear a top hat', 'look sleepy', "
        "'redesign your avatar', 'call yourself Friday', 'be more playful', "
        "'set your proactivity to high' or 'reset your avatar'."
    )


def avatar_options() -> str:
    return (
        f"Colours: {', '.join(COLOURS)}.\n"
        f"Outfits: {', '.join(o for o in OUTFITS if o != 'none')} (or 'take off your outfit').\n"
        f"Expressions: {', '.join(EXPRESSIONS)}."
    )


def handle_avatar(match, context) -> str:
    memory = context.memory
    groups = match.groupdict()
    if groups.get("options"):
        return "Here is what my avatar can do.\n" + avatar_options()
    if groups.get("reset"):
        memory.clear(AVATAR_KEY)
        return _avatar_card(memory, "Back to my original look.")
    if groups.get("undress"):
        _set_avatar(memory, outfit="none")
        return _avatar_card(memory, "Outfit off. Feeling breezy.")
    if groups.get("redesign"):
        index = memory.get("avatar_preset", -1)
        index = (index + 1) % len(PRESETS) if isinstance(index, int) else 0
        memory.set("avatar_preset", index)
        _set_avatar(memory, **PRESETS[index])
        return _avatar_card(memory, "A fresh new look, just for you!")
    changes = {}
    if groups.get("colour"):
        colour = _lookup(groups["colour"], COLOURS, COLOUR_ALIASES)
        if colour is None:
            return f"I cannot be that colour yet. Try one of: {', '.join(COLOURS)}."
        changes["colour"] = colour
    if groups.get("outfit"):
        outfit = _lookup(groups["outfit"], OUTFITS, OUTFIT_ALIASES)
        if outfit is None:
            return "I do not have that in my wardrobe yet.\n" + avatar_options()
        changes["outfit"] = outfit
    if groups.get("expression"):
        expression = _lookup(groups["expression"], EXPRESSIONS, EXPRESSION_ALIASES)
        if expression is None:
            return "I cannot pull that face yet.\n" + avatar_options()
        changes["expression"] = expression
    if changes:
        _set_avatar(memory, **changes)
        return _avatar_card(memory, "How do I look?")
    return _avatar_card(memory, f"Here I am, {assistant_name(memory)}!")


# Personality and proactivity ---------------------------------------------------

#: Personality -> (greeting line, catchphrase).
PERSONALITIES: Dict[str, Tuple[str, str]] = {
    "friendly": ("How can I help?", "Always happy to help."),
    "cheerful": ("What a great day to get things done! How can I help?", "Sunshine included!"),
    "calm": ("Take a breath. What can I help you with?", "One thing at a time."),
    "playful": ("Ready when you are. Let's have some fun! What's up?", "Boop! Let's play."),
    "witty": ("At your service, with a side of wit. What do you need?", "Sharp as a byte."),
    "formal": ("Good day. How may I be of assistance?", "At your service."),
    "encouraging": (
        "You've got this, and I've got your back. What shall we tackle?",
        "Small steps still move you forward.",
    ),
}
PERSONALITY_ALIASES = {
    "nice": "friendly", "kind": "friendly", "warm": "friendly", "normal": "friendly",
    "default": "friendly", "happy": "cheerful", "upbeat": "cheerful", "bubbly": "cheerful",
    "relaxed": "calm", "chill": "calm", "gentle": "calm", "zen": "calm",
    "fun": "playful", "silly": "playful", "goofy": "playful", "cute": "playful",
    "funny": "witty", "sarcastic": "witty", "clever": "witty",
    "professional": "formal", "polite": "formal", "serious": "formal",
    "supportive": "encouraging", "motivating": "encouraging", "motivational": "encouraging",
}
PERSONALITY_WORDS = _alternation([*PERSONALITIES, *PERSONALITY_ALIASES])

PROACTIVITY_LEVELS: Tuple[str, ...] = ("off", "low", "medium", "high")
#: How many suggestions the greeting offers at each level.
PROACTIVE_SUGGESTIONS = {"off": 0, "low": 1, "medium": 2, "high": 3}
DEFAULT_PROACTIVITY = "medium"


def personality_of(memory) -> str:
    value = memory.get(PERSONALITY_KEY) if memory is not None else None
    return value if value in PERSONALITIES else "friendly"


def greeting_line(memory) -> str:
    return PERSONALITIES[personality_of(memory)][0]


def handle_personality(match, context) -> str:
    memory = context.memory
    groups = match.groupdict()
    current = personality_of(memory)
    if groups.get("personality"):
        chosen = _lookup(groups["personality"], PERSONALITIES, PERSONALITY_ALIASES)
        if chosen is None:  # pragma: no cover - the pattern only allows known words
            chosen = current
        if chosen == "friendly":
            memory.clear(PERSONALITY_KEY)
        else:
            memory.set(PERSONALITY_KEY, chosen)
        line, catchphrase = PERSONALITIES[chosen]
        return f"Personality set to {chosen}. {catchphrase} {line}"
    if groups.get("reset"):
        memory.clear(PERSONALITY_KEY)
        return "Back to my friendly self. " + PERSONALITIES["friendly"][0]
    return (
        f"I am feeling {current} - \"{PERSONALITIES[current][1]}\" Pick another with "
        f"'be more <personality>': {', '.join(PERSONALITIES)}."
    )


def proactivity_of(memory) -> str:
    value = memory.get(PROACTIVITY_KEY) if memory is not None else None
    return value if value in PROACTIVITY_LEVELS else DEFAULT_PROACTIVITY


def handle_proactivity(match, context) -> str:
    memory = context.memory
    groups = match.groupdict()
    current = proactivity_of(memory)
    index = PROACTIVITY_LEVELS.index(current)
    level = None
    if groups.get("level"):
        level = groups["level"].lower()
        level = {"none": "off", "normal": "medium", "default": "medium", "max": "high",
                 "maximum": "high", "minimum": "low", "min": "low"}.get(level, level)
    elif groups.get("more"):
        level = PROACTIVITY_LEVELS[min(index + 1, len(PROACTIVITY_LEVELS) - 1)]
    elif groups.get("less"):
        level = PROACTIVITY_LEVELS[max(index - 1, 0)]
    elif groups.get("stop"):
        level = "off"
    if level is None:
        return (
            f"My proactivity is {current}: I offer up to {PROACTIVE_SUGGESTIONS[current]} "
            "suggestion(s) when we say hello. Change it with 'set your proactivity to "
            "off, low, medium or high'."
        )
    memory.set(PROACTIVITY_KEY, level)
    if level == "off":
        return "Understood. I will not offer suggestions unless you ask ('any suggestions?')."
    return (
        f"Proactivity set to {level}. I will offer up to {PROACTIVE_SUGGESTIONS[level]} "
        "suggestion(s) when we say hello, based on what I remember."
    )


# Recipes ------------------------------------------------------------------------


@dataclass(frozen=True)
class Recipe:
    name: str
    course: str
    ingredients: Tuple[str, ...]
    method: str
    contains: frozenset = frozenset()


def _recipe(name, course, ingredients, method, *contains) -> Recipe:
    return Recipe(name, course, tuple(ingredients), method, frozenset(contains))


RECIPES: Tuple[Recipe, ...] = (
    _recipe(
        "roasted tomato soup", "starter",
        ["tomatoes", "red onion", "garlic", "olive oil", "vegetable stock", "basil"],
        "Roast the tomatoes, onion and garlic in olive oil for 30 minutes, then blend "
        "with hot stock and basil.",
    ),
    _recipe(
        "hummus with crudites", "starter",
        ["chickpeas", "tahini", "lemon", "garlic", "olive oil", "carrots", "cucumber"],
        "Blend chickpeas, tahini, lemon juice, garlic and olive oil until smooth; serve "
        "with carrot and cucumber sticks.",
    ),
    _recipe(
        "tomato bruschetta", "starter",
        ["baguette", "tomatoes", "garlic", "basil", "olive oil"],
        "Toast sliced baguette, rub with garlic and top with chopped tomatoes, basil "
        "and olive oil.",
        "gluten",
    ),
    _recipe(
        "caprese salad", "starter",
        ["tomatoes", "mozzarella", "basil", "olive oil", "balsamic vinegar"],
        "Layer sliced tomatoes and mozzarella with basil, then drizzle with olive oil "
        "and balsamic.",
        "dairy",
    ),
    _recipe(
        "prawn cocktail", "starter",
        ["prawns", "mayonnaise", "ketchup", "lemon", "lettuce"],
        "Mix mayonnaise, ketchup and lemon juice, fold in the prawns and serve on "
        "lettuce.",
        "shellfish", "egg",
    ),
    _recipe(
        "lemon herb roast chicken", "main",
        ["whole chicken", "lemon", "garlic", "rosemary", "thyme", "potatoes", "olive oil"],
        "Stuff the chicken with lemon and herbs, rub with oil and roast with potatoes "
        "at 200C for about 80 minutes.",
        "meat",
    ),
    _recipe(
        "baked salmon with greens", "main",
        ["salmon fillets", "lemon", "dill", "green beans", "broccoli", "olive oil"],
        "Bake the salmon with lemon and dill at 200C for 12-15 minutes; steam the "
        "greens.",
        "fish",
    ),
    _recipe(
        "chickpea and spinach curry", "main",
        ["chickpeas", "spinach", "onion", "garlic", "ginger", "curry powder",
         "chopped tomatoes", "coconut milk", "rice"],
        "Fry onion, garlic, ginger and spices, add tomatoes, coconut milk and "
        "chickpeas, simmer 20 minutes, stir in spinach and serve with rice.",
    ),
    _recipe(
        "mushroom risotto", "main",
        ["arborio rice", "mushrooms", "onion", "garlic", "vegetable stock", "parmesan",
         "butter"],
        "Soften onion and garlic, toast the rice, add stock a ladle at a time with the "
        "mushrooms, then finish with butter and parmesan.",
        "dairy",
    ),
    _recipe(
        "spaghetti bolognese", "main",
        ["spaghetti", "beef mince", "onion", "carrot", "celery", "chopped tomatoes",
         "garlic"],
        "Brown the mince with the vegetables, add tomatoes, simmer for 45 minutes and "
        "serve over spaghetti.",
        "meat", "gluten",
    ),
    _recipe(
        "vegetable lasagna", "main",
        ["lasagna sheets", "courgettes", "peppers", "chopped tomatoes", "ricotta",
         "mozzarella", "spinach"],
        "Layer pasta sheets with tomato vegetables and ricotta, top with mozzarella and "
        "bake at 190C for 40 minutes.",
        "gluten", "dairy", "egg",
    ),
    _recipe(
        "fruit salad with mint", "dessert",
        ["strawberries", "mango", "kiwi", "grapes", "mint", "lime"],
        "Chop the fruit, toss with lime juice and torn mint and chill before serving.",
    ),
    _recipe(
        "coconut rice pudding", "dessert",
        ["pudding rice", "coconut milk", "sugar", "vanilla", "mango"],
        "Simmer the rice in coconut milk with sugar and vanilla for 30 minutes; top "
        "with mango.",
    ),
    _recipe(
        "chocolate brownies", "dessert",
        ["dark chocolate", "butter", "sugar", "eggs", "flour", "cocoa powder"],
        "Melt chocolate and butter, whisk in sugar and eggs, fold in flour and cocoa "
        "and bake at 180C for 25 minutes.",
        "gluten", "dairy", "egg",
    ),
    _recipe(
        "lemon cheesecake", "dessert",
        ["digestive biscuits", "butter", "cream cheese", "lemons", "sugar", "double cream"],
        "Press buttered biscuit crumbs into a tin, beat cream cheese, lemon, sugar and "
        "cream, spread on top and chill overnight.",
        "gluten", "dairy",
    ),
    _recipe(
        "fluffy pancakes", "breakfast",
        ["flour", "milk", "eggs", "baking powder", "butter", "maple syrup"],
        "Whisk flour, baking powder, milk and eggs, then fry ladlefuls in butter and "
        "serve with maple syrup.",
        "gluten", "dairy", "egg",
    ),
    _recipe(
        "overnight oats", "breakfast",
        ["rolled oats", "oat milk", "chia seeds", "berries", "maple syrup"],
        "Stir oats, oat milk and chia seeds together, chill overnight and top with "
        "berries.",
        "gluten",
    ),
    _recipe(
        "nutty granola bowl", "breakfast",
        ["granola", "almonds", "yoghurt", "honey", "berries"],
        "Top yoghurt with granola, toasted almonds, berries and a drizzle of honey.",
        "nuts", "dairy", "gluten",
    ),
)

#: Diet -> what it rules out (matched against ``Recipe.contains``).
DIETS: Dict[str, frozenset] = {
    "vegetarian": frozenset({"meat", "fish", "shellfish"}),
    "vegan": frozenset({"meat", "fish", "shellfish", "dairy", "egg"}),
    "pescatarian": frozenset({"meat"}),
    "gluten-free": frozenset({"gluten"}),
    "dairy-free": frozenset({"dairy"}),
    "nut-free": frozenset({"nuts"}),
    "egg-free": frozenset({"egg"}),
    "shellfish-free": frozenset({"shellfish"}),
    "fish-free": frozenset({"fish", "shellfish"}),
    "halal": frozenset(),
    "kosher": frozenset({"shellfish"}),
}
#: Notes shown alongside diets that need more than a recipe filter.
DIET_NOTES = {
    "halal": "use halal-certified meat",
    "kosher": "use kosher-certified meat and keep meat and dairy apart",
}
DIET_ALIASES = {
    "veggie": "vegetarian", "plant-based": "vegan", "plant based": "vegan",
    "pescetarian": "pescatarian",
    "gluten free": "gluten-free", "coeliac": "gluten-free", "celiac": "gluten-free",
    "dairy free": "dairy-free", "lactose intolerant": "dairy-free",
    "lactose-intolerant": "dairy-free",
    "nut free": "nut-free", "egg free": "egg-free",
    "shellfish free": "shellfish-free", "fish free": "fish-free",
}
ALLERGENS = {
    "nuts": "nut-free", "nut": "nut-free", "peanuts": "nut-free", "peanut": "nut-free",
    "tree nuts": "nut-free", "almonds": "nut-free",
    "dairy": "dairy-free", "milk": "dairy-free", "lactose": "dairy-free",
    "cheese": "dairy-free",
    "gluten": "gluten-free", "wheat": "gluten-free",
    "eggs": "egg-free", "egg": "egg-free",
    "shellfish": "shellfish-free", "prawns": "shellfish-free", "shrimp": "shellfish-free",
    "fish": "fish-free", "seafood": "fish-free",
    "meat": "vegetarian", "animal products": "vegan",
}
DIET_WORDS = _alternation([*DIETS, *DIET_ALIASES])
ALLERGEN_WORDS = _alternation(ALLERGENS)


def _recipe_fits(recipe: Recipe, diets: Iterable[str]) -> bool:
    banned = set()
    for diet in diets:
        banned |= DIETS.get(diet, frozenset())
    return not (recipe.contains & banned)


def find_recipe(text: str) -> Optional[Recipe]:
    key = re.sub(r"[^a-z ]", "", (text or "").lower()).strip()
    key = re.sub(r"^(?:the|a|an|some|my)\s+", "", key)
    key = re.sub(r"\s+recipe$", "", key)
    if not key:
        return None
    for recipe in RECIPES:
        plain = re.sub(r"[^a-z ]", "", recipe.name)
        if key == plain:
            return recipe
    for recipe in RECIPES:
        plain = re.sub(r"[^a-z ]", "", recipe.name)
        if key in plain or plain in key:
            return recipe
    return None


def _diet_label(recipe: Recipe) -> str:
    fits = [diet for diet in ("vegan", "vegetarian", "gluten-free", "dairy-free", "nut-free")
            if _recipe_fits(recipe, [diet])]
    if "vegan" in fits and "vegetarian" in fits:
        fits.remove("vegetarian")
    return f" ({', '.join(fits)})" if fits else ""


def describe_recipe(recipe: Recipe) -> str:
    return (
        f"{recipe.name.capitalize()} - a {recipe.course}{_diet_label(recipe)}.\n"
        f"Ingredients: {', '.join(recipe.ingredients)}.\n"
        f"Method: {recipe.method}\n"
        f"Say 'add the {recipe.name} ingredients to my grocery list' to shop for it."
    )


def list_recipes(diet: Optional[str] = None, course: Optional[str] = None) -> str:
    lines = []
    for wanted in ("breakfast", "starter", "main", "dessert"):
        if course and wanted != course:
            continue
        names = [r.name for r in RECIPES if r.course == wanted and (
            diet is None or _recipe_fits(r, [diet]))]
        if names:
            lines.append(f"- {wanted.capitalize()}: {', '.join(names)}")
    label = f"{diet} " if diet else ""
    if not lines:
        return f"I do not have any {label}recipes for that yet."
    return f"My {label}recipe book:\n" + "\n".join(lines) + "\nAsk 'recipe for <dish>'."


def handle_recipes(match, context) -> str:
    groups = match.groupdict()
    if groups.get("dish"):
        recipe = find_recipe(groups["dish"])
        if recipe is None:
            return f"I do not have a recipe for {groups['dish'].strip()} yet.\n" + list_recipes()
        return describe_recipe(recipe)
    diet = _lookup(groups.get("diet") or "", DIETS, DIET_ALIASES)
    course = (groups.get("course") or "").lower().rstrip("s") or None
    if course == "desert":
        course = "dessert"
    if course not in (None, "breakfast", "starter", "main", "dessert"):
        course = None
    return list_recipes(diet, course)


# Grocery list ---------------------------------------------------------------------


def _items_from(text: str) -> List[str]:
    parts = re.split(r"\s*(?:,|;|\band\b|&|\+)\s*", text or "", flags=re.IGNORECASE)
    items = []
    for part in parts:
        part = re.sub(r"^(?:some|a|an|the)\s+", "", part.strip().strip(".!?"), flags=re.I)
        if part:
            items.append(part.lower())
    return items


def grocery_list(memory) -> List[str]:
    items = memory.get(GROCERY_KEY) or []
    return [item for item in items if isinstance(item, str)]


def ticked_groceries(memory) -> Set[str]:
    """The items on the grocery list that are ticked off (see jarvis.checklists)."""

    ticked = memory.get(GROCERY_TICKED_KEY)
    return set(grocery_list(memory)) & {
        item for item in (ticked if isinstance(ticked, list) else []) if isinstance(item, str)
    }


def add_groceries(memory, items: Iterable[str]) -> Tuple[List[str], List[str], List[str]]:
    current = grocery_list(memory)
    seen = {item.lower() for item in current}
    items = list(items)
    ticked = ticked_groceries(memory)
    added, skipped, full = [], [], []
    for item in items:
        matching = next(
            (current_item for current_item in current if current_item.lower() == item.lower()),
            None,
        )
        if matching is not None and matching in ticked:
            ticked = {ticked_item for ticked_item in ticked if ticked_item.lower() != item.lower()}
            added.append(item)
            continue
        elif item.lower() in seen:
            skipped.append(item)
            continue
        if len(current) >= MAX_GROCERIES:
            full.append(item)
            continue
        current.append(item)
        seen.add(item.lower())
        added.append(item)
    if memory.get(GROCERY_TICKED_KEY) is not None:
        memory.set(GROCERY_TICKED_KEY, sorted(ticked))
    if added:
        memory.set(GROCERY_KEY, current)
    return added, skipped, full


def show_groceries(memory) -> str:
    memory.set_session(LAST_LIST_KEY, "shopping")
    items = grocery_list(memory)
    if not items:
        return "Your grocery list is empty. Add to it with 'add eggs and milk to my grocery list'."
    ticked = ticked_groceries(memory)
    marks = {item: f"[{'x' if item in ticked else ' '}] " if ticked else "" for item in items}
    lines = "\n".join(f"{index}. {marks[item]}{item}" for index, item in enumerate(items, 1))
    return f"Your grocery list ({len(items)} item{'s' if len(items) != 1 else ''}):\n{lines}"


def _added_reply(added: List[str], skipped: List[str], full: List[str], memory, source: str = "") -> str:
    count = len(grocery_list(memory))
    parts = []
    if added:
        parts.append(f"Added {', '.join(added)}{source} to your grocery list.")
    if skipped:
        parts.append(f"Already on it: {', '.join(skipped)}.")
    if full:
        parts.append(f"Not added because the grocery list is full: {', '.join(full)}.")
    parts.append(f"It now has {count} item{'s' if count != 1 else ''}.")
    return " ".join(parts)


def add_to_groceries(memory, text: str) -> str:
    added, skipped, full = add_groceries(memory, _items_from(text))
    return _added_reply(added, skipped, full, memory)


def handle_groceries(match, context) -> str:
    memory = context.memory
    groups = match.groupdict()
    if groups.get("clear"):
        if not grocery_list(memory):
            return "Your grocery list is already empty."
        memory.clear(GROCERY_KEY)
        if memory.get(GROCERY_TICKED_KEY) is not None:
            memory.clear(GROCERY_TICKED_KEY)
        return "Done. Your grocery list is empty."
    if groups.get("menu"):
        menu = memory.get_session(MENU_SESSION_KEY)
        if not menu:
            return "Plan a menu first, for example 'plan a dinner party for Sam and Alex'."
        ingredients = []
        for name in menu:
            recipe = find_recipe(name)
            if recipe:
                ingredients.extend(recipe.ingredients)
        added, skipped, full = add_groceries(memory, ingredients)
        if added:
            memory.set_session(LAST_LIST_KEY, "shopping")
        return _added_reply(added, skipped, full, memory, " for the dinner party menu")
    if groups.get("dish"):
        recipe = find_recipe(groups["dish"])
        if recipe is None:
            return f"I do not have a recipe for {groups['dish'].strip()} yet.\n" + list_recipes()
        added, skipped, full = add_groceries(memory, recipe.ingredients)
        if added:
            memory.set_session(LAST_LIST_KEY, "shopping")
        return _added_reply(added, skipped, full, memory, f" for {recipe.name}")
    if groups.get("remove"):
        items = _items_from(groups["remove"])
        current = grocery_list(memory)
        lowered = {item.lower() for item in items}
        kept = [item for item in current if item.lower() not in lowered]
        removed = [item for item in current if item.lower() in lowered]
        if not removed:
            return f"{', '.join(items).capitalize()} {'is' if len(items) == 1 else 'are'} not on your grocery list."
        memory.set(GROCERY_KEY, kept)
        return f"Removed {', '.join(removed)}. {len(kept)} item{'s' if len(kept) != 1 else ''} left."
    if groups.get("items"):
        added, skipped, full = add_groceries(memory, _items_from(groups["items"]))
        if added:
            memory.set_session(LAST_LIST_KEY, "shopping")
        return _added_reply(added, skipped, full, memory)
    return show_groceries(memory)


# Meal log ----------------------------------------------------------------------------

MEALS = ("breakfast", "brunch", "lunch", "dinner", "supper", "snack")


def meals_on(memory, day: str) -> List[Dict[str, str]]:
    entries = memory.get(MEALS_KEY) or []
    return [entry for entry in entries if isinstance(entry, dict) and entry.get("date") == day]


def _meal_for_hour(hour: int) -> str:
    if hour < 11:
        return "breakfast"
    if hour < 15:
        return "lunch"
    if hour < 17:
        return "snack"
    return "dinner"


def handle_meals(match, context) -> str:
    memory = context.memory
    groups = match.groupdict()
    now = context.now()
    if groups.get("clear"):
        if not memory.get(MEALS_KEY):
            return "Your meal log is already empty."
        memory.clear(MEALS_KEY)
        return "Done. I have cleared your meal log."
    if groups.get("food"):
        food = re.sub(r"\s+", " ", groups["food"]).strip().strip(".!")
        meal = (groups.get("meal") or "").lower()
        meal = re.sub(r"^a\s+", "", meal) or _meal_for_hour(now.hour)
        if meal == "supper":
            meal = "dinner"
        entry = {"date": now.date().isoformat(), "time": now.strftime("%H:%M"),
                 "meal": meal, "food": food}
        entries = [e for e in (memory.get(MEALS_KEY) or []) if isinstance(e, dict)]
        entries = (entries + [entry])[-MAX_MEALS:]
        memory.set(MEALS_KEY, entries)
        count = len(meals_on(memory, entry["date"]))
        return (
            f"Logged {food} for {meal}. That is {count} meal{'s' if count != 1 else ''} "
            "logged today. Ask 'what did I eat today?' to review."
        )
    day = now.date()
    label = "today"
    if (groups.get("day") or "").lower() == "yesterday":
        day -= timedelta(days=1)
        label = "yesterday"
    entries = meals_on(memory, day.isoformat())
    if not entries:
        return (
            f"You have not logged any meals {label}. Tell me with "
            "'I had porridge for breakfast' or 'log lunch: chicken salad'."
        )
    lines = "\n".join(f"- {e.get('meal', 'meal')}: {e.get('food', '')}" for e in entries)
    return f"What you ate {label}:\n{lines}"


# Dietary restrictions ------------------------------------------------------------------

_PERSON_STOPWORDS = (
    r"(?:i|he|she|they|we|it|this|that|what|who|which|there|here|everyone|everybody"
    r"|nobody|someone|somebody|today|tonight|dinner|lunch|breakfast|food|meal|menu"
    r"|recipe|my|your|the|a|an|is|are)\b"
)
PERSON_PATTERN = (
    r"(?:my\s+(?:friend|partner|wife|husband|mum|mom|dad|son|daughter|brother|sister"
    r"|boss|guest|colleague|flatmate|roommate|neighbour|neighbor|cousin)\s+)?"
    rf"(?P<who>(?!{_PERSON_STOPWORDS})[^\W\d_][\w'-]*(?:\s+(?!(?:is|are|can|can't|cannot"
    r"|does|doesn't|don't|do|won't|also|have|has|eat|allergic)\b)[^\W\d_][\w'-]*)?)"
)


def _person(raw: str) -> Tuple[str, str]:
    """Return ``(key, display name)`` for a person; ``me`` is the user."""

    name = re.sub(r"\s+", " ", raw or "").strip()
    name = re.sub(r"'s$", "", name)
    if name.lower() in ("i", "me", "myself"):
        return "me", "you"
    if name.islower():
        name = " ".join(part[:1].upper() + part[1:] for part in name.split(" "))
    return name.lower(), name


def dietary_restrictions(memory) -> Dict[str, Dict[str, Any]]:
    stored = memory.get(DIETS_KEY) or {}
    return {k: v for k, v in stored.items() if isinstance(v, dict)} if isinstance(stored, dict) else {}


def _diets_in(text: str) -> List[str]:
    found = []
    for word in re.findall(rf"\b(?:{DIET_WORDS})\b", text or "", flags=re.IGNORECASE):
        diet = _lookup(word, DIETS, DIET_ALIASES)
        if diet and diet not in found:
            found.append(diet)
    return found


def _allergens_in(text: str) -> List[str]:
    found = []
    for word in re.findall(rf"\b(?:{ALLERGEN_WORDS})\b", text or "", flags=re.IGNORECASE):
        diet = ALLERGENS.get(re.sub(r"\s+", " ", word.lower()))
        if diet and diet not in found:
            found.append(diet)
    return found


def _describe_person(key: str, entry: Dict[str, Any]) -> str:
    name = "You" if key == "me" else entry.get("name", key)
    diets = entry.get("diets") or []
    verb = "are" if key == "me" else "is"
    if not diets:
        return f"{name} {verb} not on a restricted diet that I know of."
    return f"{name} {verb} {', '.join(diets)}"


def _fitting(diets: Sequence[str], course: str) -> List[str]:
    return [r.name for r in RECIPES if r.course == course and _recipe_fits(r, diets)]


def handle_diets(match, context) -> str:
    memory = context.memory
    groups = match.groupdict()
    stored = dietary_restrictions(memory)
    if groups.get("list"):
        if not stored:
            return (
                "I do not know anyone's dietary restrictions yet. Tell me, for example "
                "'Sam is vegetarian' or 'Alex is allergic to nuts'."
            )
        ordered = sorted(stored.items(), key=lambda item: (item[0] != "me", item[0]))
        lines = "\n".join(f"- {_describe_person(k, v)}." for k, v in ordered)
        return f"Dietary restrictions I remember:\n{lines}"
    key, display = _person(groups.get("who") or "")
    if groups.get("forget"):
        if key not in stored:
            return f"I did not have any dietary restrictions for {display}."
        del stored[key]
        memory.set(DIETS_KEY, stored)
        return f"Forgotten: I no longer remember {display}'s dietary restrictions."
    if groups.get("ask"):
        entry = stored.get(key)
        if not entry:
            return (
                f"I do not know of any dietary restrictions for {display}. Tell me with "
                f"'{display} is vegetarian' or '{display} is allergic to nuts'."
            )
        diets = entry.get("diets") or []
        mains = _fitting(diets, "main")
        ideas = f" Dishes that fit: {', '.join(mains[:3])}." if mains else ""
        notes = [DIET_NOTES[d] for d in diets if d in DIET_NOTES]
        extra = f" Remember to {'; '.join(notes)}." if notes else ""
        return f"{_describe_person(key, entry)}.{ideas}{extra}"
    diets = _diets_in(groups.get("diets") or "") + _allergens_in(groups.get("allergens") or "")
    if not diets:  # pragma: no cover - the patterns always capture one
        return "Which diet? For example 'Sam is vegetarian'."
    entry = stored.get(key) or {"name": display, "diets": []}
    for diet in diets:
        if diet not in entry["diets"]:
            entry["diets"].append(diet)
    if key != "me":
        entry["name"] = display
    stored[key] = entry
    memory.set(DIETS_KEY, stored)
    who = "you" if key == "me" else display
    return (
        f"Got it: I will remember {who} {'are' if key == 'me' else 'is'} "
        f"{', '.join(entry['diets'])} when planning meals and dinner parties."
    )


# Dinner parties ---------------------------------------------------------------------------


def _guest_names(text: str) -> List[str]:
    text = re.sub(r"\b(?:my\s+friends?|friends?)\b", " ", text or "", flags=re.I)
    names = []
    for part in re.split(r"\s*(?:,|&|\band\b|\bplus\b)\s*", text, flags=re.I):
        part = part.strip().strip(".!?")
        if part and re.fullmatch(r"[^\W\d_][\w'-]*(?:\s+[^\W\d_][\w'-]*)?", part):
            names.append(part)
    return names


def _join(items: Sequence[str]) -> str:
    items = list(items)
    if len(items) < 2:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def plan_menu(diets: Iterable[str]) -> Dict[str, Optional[str]]:
    diets = list(diets)
    menu = {}
    for course in ("starter", "main", "dessert"):
        fitting = _fitting(diets, course)
        menu[course] = fitting[0] if fitting else None
    return menu


def handle_dinner_party(match, context) -> str:
    memory = context.memory
    groups = match.groupdict()
    stored = dietary_restrictions(memory)
    named = _guest_names(groups.get("guests") or "")
    guests: List[Tuple[str, str]] = []
    for name in named:
        key, display = _person(name)
        if key not in {k for k, _ in guests}:
            guests.append((key, stored.get(key, {}).get("name", display)))
    if not guests and not (groups.get("guests") or "").strip():
        guests = [(k, v.get("name", k)) for k, v in sorted(stored.items()) if k != "me"]
    if "me" in stored and "me" not in {k for k, _ in guests}:
        guests.append(("me", "you"))
    diets: List[str] = []
    lines = []
    for key, display in guests:
        entry = stored.get(key)
        if entry and entry.get("diets"):
            diets.extend(d for d in entry["diets"] if d not in diets)
            lines.append(f"- {_describe_person(key, entry)}")
        else:
            lines.append(f"- {display}: no restrictions I know of")
    menu = plan_menu(diets)
    memory.set_session(MENU_SESSION_KEY, [name for name in menu.values() if name])
    who = _join([display for key, display in guests if key != "me"]) or "your guests"
    when = (groups.get("when") or "").strip().strip(".!?")
    courses = []
    for course, name in menu.items():
        courses.append(f"- {course.capitalize()}: {name or 'nothing in my recipe book fits everyone, try a cheese-free fruit platter'}")
    notes = [DIET_NOTES[d] for d in diets if d in DIET_NOTES]
    note_line = f"\nRemember to {'; '.join(notes)}." if notes else ""
    guest_block = ("Guests:\n" + "\n".join(lines) + "\n") if guests else ""
    dishes = [name for name in menu.values() if name]
    shown = [d for d in diets if not (d == "vegetarian" and "vegan" in diets)]
    friendly = f" Everything is {_join(shown)}." if shown else ""
    invite = (
        f"Hi {who}! I'm hosting dinner{' ' + when if when else ''} and would love you to "
        f"come. On the menu: {', '.join(dishes)}.{friendly} Let me know if you can make it!"
    )
    return (
        f"Dinner party menu for {who}{' ' + when if when else ''}:\n{guest_block}"
        f"Menu:\n" + "\n".join(courses) + note_line + "\n"
        f"Invitation you can send:\n\"{invite}\"\n"
        "Say 'add the menu to my grocery list' to shop for it."
    )


# Suggestions ------------------------------------------------------------------------------


def suggestions(memory, now: datetime) -> List[str]:
    """Ideas based on what Jarvis remembers, most useful first."""

    ideas = []
    ticked = ticked_groceries(memory)
    groceries = [item for item in grocery_list(memory) if item not in ticked]
    if groceries:
        preview = ", ".join(groceries[:3]) + (", ..." if len(groceries) > 3 else "")
        ideas.append(
            f"You have {len(groceries)} item{'s' if len(groceries) != 1 else ''} on your "
            f"grocery list ({preview}). Say 'show my grocery list' before you shop."
        )
    if memory.get(MEALS_KEY):
        logged = {e.get("meal") for e in meals_on(memory, now.date().isoformat())}
        expected = [meal for meal, hour in (("breakfast", 10), ("lunch", 14), ("dinner", 20))
                    if now.hour >= hour and meal not in logged]
        if expected:
            ideas.append(
                f"You have not logged {expected[-1]} yet today: tell me with "
                f"'I had ... for {expected[-1]}'."
            )
    friends = [v.get("name", k) for k, v in sorted(dietary_restrictions(memory).items())
               if k != "me"]
    if friends:
        ideas.append(
            f"Planning a get-together? I remember dietary needs for {', '.join(friends[:3])}: "
            f"say 'plan a dinner party for {' and '.join(friends[:2])}'."
        )
    return ideas


def handle_suggestions(match, context) -> str:
    ideas = suggestions(context.memory, context.now())
    if not ideas:
        return (
            "Here are a few ideas to get started:\n"
            "- Rename me: 'call yourself Friday'.\n"
            "- Dress me up: 'wear a top hat' or 'show your avatar'.\n"
            "- Tell me about friends' diets ('Sam is vegetarian'), then 'plan a dinner party "
            "for Sam'.\n"
            "- Log what you eat: 'I had porridge for breakfast'."
        )
    return "Here is what I would suggest:\n" + "\n".join(f"- {idea}" for idea in ideas)


def greeting_suggestions(memory, now: datetime) -> List[str]:
    """The suggestions to add to the greeting, given the proactivity level."""

    return suggestions(memory, now)[: PROACTIVE_SUGGESTIONS[proactivity_of(memory)]]


def _recipe_aliases() -> List[str]:
    aliases = []
    for recipe in RECIPES:
        aliases.append(recipe.name)
        last = recipe.name.split()[-1]
        if last not in ("salad", "greens", "bowl"):
            aliases.append(last)
            if last.endswith("s"):
                aliases.append(last[:-1])
    return aliases


RECIPE_WORDS = _alternation(_recipe_aliases())
