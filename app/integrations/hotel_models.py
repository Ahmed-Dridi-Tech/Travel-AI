"""Provider-neutral hotel offer format: what the orchestrator, the tool registry and the LLM prompt consume.

Any hotel source (TripAdvisor today) fills these; fields the source does not provide stay empty / None, and the
assistant then says "not specified" instead of guessing."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass
class HotelOffer:
    """One stay at one hotel. Prices are for the whole stay and party, in `currency`."""

    hotel_id: str
    hotel_name: str
    offer_id: str
    city_code: str  # the source's id for the city
    check_in: str  # ISO date
    check_out: str
    nights: int
    guests: int
    total_price: float
    price_per_night: float  # total / nights: derived, not quoted
    currency: str
    room_type: str  # e.g. "Standard room"; "" when the source does not say
    bed_type: str  # e.g. "King"; "" when the source does not say
    beds: int | None
    room_description: str  # free text about the hotel / room; never invented
    board_type: str | None  # ROOM_ONLY, BREAKFAST, HALF_BOARD...; None when not quoted
    breakfast_included: bool | None  # None = not stated: never guessed
    refundable: bool | None
    free_cancellation_until: str | None  # ISO date, when the source gives a deadline
    cancellation_text: str
    payment_type: str | None
    amenities: list[str] = field(default_factory=list)  # only what the hotel record lists
    # optional extras (absent for sources that do not have them)
    provider: str | None = None  # the booking partner quoting the price, e.g. "Booking.com"
    rating: float | None = None  # guest rating out of 5
    review_count: int | None = None
    stars: float | None = None  # official class, 1-5
    hotel_link: str | None = None  # the hotel's page at the source
    address: str | None = None
    website: str | None = None
    phone: str | None = None

    def to_llm_dict(self, number: int) -> dict[str, Any]:
        """Compact form for the LLM prompt: facts from the offer only (no ids: those stay in the session)."""
        data: dict[str, Any] = {
            "n": number, "hotel": self.hotel_name, "price_night": round(self.price_per_night), "total": round(self.total_price),
            "currency": self.currency, "room": self.room_type,
            "breakfast": self.breakfast_included,  # true / false / null (= not specified)
            "cancellation": _cancellation_label(self),
        }
        if self.bed_type:
            data["bed"] = self.bed_type + (f" x{self.beds}" if self.beds and self.beds > 1 else "")
        if self.rating is not None:
            data["rating"] = self.rating
        if self.stars is not None:
            data["stars"] = self.stars
        if self.provider:
            data["provider"] = self.provider
        if self.amenities:
            data["amenities"] = self.amenities[:5]
        if self.room_description:
            data["details"] = self.room_description[:110]
        return data

    def to_state(self, number: int) -> dict[str, Any]:
        """Everything needed later (the customer picks a number): kept in the session, never sent to the LLM."""
        return {**self.__dict__, "number": number}


@dataclass
class HotelSearchResult:
    city_code: str
    check_in: str
    check_out: str
    nights: int
    guests: int
    offers: list[HotelOffer]
    hotels_checked: int
    search_date: datetime


def _cancellation_label(offer: HotelOffer) -> str | None:
    if offer.refundable is False:
        return "non-refundable"
    if offer.free_cancellation_until:
        return f"free cancellation until {offer.free_cancellation_until}"
    if offer.refundable:
        return "refundable"
    return offer.cancellation_text[:80] or None
