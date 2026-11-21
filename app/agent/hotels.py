"""Hotel booking conversation: collect the stay details over several turns, and recognise which offer the customer picks.

Pure functions and small dataclasses, so they are testable without Amadeus, an LLM or a database."""

import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date
from typing import Any

from app.nlp.entity_extractor import DateEntity, EntityResult

OFFER_TTL_SECONDS = 1800  # Amadeus prices and rooms move: offers shown more than 30 minutes ago are not booked blindly
MAX_CHOICE_WORDS = 10  # a choice is short ("la deuxième", "I'll take the cheapest"); longer messages are something else


# ------------------------------------------------------------------ the stay being collected
@dataclass(frozen=True)
class HotelRequest:
    """What the customer has told us so far about the stay (kept in the session, completed turn by turn)."""

    city: str | None = None  # entity key: catalogue slug or "raw:Name"
    check_in: date | None = None
    check_out: date | None = None
    guests: int | None = None
    budget: str | None = None

    def missing(self) -> list[str]:
        """Field names in the order the agent asks for them (same labels as the inquiry tool)."""
        out = []
        if not self.city:
            out.append("destination")
        if not (self.check_in and self.check_out):
            out.append("dates")
        if not self.guests:
            out.append("travelers")
        return out

    def merged_with(self, newer: "HotelRequest") -> "HotelRequest":
        """This request completed (and corrected) by what the customer just said."""
        check_in, check_out = newer.check_in or self.check_in, newer.check_out or self.check_out
        if self.check_in and not self.check_out and newer.check_in and not newer.check_out and newer.check_in > self.check_in:
            check_in, check_out = self.check_in, newer.check_in  # "du 20 décembre" ... then "jusqu'au 27" = the check-out
        return HotelRequest(
            city=newer.city or self.city, check_in=check_in, check_out=check_out,
            guests=newer.guests or self.guests, budget=newer.budget or self.budget,
        )


def _iso(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def request_from_entities(entities: EntityResult) -> HotelRequest:
    """The stay details present in one message: a range ("du 20 au 27 décembre") or one/two absolute dates."""
    check_in = check_out = None
    for d in entities.dates:
        if d.type == "range" and "/" in d.normalized:
            first, _, second = d.normalized.partition("/")
            check_in, check_out = _iso(first), _iso(second)
            break
    if check_in is None:
        singles = sorted(x for x in (_iso(d.normalized) for d in entities.dates if d.type == "absolute") if x)
        if singles:
            check_in = singles[0]
            check_out = singles[1] if len(singles) > 1 else None
    return HotelRequest(
        city=entities.destinations[0] if entities.destinations else None,
        check_in=check_in, check_out=check_out, guests=entities.travelers, budget=entities.budget,
    )


def apply_to_entities(request: HotelRequest, entities: EntityResult) -> EntityResult:
    """The entities of this turn with the accumulated stay details filled in (what the hotel tool reads)."""
    dates = list(entities.dates)
    if request.check_in and request.check_out:
        dates = [DateEntity(
            raw=f"{request.check_in.isoformat()} / {request.check_out.isoformat()}",
            normalized=f"{request.check_in.isoformat()}/{request.check_out.isoformat()}", type="range",
        )]
    return replace(
        entities,
        destinations=[request.city] if request.city else list(entities.destinations),
        dates=dates, travelers=request.guests or entities.travelers, budget=request.budget or entities.budget,
    )


def has_stay_details(entities: EntityResult) -> bool:
    """True when a message carries dates or a guest count (an answer to "for which dates / how many people?")."""
    return bool(entities.dates) or entities.travelers is not None


# ------------------------------------------------------------------ which offer did the customer pick?
def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")


_ORDINALS: dict[int, frozenset[str]] = {
    1: frozenset({"1er", "1ere", "1re", "1st", "premier", "premiere", "first", "الاول", "الاولي", "اول", "الاولى"}),
    2: frozenset({"2eme", "2e", "2nd", "deuxieme", "second", "seconde", "الثاني", "الثانيه", "ثاني", "ثانيه"}),
    3: frozenset({"3eme", "3e", "3rd", "troisieme", "third", "الثالث", "الثالثه", "ثالث"}),
    4: frozenset({"4eme", "4e", "4th", "quatrieme", "fourth", "الرابع", "الرابعه", "رابع"}),
    5: frozenset({"5eme", "5e", "5th", "cinquieme", "fifth", "الخامس", "الخامسه", "خامس"}),
}
_CHEAPEST = re.compile(r"\b(moins cher|cheapest|least expensive|lowest price|pas cher)\b|الارخص|ارخص")
_NOT_A_CHOICE = re.compile(
    r"\b(personnes?|people|adults?|adultes?|nuits?|nights?|guests?|voyageurs?|travell?ers?|budget|dinars?|tnd|euros?|dt)\b"
    r"|\b\d{1,2}\s*(janv\w*|fev\w*|mars|avr\w*|mai|juin|juil\w*|aout|sept\w*|oct\w*|nov\w*|dec\w*|jan\w*|feb\w*|mar\w*|apr\w*|may|jun\w*|jul\w*|aug\w*|sep\w*)\b"
)
_GENERIC_NAME_WORDS = frozenset({"hotel", "hotels", "resort", "resorts", "suites", "suite", "inn", "the", "and", "spa", "residence", "grand", "palace"})


def choose_offer(text: str, offers: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The offer the customer picked from the list just shown, or None when the message is not a clear choice.

    Understands numbers and ordinals in French, English and Arabic ("2", "la deuxième", "the third one", "الثاني"),
    "the cheapest", and the hotel's name. Dates, guest counts and budgets are never read as a choice."""
    if not offers or not text or len(text.split()) > MAX_CHOICE_WORDS:
        return None
    folded = _fold(text)
    if _NOT_A_CHOICE.search(folded):
        return None
    tokens = re.findall(r"[\w']+", folded)

    if _CHEAPEST.search(folded):
        return min(offers, key=lambda o: o["total_price"])

    picked: set[int] = set()
    for token in tokens:
        if token.isdigit() and 1 <= int(token) <= len(offers):
            picked.add(int(token))
        for number, words in _ORDINALS.items():
            if token in words and number <= len(offers):
                picked.add(number)
    if len(picked) == 1:
        number = picked.pop()
        return next((o for o in offers if o["number"] == number), None)

    named = [o for o in offers if _names_hotel(folded, tokens, o["hotel_name"])]
    return named[0] if len(named) == 1 else None


def _names_hotel(folded_text: str, tokens: list[str], hotel_name: str) -> bool:
    name = _fold(hotel_name)
    if name in folded_text:
        return True
    distinctive = [t for t in re.findall(r"[\w']+", name) if len(t) >= 4 and t not in _GENERIC_NAME_WORDS]
    return bool(distinctive) and any(t in tokens for t in distinctive)


# ------------------------------------------------------------------ what goes on the inquiry
def _fr_date(iso: str | None) -> str:
    parsed = _iso(iso) if iso else None
    return parsed.strftime("%d/%m/%Y") if parsed else ""


def offer_recommendation(offer: dict[str, Any], limit: int = 255) -> str:
    """One line for `Inquiry.agent_recommendation` (a 255-character column): hotel, price, room, board, cancellation."""
    cur = offer["currency"]
    parts = [offer["hotel_name"], f"{round(offer['price_per_night'])} {cur}/nuit", f"total {round(offer['total_price'])} {cur}"]
    if offer.get("room_type"):
        parts.append(offer["room_type"] + (f" ({offer['bed_type']})" if offer.get("bed_type") else ""))
    if offer.get("breakfast_included") is True:
        parts.append("petit-déjeuner inclus")
    elif offer.get("breakfast_included") is False:
        parts.append("sans petit-déjeuner")
    if offer.get("refundable") is False:
        parts.append("non remboursable")
    elif offer.get("free_cancellation_until"):
        parts.append(f"annulation gratuite jusqu'au {_fr_date(offer['free_cancellation_until'])}")
    if offer.get("provider"):
        parts.append(f"via {offer['provider']}")
    text = " · ".join(parts)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def offer_summary(offer: dict[str, Any], city_label: str) -> str:
    """Full detail for `Inquiry.agent_summary` (free text): what the customer chose, and the Amadeus references the
    advisor needs to book it. Only values from the offer; unknowns are written as such."""
    cur = offer["currency"]
    breakfast = {True: "oui", False: "non", None: "non précisé"}[offer.get("breakfast_included")]
    cancellation = (
        "non remboursable" if offer.get("refundable") is False
        else f"gratuite jusqu'au {_fr_date(offer['free_cancellation_until'])}" if offer.get("free_cancellation_until")
        else "remboursable" if offer.get("refundable") else (offer.get("cancellation_text") or "non précisée")
    )
    room = " · ".join(x for x in (offer.get("room_type"), offer.get("bed_type")) if x) or "non précisée"
    lines = [
        f"Client choisit : {offer['hotel_name']} ({city_label}), option {offer.get('number', '?')}",
        f"Séjour : {_fr_date(offer['check_in'])} → {_fr_date(offer['check_out'])} ({offer['nights']} nuit(s)), {offer['guests']} pers.",
        f"Prix : {round(offer['price_per_night'])} {cur}/nuit · total {round(offer['total_price'])} {cur}",
        f"Chambre : {room} · petit-déjeuner : {breakfast} · annulation : {cancellation}",
        f"Réf. : hôtel {offer['hotel_id']} · offre {offer['offer_id']}",
    ]
    quality = " · ".join(
        x for x in (
            f"{offer['stars']:g}★" if offer.get("stars") else "",
            f"note {offer['rating']:g}/5" + (f" ({offer['review_count']} avis)" if offer.get("review_count") else "") if offer.get("rating") is not None else "",
        ) if x
    )
    if quality:
        lines.append(f"Hôtel : {quality}" + (f" · {offer['address']}" if offer.get("address") else ""))
    if offer.get("amenities"):
        lines.append(f"Équipements : {', '.join(offer['amenities'][:8])}")
    source = [
        f"prix indicatif via {offer['provider']}" if offer.get("provider") else "",
        f"fiche : {offer['hotel_link']}" if offer.get("hotel_link") else "",
        f"site : {offer['website']}" if offer.get("website") else "",
        f"tél : {offer['phone']}" if offer.get("phone") else "",
    ]
    if any(source):
        lines.append("Pour réserver : " + " · ".join(x for x in source if x))
    if offer.get("room_description"):
        lines.append(f"Détails : {offer['room_description'][:300]}")
    return "\n".join(lines)
