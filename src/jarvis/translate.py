"""An offline phrasebook for common travel and courtesy phrases.

It looks whole phrases up; it does not translate free text, and says so when a
phrase is missing instead of guessing.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Tuple

from jarvis.nl import VERBATIM_POLITE, flatten

LANGUAGES = ("spanish", "french", "german", "italian", "portuguese", "swahili")

# English first (alternatives after "|"), then one column per language.
_TABLE = """
hello|hi ; hola ; bonjour ; hallo ; ciao ; olá ; hujambo
good morning ; buenos días ; bonjour ; guten Morgen ; buongiorno ; bom dia ; habari za asubuhi
good evening ; buenas tardes ; bonsoir ; guten Abend ; buonasera ; boa noite ; habari za jioni
good night ; buenas noches ; bonne nuit ; gute Nacht ; buonanotte ; boa noite ; usiku mwema
goodbye|bye ; adiós ; au revoir ; auf Wiedersehen ; arrivederci ; adeus ; kwaheri
see you later ; hasta luego ; à plus tard ; bis später ; a dopo ; até logo ; tutaonana baadaye
please ; por favor ; s'il vous plaît ; bitte ; per favore ; por favor ; tafadhali
thank you|thanks ; gracias ; merci ; danke ; grazie ; obrigado (said by a man) / obrigada (said by a woman) ; asante
thank you very much ; muchas gracias ; merci beaucoup ; vielen Dank ; grazie mille ; muito obrigado (said by a man) / muito obrigada (said by a woman) ; asante sana
you're welcome|you are welcome ; de nada ; de rien ; gern geschehen ; prego ; de nada ; karibu
yes ; sí ; oui ; ja ; sì ; sim ; ndiyo
no ; no ; non ; nein ; no ; não ; hapana
excuse me ; disculpe ; excusez-moi ; entschuldigung ; mi scusi ; com licença ; samahani
i'm sorry|i am sorry|sorry ; lo siento ; je suis désolé (said by a man) / je suis désolée (said by a woman) ; es tut mir leid ; mi dispiace ; desculpe ; pole
how are you ; ¿cómo está? ; comment allez-vous ? ; wie geht es Ihnen? ; come sta? ; como está? ; habari yako?
i'm fine|i am fine ; estoy bien ; je vais bien ; mir geht es gut ; sto bene ; estou bem ; nzuri
what is your name|what's your name ; ¿cómo se llama? ; comment vous appelez-vous ? ; wie heißen Sie? ; come si chiama? ; como se chama? ; jina lako nani?
my name is ; me llamo ; je m'appelle ; ich heiße ; mi chiamo ; o meu nome é ; jina langu ni
nice to meet you ; mucho gusto ; enchanté (said by a man) / enchantée (said by a woman) ; freut mich ; piacere ; prazer em conhecê-lo (to a man) / prazer em conhecê-la (to a woman) ; nafurahi kukutana nawe
do you speak english ; ¿habla inglés? ; parlez-vous anglais ? ; sprechen Sie Englisch? ; parla inglese? ; fala inglês? ; unazungumza Kiingereza?
i don't understand|i do not understand ; no entiendo ; je ne comprends pas ; ich verstehe nicht ; non capisco ; não entendo ; sielewi
where is the bathroom|where is the toilet ; ¿dónde está el baño? ; où sont les toilettes ? ; wo ist die Toilette? ; dov'è il bagno? ; onde fica o banheiro? ; choo kiko wapi?
where is the train station ; ¿dónde está la estación de tren? ; où est la gare ? ; wo ist der Bahnhof? ; dov'è la stazione? ; onde fica a estação de trem? ; kituo cha treni kiko wapi?
where is the hospital ; ¿dónde está el hospital? ; où est l'hôpital ? ; wo ist das Krankenhaus? ; dov'è l'ospedale? ; onde fica o hospital? ; hospitali iko wapi?
how much is it|how much does it cost ; ¿cuánto cuesta? ; combien ça coûte ? ; wie viel kostet das? ; quanto costa? ; quanto custa? ; ni bei gani?
the bill please|the check please ; la cuenta, por favor ; l'addition, s'il vous plaît ; die Rechnung, bitte ; il conto, per favore ; a conta, por favor ; bili, tafadhali
help ; ¡ayuda! ; au secours ! ; Hilfe! ; aiuto! ; socorro! ; msaada!
call a doctor ; llame a un médico ; appelez un médecin ; rufen Sie einen Arzt ; chiami un medico ; chame um médico ; mwite daktari
call the police ; llame a la policía ; appelez la police ; rufen Sie die Polizei ; chiami la polizia ; chame a polícia ; waite polisi
i am lost|i'm lost ; estoy perdido (said by a man) / estoy perdida (said by a woman) ; je suis perdu (said by a man) / je suis perdue (said by a woman) ; ich habe mich verlaufen ; mi sono perso (said by a man) / mi sono persa (said by a woman) ; estou perdido (said by a man) / estou perdida (said by a woman) ; nimepotea
i am hungry|i'm hungry ; tengo hambre ; j'ai faim ; ich habe Hunger ; ho fame ; estou com fome ; nina njaa
i am thirsty|i'm thirsty ; tengo sed ; j'ai soif ; ich habe Durst ; ho sete ; estou com sede ; nina kiu
i love you ; te quiero ; je t'aime ; ich liebe dich ; ti amo ; eu te amo ; nakupenda
happy birthday ; feliz cumpleaños ; joyeux anniversaire ; alles Gute zum Geburtstag ; buon compleanno ; feliz aniversário ; heri ya siku ya kuzaliwa
merry christmas ; feliz Navidad ; joyeux Noël ; frohe Weihnachten ; buon Natale ; feliz Natal ; heri ya Krismasi
happy new year ; feliz año nuevo ; bonne année ; frohes neues Jahr ; buon anno ; feliz ano novo ; heri ya mwaka mpya
cheers ; ¡salud! ; santé ! ; prost! ; salute! ; saúde! ; maisha marefu!
water ; agua ; eau ; Wasser ; acqua ; água ; maji
food ; comida ; nourriture ; Essen ; cibo ; comida ; chakula
coffee ; café ; café ; Kaffee ; caffè ; café ; kahawa
tea ; té ; thé ; Tee ; tè ; chá ; chai
bread ; pan ; pain ; Brot ; pane ; pão ; mkate
friend ; amigo (a man) / amiga (a woman) ; ami (a man) / amie (a woman) ; Freund (a man) / Freundin (a woman) ; amico (a man) / amica (a woman) ; amigo (a man) / amiga (a woman) ; rafiki
today ; hoy ; aujourd'hui ; heute ; oggi ; hoje ; leo
tomorrow ; mañana ; demain ; morgen ; domani ; amanhã ; kesho
yesterday ; ayer ; hier ; gestern ; ieri ; ontem ; jana
"""

_LANGUAGE = r"(?:" + "|".join(LANGUAGES) + r"|english)"
_END = r"[\"'”’]?\s*[?!.]*\s*$"
_QUOTE = r"[\"'“‘]?"
# Translating a gene sequence belongs to the science skill.
_NOT_SEQUENCE = r"(?![^\n]*\b(?:dna|rna|codon|sequence|protein)\b)"
PATTERNS = (
    VERBATIM_POLITE + _NOT_SEQUENCE + r"translate\s+" + _QUOTE + r"(?P<text>.+?)[\"'”’]?\s+(?:from\s+(?P<source>"
    + _LANGUAGE + r")\s+)?(?:in)?to\s+(?P<target>[a-z]+)" + _END,
    VERBATIM_POLITE + _NOT_SEQUENCE + r"translate\s+(?:from\s+(?P<source>" + _LANGUAGE + r")\s+)?(?:in)?to\s+"
    r"(?P<target>" + _LANGUAGE + r")\s*[:,]\s*" + _QUOTE + r"(?P<text>.+?)" + _END,
    VERBATIM_POLITE + r"(?:how\s+(?:do|would)\s+(?:you|i)\s+say|what(?:'s|\s+is)|how\s+to\s+say)\s+" + _QUOTE
    + r"(?P<text>.+?)[\"'”’]?\s+in\s+(?P<target>" + _LANGUAGE + r")" + _END,
    VERBATIM_POLITE + r"what\s+does\s+" + _QUOTE + r"(?P<text>.+?)[\"'”’]?\s+mean\s+in\s+(?P<target>english)" + _END,
    VERBATIM_POLITE + r"what\s+does\s+" + _QUOTE + r"(?P<text>.+?)[\"'”’]?\s+mean\s+in\s+(?P<source>" + _LANGUAGE
    + r")" + _END,
    r"^\s*(?:what\s+(?:languages|phrases)\s+can\s+you\s+translate|(?:show\s+(?:me\s+)?(?:the\s+)?)?"
    r"phrase\s*book)" + _END,
)


def _key(text: str) -> str:
    """``text`` for comparison: no accents, case or punctuation."""

    text = unicodedata.normalize("NFKD", flatten(text).lower())
    text = "".join(char for char in text if not unicodedata.combining(char)).replace("ß", "ss")
    return " ".join(re.findall(r"\w+", re.sub(r"['’]", "", text)))


def _load() -> List[Tuple[List[str], Dict[str, str]]]:
    rows = []
    for row in _TABLE.strip().splitlines():
        english, *others = [cell.strip() for cell in row.split(" ; ")]
        rows.append((english.split("|"), dict(zip(LANGUAGES, others))))
    return rows


PHRASES = _load()


def _forms(cell: str) -> List[str]:
    return [_key(re.sub(r"\([^)]*\)", "", form)) for form in cell.split(" / ")]


def lookup(text: str, target: str, source: str = "") -> List[Tuple[str, str]]:
    """The ``(source language, translation)`` pairs for a whole phrase."""

    key = _key(text)
    found = []
    for english, others in PHRASES:
        if source in ("", "english") and key in map(_key, english):
            if target in others:
                found.append(("english", others[target]))
                continue
        for language, cell in others.items():
            if source in ("", language) and language != target and key in _forms(cell):
                translation = english[0] if target == "english" else others.get(target)
                if translation:
                    found.append((language, translation))
    return list(dict.fromkeys(found))


_AMBIGUOUS_QUESTION_PATTERNS = (
    re.compile(
        VERBATIM_POLITE + r"(?:what(?:'s|\s+is))\s+" + _QUOTE
        + r".+?[\"'”’]?\s+in\s+(?:"
        + _LANGUAGE
        + r")"
        + _END,
        re.IGNORECASE,
    ),
    re.compile(
        VERBATIM_POLITE + r"what\s+does\s+" + _QUOTE
        + r".+?[\"'”’]?\s+mean\s+in\s+(?:"
        + _LANGUAGE
        + r")"
        + _END,
        re.IGNORECASE,
    ),
)


def _is_ambiguous_translation_question(text: str) -> bool:
    return any(pattern.search(text) for pattern in _AMBIGUOUS_QUESTION_PATTERNS)


def handle(match: "re.Match[str]", context: Any) -> str:
    groups = match.groupdict()
    names = ", ".join(name.capitalize() for name in LANGUAGES)
    if not groups.get("text"):
        phrases = ", ".join(english[0] for english, _ in PHRASES)
        return (
            f"I have {len(PHRASES)} phrases offline between English and {names}: {phrases}. "
            "Try 'how do you say thank you in French?'."
        )
    text = flatten(groups["text"]).strip(" \"'“”‘’?!.")
    target = (groups.get("target") or "english").lower()
    source = (groups.get("source") or "").lower()
    if target not in (*LANGUAGES, "english"):
        from jarvis.skills import _continue_after

        return _continue_after(
            "translate-phrase", match, context,
            default=f"I only have phrases for {names} and English.",
        )
    # A phrase the other way round: "translate gracias to english".
    found = lookup(text, target, source)
    if not found:
        if _is_ambiguous_translation_question(match.string):
            from jarvis.skills import _continue_after

            return _continue_after("translate-phrase", match, context)
        return (
            f"'{text}' is not in my offline phrasebook, and I would rather not guess. It holds "
            f"{len(PHRASES)} common phrases; say 'phrasebook' to see them."
        )
    by_translation: Dict[str, List[str]] = {}
    for language, translation in found:
        by_translation.setdefault(translation, []).append(language.capitalize())
    lines = [
        f"'{text}' ({' or '.join(languages)}) in {target.capitalize()}: {translation}"
        for translation, languages in by_translation.items()
    ]
    return "\n".join(lines)
