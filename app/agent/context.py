"""In-memory per-session conversation context (MVP: lost on restart, bounded in size)."""

import uuid
from collections import OrderedDict
import time
from dataclasses import dataclass, field
from typing import Any

from app.agent.contact import ContactInfo, PendingContact
from app.core.constants import DEMO_ORG_ID
from app.agent.hotels import OFFER_TTL_SECONDS, HotelRequest
from app.nlp.entity_extractor import is_conversational_word
from app.nlp.pipeline import OOD_LABEL, NLPResult

LANGUAGE_CONFIDENCE_THRESHOLD = 0.7
MAX_REMEMBERED_DESTINATIONS = 3
MAX_SESSIONS = 1000


@dataclass
class ConversationContext:
    """What the agent remembers within a session."""

    session_id: str
    conversation_id: str | None = None
    language: str | None = None
    last_destinations: list[str] = field(default_factory=list)
    last_intent: str | None = None  # last in-domain intent, used to rescue follow-ups like "et demain ?"
    phone: str | None = None  # E.164 number the customer gave earlier in the session
    hotel_request: HotelRequest | None = None  # stay details collected so far (city, dates, guests, budget)
    hotel_offers: list[dict[str, Any]] = field(default_factory=list)  # offers shown, waiting for the customer's choice
    hotel_offers_at: float = 0.0  # time.monotonic() when they were shown
    contact: ContactInfo = field(default_factory=ContactInfo)  # name and callback time given so far (the phone is `phone`)
    pending_contact: PendingContact | None = None  # a complete request waiting for the details above
    last_reference: str | None = None  # reference of the inquiry recorded in this session ("026379EC"), for "what is my ticket?"
    turn_count: int = 0

    def update_from_nlp(self, nlp_result: NLPResult) -> None:
        """Adopt a confidently detected language and in-domain intent, remember up to 3 recent destinations, count the turn."""
        if nlp_result.language != "unknown" and nlp_result.language_confidence > LANGUAGE_CONFIDENCE_THRESHOLD:
            self.language = nlp_result.language
        if not nlp_result.is_out_of_domain and nlp_result.intent != OOD_LABEL:
            self.last_intent = nlp_result.intent
        if nlp_result.phone:
            self.phone = nlp_result.phone
        merged: list[str] = []
        for dest in [*nlp_result.destinations, *self.last_destinations]:
            if dest not in merged and not is_conversational_word(dest):
                merged.append(dest)
        self.last_destinations = merged[:MAX_REMEMBERED_DESTINATIONS]
        self.turn_count += 1

    def show_hotel_offers(self, offers: list[dict[str, Any]]) -> None:
        """Remember the offers just presented, so the next message can pick one."""
        self.hotel_offers, self.hotel_offers_at = list(offers), time.monotonic()

    def pending_hotel_offers(self) -> list[dict[str, Any]]:
        """The offers still worth booking: Amadeus prices and rooms move, so they expire after OFFER_TTL_SECONDS."""
        if self.hotel_offers and time.monotonic() - self.hotel_offers_at > OFFER_TTL_SECONDS:
            self.hotel_offers = []
        return self.hotel_offers

    def finish_hotel_booking(self) -> None:
        self.hotel_offers, self.hotel_request = [], None

    def get_implicit_destination(self) -> str | None:
        """Most recent destination, for follow-ups like 'et la météo ?'."""
        return self.last_destinations[0] if self.last_destinations else None


class ContextStore:
    """LRU map (organization, session_id) -> ConversationContext. Two organizations never share a context, whatever session id
    their clients choose."""

    def __init__(self, max_sessions: int = MAX_SESSIONS) -> None:
        self._max = max_sessions
        self._items: OrderedDict[str, ConversationContext] = OrderedDict()

    def get(self, session_id: str, org_id: "uuid.UUID" = DEMO_ORG_ID) -> ConversationContext:
        """Fetch or create the context, marking it most recently used."""
        key = f"{org_id}:{session_id}"
        ctx = self._items.get(key)
        if ctx is None:
            ctx = ConversationContext(session_id=session_id)
            self._items[key] = ctx
            while len(self._items) > self._max:
                self._items.popitem(last=False)
        else:
            self._items.move_to_end(key)
        return ctx

    def __len__(self) -> int:
        return len(self._items)
