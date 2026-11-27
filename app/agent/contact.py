"""Who to call back, and when: the three details collected before a flight or hotel request is recorded.

Pure functions and small dataclasses (no database, no LLM): the agent asks for what is missing, ONE question at a time, and
reads the answers in French, English, Arabic and Tunisian Latin script. The callback time stays free text ("demain matin",
"بكرة الصبح", "entre 10h et 12h"): the advisor reads it, nothing parses it."""

import re
import unicodedata
from dataclasses import dataclass, field, replace
from typing import Any

from app.nlp.entity_extractor import EntityResult, is_conversational_word

NAME_MAX = 60
TIME_MAX = 120
MAX_BARE_TIME_WORDS = 8  # a callback time answered without any time word ("quand vous voulez") stays short

FIELDS = ("name", "phone", "callback_time")  # the order the agent asks in


# ------------------------------------------------------------------ what we have
@dataclass(frozen=True)
class ContactInfo:
    name: str | None = None
    phone: str | None = None  # E.164, as extracted by the NER
    callback_time: str | None = None

    def missing(self) -> list[str]:
        return [f for f in FIELDS if not getattr(self, f)]

    def summary_line(self) -> str:
        """One line for the advisor: "Contact : Ahmed Dridi · +216 55 123 456 · à rappeler : demain matin"."""
        return "Contact : {} · {} · à rappeler : {}".format(
            self.name or "nom non précisé", self.phone or "téléphone non précisé", self.callback_time or "moment non précisé",
        )


@dataclass
class PendingContact:
    """A request that is complete except for the contact details: kept in the session until the customer has given them."""

    kind: str  # "inquiry" (flight, or hotel without offers) or "hotel_choice" (the customer picked an offer)
    intent: str  # "flight_inquiry" | "hotel_inquiry"
    entities: EntityResult
    message: str
    chosen: dict[str, Any] | None = None  # the offer picked ("hotel_choice")
    extras: dict[str, Any] = field(default_factory=dict)  # searches already made ("inquiry"): they are not run twice


# ------------------------------------------------------------------ the questions (one at a time, canned: no LLM cost, no drift)
QUESTIONS = {
    "fr": {
        "name": "Pour enregistrer votre demande, quel est votre nom complet ?",
        "phone": "Merci ! Quel est votre numéro de téléphone (ou WhatsApp), pour que notre conseiller puisse vous rappeler ?",
        "callback_time": "Parfait. À quel moment préférez-vous être rappelé(e) : le matin, l'après-midi, le soir, ou entre deux heures précises ?",
    },
    "en": {
        "name": "To record your request, what is your full name?",
        "phone": "Thank you! What phone (or WhatsApp) number can our advisor call you on?",
        "callback_time": "Perfect. When would you like to be called back: morning, afternoon, evening, or between two specific times?",
    },
    "ar": {
        "name": "لتسجيل طلبك، ما هو اسمك الكامل؟",
        "phone": "شكراً! ما هو رقم هاتفك (أو واتساب) حتى يتصل بك مستشارنا؟",
        "callback_time": "تمام. في أي وقت تفضّل أن نتصل بك: صباحاً، بعد الظهر، مساءً، أو بين ساعتين محددتين؟",
    },
}


def question_for(field_name: str, group: str) -> str:
    return QUESTIONS.get(group, QUESTIONS["fr"])[field_name]


# ------------------------------------------------------------------ reading answers
def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")


_WORD = r"[^\W\d_]+(?:['’\-][^\W\d_]+)*"
_NAME = rf"(?P<n>{_WORD}(?:\s+{_WORD}){{0,3}})"
_EXPLICIT_NAME = re.compile(
    r"(?:je\s+m['’]\s*appelle|mon\s+(?:nom|pr[ée]nom)(?:\s+complet)?\s+(?:est|c['’]est)|moi\s+c['’]est|my\s+(?:full\s+)?name\s+is|"
    r"my\s+name['’]s|name['’]s|اسمي|إسمي|اسمى|أنا\s+اسمي|انا\s+اسمي|esmi|ismi|asmi|esmi\s+houwa|3andi\s+esm|esme)\s*[:\-]?\s*" + _NAME,
    re.IGNORECASE,
)
_AWAITED_NAME_PREFIX = re.compile(r"^\s*(?:je\s+suis|i\s*(?:am|['’]m)|it['’]s|c['’]est|ena|ana|أنا|انا)\s+", re.IGNORECASE)
_NAME_STOP = frozenset({
    "et", "and", "mon", "ma", "my", "numero", "number", "phone", "tel", "telephone", "whatsapp", "appelez", "appelle", "call",
    "rappelez", "demain", "tomorrow", "matin", "soir", "morning", "evening", "afternoon", "aprem", "merci", "thanks", "svp", "stp",
    "please", "من", "رقمي", "وهاتفي",
})


def _clean_name(raw: str) -> str | None:
    words: list[str] = []
    for word in raw.split():
        if _fold(word) in _NAME_STOP:
            break
        words.append(word)
    while words and is_conversational_word(words[0]):  # "Bonjour Ahmed Dridi"
        words.pop(0)
    while words and is_conversational_word(words[-1]):  # "Ahmed Dridi merci"
        words.pop()
    name = " ".join(words).strip(" -'’")
    if len(name) < 2 or len(name) > NAME_MAX or is_conversational_word(name):
        return None
    return " ".join(w[:1].upper() + w[1:] if w.isascii() or w.islower() else w for w in name.split())


_TIME_WORDS = (
    # French
    r"matin|apres-?midi|apr[eè]s midi|soir|soiree|midi|journee|nuit|demain|apres-?demain|lundi|mardi|mercredi|jeudi|vendredi|samedi|dimanche|"
    r"n'importe quand|a tout moment|des que possible|quand vous voulez|peu importe|"
    # English
    r"morning|afternoon|evening|noon|tonight|night|tomorrow|any ?time|whenever|asap|as soon as|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday|"
    # Tunisian Latin
    r"sbah|sba7|sbeh|s7ar|3chiya|aachia|achia|3achia|3achiya|ghudwa|ghodwa|ghoudwa|ghodoua|ghdwa|bokra|bokrah|ndhohr|dhohr|ndhor|nhar|kol wa9t|ay w9t|"
    r"ay waqt|ay wa9t|"
    # clock times: 10h, 10h30, 10:30, 3pm, "entre 10 et 12"
    r"\d{1,2}\s*(?:h|:|heures?)\s*\d{0,2}|\d{1,2}\s*(?:am|pm)|entre\s+\d{1,2}\s*(?:h|et|and|-)|between\s+\d{1,2}"
)
_ARABIC_TIME = ("الصبح", "صباح", "الصباح", "المساء", "مساء", "العشيه", "عشيه", "الظهر", "ظهر", "بعد الظهر", "الليل", "ليل", "بكره", "غدا",
                "غدوه", "اي وقت", "في اي وقت", "كل وقت", "اليوم", "بعد غد", "الساعه")
_TIME_RE = re.compile(rf"(?<![\w])(?:{_TIME_WORDS})(?![\w])")
_CALL_ME = re.compile(r"(?:rappel(?:ez|er)|appel(?:ez|er)|contactez)[- ]?moi|call me|ring me|phone me|اتصل(?:وا)?\s+(?:بي|بيا)|عيطول?ي|3ayetli|3aytouli", re.IGNORECASE)


def looks_like_time(text: str) -> bool:
    folded = _fold(text)
    return bool(_TIME_RE.search(folded)) or any(word in folded for word in _ARABIC_TIME)


def extract_name(text: str, *, awaiting: bool) -> str | None:
    """A full name: after "je m'appelle" / "my name is" / "اسمي" / "esmi" anywhere in the message; or, when the agent just asked
    for it, the message itself ("Ahmed Dridi", "Je suis Ahmed Dridi")."""
    match = _EXPLICIT_NAME.search(text)
    if match:
        return _clean_name(match.group("n"))
    if not awaiting or "?" in text or "؟" in text or any(ch.isdigit() for ch in text) or looks_like_time(text):
        return None
    body = _AWAITED_NAME_PREFIX.sub("", text.strip()).strip(" .!,;:،")
    words = re.findall(_WORD, body)
    if not 1 <= len(words) <= 4 or len(" ".join(words)) != len(re.sub(r"\s+", " ", body)):  # something besides the words: not a name
        return None
    return _clean_name(" ".join(words))


def extract_callback_time(text: str, *, awaiting: bool, allow_bare: bool = True) -> str | None:
    """The preferred time, as the customer wrote it. A message with a time word counts when it is awaited or when the
    customer asks to be called ("rappelez-moi demain matin"); an awaited answer without one ("quand vous voulez") is
    kept if it is short and `allow_bare` (the message is not about something else)."""
    clean = " ".join(text.split()).strip(" .!،")
    if not clean or "?" in clean or "؟" in clean:
        return None
    if looks_like_time(clean):
        return clean[:TIME_MAX] if awaiting or _CALL_ME.search(clean) else None
    if awaiting and allow_bare and len(clean.split()) <= MAX_BARE_TIME_WORDS and not is_conversational_word(clean):
        return clean[:TIME_MAX]
    return None


# "..., mon numéro est 55 123 456": the number and the words that introduce it are not part of a name
_PHONE_RUN = re.compile(
    r"(?:(?:,|;|،|et|and)\s*)?(?:(?:mon|ma|my|رقمي|numero|numéro|number|num|tel|tél|telephone|téléphone|whatsapp|phone)\s*"
    r"(?:de\s+)?(?:est|is|:|c['’]est)?\s*)*[+\d][\d\s.\-()]{5,}",
    re.IGNORECASE,
)

# message intents that mean "the customer moved on to something else", not "here is my answer"
_OTHER_TOPICS = frozenset({"weather", "currency", "destination", "flight_inquiry", "hotel_inquiry", "travel_faq", "visa"})


def absorb(contact: ContactInfo, nlp: Any, awaiting: str | None) -> tuple[ContactInfo, bool]:
    """Read one message for contact details. Returns the updated contact and whether the message GAVE some (so it is an
    answer, and must not also be processed as a new request).

    Explicit statements are read at any time ("je m'appelle X", "rappelez-moi demain matin"); a bare answer is read only
    for the field that was asked, and never when the message is about a place or another topic."""
    text: str = nlp.original_text
    entities: EntityResult = nlp.entities
    confident_other = nlp.intent in _OTHER_TOPICS and nlp.intent_confidence >= 0.6 and not nlp.is_out_of_domain
    bare_ok = not entities.destinations and not confident_other
    updated = contact

    if entities.phone and (awaiting == "phone" or not contact.phone):
        updated = replace(updated, phone=entities.phone)
    name = extract_name(_PHONE_RUN.sub("", text).strip(" ,;،") if entities.phone else text, awaiting=awaiting == "name" and bare_ok)
    if name:
        updated = replace(updated, name=name)
    elif awaiting == "callback_time" or _CALL_ME.search(text):  # a name and a time in one message: the name wins, then it asks again
        when = extract_callback_time(text, awaiting=awaiting == "callback_time", allow_bare=bare_ok)
        if when and not entities.destinations:  # "météo à Djerba demain" is a question about a place, not a time to call
            updated = replace(updated, callback_time=when)
    return updated, updated != contact
