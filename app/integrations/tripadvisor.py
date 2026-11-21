"""Hotel search with the TripAdvisor Scraper API (RapidAPI, host tripadvisor-scraper.p.rapidapi.com).

Flow (3 endpoints):
  1. GET /hotels/search  ?query=<city>                         -> the city's TripAdvisor geo id
  2. GET /hotels/list    ?query=<geo id>&check_in_date&check_out_date&adults&rooms&currency&page
                                                               -> hotels with the price a booking partner quotes for THAT stay
  3. GET /hotels/detail  ?query=<hotel id>                     -> amenities, rating, contacts (no dates: the price shown there is
                                                                  for default dates, so it is never used)

What this source does and does not give (verified against the live API):
  * `rate` is the NIGHTLY price before taxes; `fees` are the nightly taxes and fees. The stay total is (rate + fees) x nights: an
    estimate, since TripAdvisor lists what a partner (Booking.com, Expedia...) shows, and the final price is confirmed at booking.
  * No room type, bed type or cancellation policy: they stay empty and the assistant says "not specified".
  * Breakfast is only known from the amenities list, and is `included` only when the hotel says free/included breakfast.
"""

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import lru_cache
from typing import Any
from urllib.parse import parse_qsl, urlparse

import httpx

from app.core.config import get_settings
from app.integrations.hotel_models import HotelOffer, HotelSearchResult

logger = logging.getLogger(__name__)

DEFAULT_HOST = "tripadvisor-scraper.p.rapidapi.com"
PRICE_BASIS = (
    "estimated total for the whole stay and party, taxes and fees included (nightly rate + taxes and fees, as listed by a booking "
    "partner on TripAdvisor); prices are indicative and confirmed at booking"
)
MAX_STAY_NIGHTS = 30
MAX_GUESTS = 9
MIN_RATING = 3.5  # below this a hotel is shown only when nothing better is priced
MIN_REVIEWS = 10  # "5.0 from 2 reviews" is not a recommendation
LIST_PAGES = 2  # 30 hotels per page; one page usually has enough priced ones, a second is fetched when it does not
LIST_TTL_SECONDS = 600  # the same search twice within 10 minutes costs one request (the plan has a monthly quota)
DETAIL_TTL_SECONDS = 86_400
QUOTA_WARNING = 50  # log when this few requests remain
_PLACE_TYPES_NOT_A_PLACE = frozenset({"HOTEL", "RESTAURANT", "ATTRACTION", "AIRPORT", "VACATION_RENTAL"})


class TripAdvisorError(Exception):
    """TripAdvisor (RapidAPI) is unreachable, refused the request, or answered with something unexpected.
    `status` is the HTTP status when it answered (429 = monthly quota used up)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Place:
    geo_id: str
    name: str


@dataclass
class HotelDetails:
    """What /hotels/detail adds to a hotel."""

    amenities: list[str] = field(default_factory=list)  # short labels, most useful first
    breakfast_included: bool | None = None  # True only when the hotel says free / included breakfast
    room_types: list[str] = field(default_factory=list)  # the hotel's room categories (not this offer's room)
    rating: float | None = None
    review_count: int | None = None
    stars: float | None = None
    address: str | None = None
    website: str | None = None
    phone: str | None = None
    link: str | None = None


# ------------------------------------------------------------------ parsing
def _link_params(link: str | None) -> dict[str, str]:
    return dict(parse_qsl(urlparse(link or "").query))


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _stay_of(params: dict[str, str]) -> tuple[date, date] | None:
    """The check-in / check-out a booking link was priced for."""
    try:
        return (
            date(int(params["inYear"]), int(params["inMonth"]), int(params["inDay"])),
            date(int(params["outYear"]), int(params["outMonth"]), int(params["outDay"])),
        )
    except (KeyError, ValueError):
        return None


def parse_list_item(item: dict[str, Any], check_in: date, check_out: date, guests: int, currency: str, geo_id: str) -> HotelOffer | None:
    """One hotel of /hotels/list -> HotelOffer, or None when it has no usable price FOR THIS STAY.

    A listing whose booking link was priced for other dates (the API falls back to default dates when it has no quote) or that is
    not available is skipped: showing it would quote a price for a different stay."""
    offers = item.get("booking_offers")
    offer = offers.get("offer") if isinstance(offers, dict) else None
    link = (offer or {}).get("booking_link")
    params = _link_params(link)
    if not offer or _stay_of(params) != (check_in, check_out):
        return None
    if params.get("hac") not in (None, "AVAILABLE"):
        return None
    rate = _float(params.get("rate") or params.get("priceShown"))
    if rate <= 0:
        return None
    fees = _float(params.get("fees")) or _float(params.get("taxesRate")) + _float(params.get("feesRate"))
    nights = (check_out - check_in).days
    per_night = round(rate + fees, 2)  # what a night really costs: nightly rate plus nightly taxes and fees
    stars = item.get("hotel_class")
    address = item.get("address") or (item.get("detailed_address") or {}).get("address")
    reviews = item.get("reviews")
    return HotelOffer(
        hotel_id=str(item["tripadvisor_entity_id"]), hotel_name=str(item["name"]), offer_id=str(item["tripadvisor_entity_id"]),
        city_code=geo_id, check_in=check_in.isoformat(), check_out=check_out.isoformat(), nights=nights,
        guests=int(params.get("adults") or guests), total_price=round(per_night * nights, 2), price_per_night=per_night,
        currency=params.get("cur") or currency, room_type="", bed_type="", beds=None, room_description="",  # stars, rating and address have their own fields
        board_type=None, breakfast_included=None, refundable=None, free_cancellation_until=None, cancellation_text="", payment_type=None,
        provider=offer.get("provider_name"), rating=item.get("rating"), review_count=reviews if isinstance(reviews, int) else None,
        stars=float(stars) if stars else None, hotel_link=item.get("link"), address=address, website=item.get("website"),
        phone=item.get("phone"),
    )


# (label shown to the customer, pattern over the hotel's own amenity wording): a translation table, not hotel data
_AMENITY_LABELS: list[tuple[str, re.Pattern[str]]] = [
    ("free wifi", re.compile(r"^free (wi-?fi|internet)|free wi-?fi", re.IGNORECASE)),
    ("wifi", re.compile(r"^wi-?fi$|^paid wi-?fi$|^internet$", re.IGNORECASE)),
    ("swimming pool", re.compile(r"pool", re.IGNORECASE)),
    ("free parking", re.compile(r"free (private )?parking|parking.*free", re.IGNORECASE)),
    ("parking", re.compile(r"parking", re.IGNORECASE)),
    ("air conditioning", re.compile(r"air conditioning", re.IGNORECASE)),
    ("restaurant", re.compile(r"^restaurant$", re.IGNORECASE)),
    ("bar", re.compile(r"^bar\b", re.IGNORECASE)),
    ("fitness center", re.compile(r"fitness center|gym", re.IGNORECASE)),
    ("spa", re.compile(r"^spa$|spa and wellness", re.IGNORECASE)),
    ("beach access", re.compile(r"beach", re.IGNORECASE)),
    ("airport shuttle", re.compile(r"airport (transportation|shuttle)", re.IGNORECASE)),
    ("room service", re.compile(r"room service", re.IGNORECASE)),
    ("24-hour front desk", re.compile(r"24-hour front desk", re.IGNORECASE)),
    ("family friendly", re.compile(r"family|kids|children", re.IGNORECASE)),
    ("pets allowed", re.compile(r"pets? allowed", re.IGNORECASE)),
]
_FREE_BREAKFAST = re.compile(r"free breakfast|breakfast included|complimentary breakfast|breakfast is included", re.IGNORECASE)


def parse_details(data: dict[str, Any]) -> HotelDetails:
    """/hotels/detail -> HotelDetails. Only wording the hotel itself uses is mapped to labels; nothing is added."""
    groups = data.get("amenities") or {}
    flat = [str(a) for values in groups.values() if isinstance(values, list) for a in values]
    breakfast_lines = [a for a in flat if "breakfast" in a.lower()]
    labels: list[str] = []
    if any(_FREE_BREAKFAST.search(a) for a in breakfast_lines):
        labels.append("free breakfast")
    elif breakfast_lines:
        labels.append("breakfast available")  # offered, but whether it is in the rate is not stated
    for label, pattern in _AMENITY_LABELS:
        if label not in labels and any(pattern.search(a) for a in flat) and not (label == "wifi" and "free wifi" in labels):
            labels.append(label)
    return HotelDetails(
        amenities=labels[:8], breakfast_included=True if any(_FREE_BREAKFAST.search(a) for a in breakfast_lines) else None,
        room_types=[str(r) for r in (groups.get("room_types") or [])][:3], rating=data.get("rating"),
        review_count=data.get("reviews") if isinstance(data.get("reviews"), int) else None, stars=data.get("hotel_class"),
        address=data.get("address"), website=data.get("website"), phone=data.get("phone"), link=data.get("link"),
    )


def apply_details(offer: HotelOffer, details: HotelDetails) -> HotelOffer:
    """The offer completed with the hotel's own details (amenities, breakfast, contacts); never overwrites a known fact with an empty one."""
    description = offer.room_description  # the hotel's room categories are not this offer's room: not shown as such
    return replace(
        offer, amenities=details.amenities or offer.amenities, breakfast_included=details.breakfast_included if details.breakfast_included is not None else offer.breakfast_included,
        room_description=description, rating=details.rating if details.rating is not None else offer.rating,
        review_count=details.review_count or offer.review_count, stars=details.stars or offer.stars, address=details.address or offer.address,
        website=details.website or offer.website, phone=details.phone or offer.phone, hotel_link=details.link or offer.hotel_link,
    )


# ------------------------------------------------------------------ the service
class TripAdvisorService:
    """Searches hotels. Results are cached in memory (RapidAPI plans have a monthly request quota)."""

    price_basis = PRICE_BASIS

    def __init__(
        self, api_key: str, *, host: str = DEFAULT_HOST, client: httpx.AsyncClient | None = None, timeout: float = 30.0, detail_lookups: int = 3,
    ) -> None:
        self.host = host
        self.base_url = f"https://{host}"
        self._headers = {"x-rapidapi-host": host, "x-rapidapi-key": api_key}
        self.client = client or httpx.AsyncClient(timeout=timeout)
        self.detail_lookups = max(detail_lookups, 0)  # top offers completed with /hotels/detail (1 request each)
        self._places: dict[str, Place] = {}
        self._lists: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
        self._details: dict[str, tuple[float, HotelDetails]] = {}

    async def _get(self, path: str, params: dict[str, Any], what: str) -> dict[str, Any]:
        """GET with the same error contract as the other integrations: everything becomes TripAdvisorError (no key in messages)."""
        try:
            response = await self.client.get(f"{self.base_url}{path}", headers=self._headers, params=params)
        except httpx.HTTPError as exc:
            raise TripAdvisorError(f"{what} network error: {type(exc).__name__}") from exc
        remaining = response.headers.get("x-ratelimit-requests-remaining")
        if remaining and remaining.isdigit() and int(remaining) < QUOTA_WARNING:
            logger.warning("TripAdvisor (RapidAPI) quota almost used up: %s requests left", remaining)
        if response.status_code != 200:
            raise TripAdvisorError(f"{what} refused (HTTP {response.status_code})", response.status_code)
        try:
            payload = response.json()
        except ValueError as exc:
            raise TripAdvisorError(f"{what} returned invalid JSON") from exc
        return payload if isinstance(payload, dict) else {}

    async def resolve_place(self, city: str) -> Place | None:
        """The TripAdvisor place for a city name (step 1: /hotels/search). The first result that is a place, not a hotel."""
        key = " ".join(city.lower().split())
        if not key:
            return None
        if key in self._places:
            return self._places[key]
        data = await self._get("/hotels/search", {"query": key}, "city search")
        for result in data.get("results", []):
            if result.get("place_type") not in _PLACE_TYPES_NOT_A_PLACE and re.search(r"/Hotels-g\d+-", result.get("link") or ""):
                place = Place(str(result["tripadvisor_entity_id"]), str(result.get("name") or city))
                self._places[key] = place
                return place
        return None

    async def _list(self, geo_id: str, check_in: str, check_out: str, guests: int, currency: str, page: int) -> dict[str, Any]:
        """One page of hotels priced for the stay (step 2: /hotels/list), cached for LIST_TTL_SECONDS."""
        key = (geo_id, check_in, check_out, guests, currency, page)
        cached = self._lists.get(key)
        if cached and time.monotonic() - cached[0] < LIST_TTL_SECONDS:
            return cached[1]
        data = await self._get(
            "/hotels/list",
            {"query": geo_id, "check_in_date": check_in, "check_out_date": check_out, "adults": guests, "rooms": 1, "currency": currency, "page": page},
            "hotel list",
        )
        self._lists[key] = (time.monotonic(), data)
        return data

    async def hotel_details(self, hotel_id: str) -> HotelDetails:
        """Amenities, rating and contacts of one hotel (step 3: /hotels/detail), cached for a day."""
        cached = self._details.get(hotel_id)
        if cached and time.monotonic() - cached[0] < DETAIL_TTL_SECONDS:
            return cached[1]
        details = parse_details(await self._get("/hotels/detail", {"query": hotel_id}, "hotel detail"))
        self._details[hotel_id] = (time.monotonic(), details)
        return details

    async def describe_offer(self, offer: dict[str, Any]) -> dict[str, Any]:
        """The chosen offer (as kept in the session) completed with the hotel's details. Raises TripAdvisorError."""
        details = await self.hotel_details(str(offer["hotel_id"]))
        base = HotelOffer(**{k: v for k, v in offer.items() if k in HotelOffer.__dataclass_fields__})  # drops "number" and "city"
        return {**apply_details(base, details).to_state(offer.get("number", 0)), "city": offer.get("city")}

    async def search_hotels(
        self, city: str, check_in: str, check_out: str, adults: int = 1, max_results: int = 5, currency: str = "TND",
    ) -> HotelSearchResult:
        """Priced hotels in `city` for the stay, best value first. Raises TripAdvisorError on any failure."""
        try:
            start, end = date.fromisoformat(str(check_in)), date.fromisoformat(str(check_out))
        except ValueError as exc:
            raise TripAdvisorError("check_in and check_out must be YYYY-MM-DD") from exc
        if not 1 <= (end - start).days <= MAX_STAY_NIGHTS:
            raise TripAdvisorError(f"a stay is between 1 and {MAX_STAY_NIGHTS} nights")
        guests = min(max(adults, 1), MAX_GUESTS)
        place = await self.resolve_place(city)
        if place is None:
            raise TripAdvisorError("unknown city")

        priced: list[HotelOffer] = []
        checked = 0
        for page in range(1, LIST_PAGES + 1):
            data = await self._list(place.geo_id, start.isoformat(), end.isoformat(), guests, currency, page)
            results = [r for r in data.get("results", []) if isinstance(r, dict)]
            checked += len(results)
            seen = {o.hotel_id for o in priced}  # the same hotel can be listed on two pages
            for offer in (self._parse(r, start, end, guests, currency, place) for r in results):
                if offer and offer.hotel_id not in seen:
                    seen.add(offer.hotel_id)
                    priced.append(offer)
            if sum(1 for o in priced if _good(o)) >= max_results or page >= int(data.get("total_pages") or 1):
                break
        pool = [o for o in priced if _good(o)] or priced  # low-rated hotels only when nothing better is priced
        pool.sort(key=lambda o: o.total_price)
        offers = pool[: max(max_results, 1)]
        offers = await self._complete(offers)
        return HotelSearchResult(
            city_code=place.geo_id, check_in=start.isoformat(), check_out=end.isoformat(), nights=(end - start).days, guests=guests,
            offers=offers, hotels_checked=checked, search_date=datetime.now(),
        )

    @staticmethod
    def _parse(item: dict[str, Any], start: date, end: date, guests: int, currency: str, place: Place) -> HotelOffer | None:
        try:
            return parse_list_item(item, start, end, guests, currency, place.geo_id)
        except (KeyError, TypeError, ValueError):
            logger.warning("Skipping a TripAdvisor hotel with an unexpected shape")
            return None

    async def _complete(self, offers: list[HotelOffer]) -> list[HotelOffer]:
        """Add amenities / breakfast to the first offers. A failed lookup just leaves that offer as it is."""
        head, tail = offers[: self.detail_lookups], offers[self.detail_lookups :]
        results = await asyncio.gather(*(self.hotel_details(o.hotel_id) for o in head), return_exceptions=True)
        completed = [apply_details(o, r) if isinstance(r, HotelDetails) else o for o, r in zip(head, results)]
        return completed + tail

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        await self.client.aclose()


def _good(offer: HotelOffer) -> bool:
    """Reasonably rated by enough guests (an unrated hotel is not penalised: some sources have no rating)."""
    return offer.rating is None or (offer.rating >= MIN_RATING and (offer.review_count or 0) >= MIN_REVIEWS)


@lru_cache(maxsize=1)
def get_tripadvisor_service() -> TripAdvisorService | None:
    """Shared service, or None when RAPIDAPI_KEY is not configured (placeholders like "your-key" count as not configured)."""
    settings = get_settings()
    key = (settings.rapidapi_key or "").strip()
    if not key or key.lower().startswith(("your-", "change-me")):
        return None
    return TripAdvisorService(key, host=settings.tripadvisor_host, detail_lookups=settings.tripadvisor_detail_lookups)
