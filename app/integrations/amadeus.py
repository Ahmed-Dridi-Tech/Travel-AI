"""Amadeus Self-Service flight search (OAuth2 client credentials; the sandbox serves realistic test data)."""

import asyncio
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from typing import Any

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

TOKEN_SAFETY_MARGIN_SECONDS = 60  # refresh a minute early (tokens live ~1799 s)
MAX_ADULTS = 9

# City -> main airport. Hardcoded for the MVP (no extra API call); keys are folded names (see fold_name).
IATA_CODES: dict[str, str] = {
    # Tunisia
    "tunis": "TUN", "djerba": "DJE", "monastir": "MIR", "sfax": "SFA", "tozeur": "TOE", "tabarka": "TBJ",
    "hammamet": "NBE", "enfidha": "NBE",
    # Europe
    "paris": "CDG", "london": "LHR", "londres": "LHR", "rome": "FCO", "madrid": "MAD", "barcelona": "BCN",
    "barcelone": "BCN", "amsterdam": "AMS", "athens": "ATH", "athenes": "ATH", "lisbon": "LIS", "lisbonne": "LIS",
    "prague": "PRG", "vienna": "VIE", "vienne": "VIE", "milan": "MXP", "brussels": "BRU", "bruxelles": "BRU",
    "berlin": "BER", "marseille": "MRS", "lyon": "LYS",
    # Middle East
    "istanbul": "IST", "dubai": "DXB", "abu dhabi": "AUH", "abou dhabi": "AUH", "doha": "DOH", "amman": "AMM",
    "beirut": "BEY", "beyrouth": "BEY",
    # Africa
    "cairo": "CAI", "le caire": "CAI", "casablanca": "CMN", "marrakech": "RAK", "dakar": "DKR", "accra": "ACC",
    # Asia
    "bangkok": "BKK", "bali": "DPS", "tokyo": "NRT", "singapore": "SIN", "singapour": "SIN",
    # Americas
    "new york": "JFK", "montreal": "YUL",
}


class AmadeusServiceError(Exception):
    """Amadeus is unreachable, refused the request, or answered with something unexpected."""


@dataclass
class FlightOffer:
    """One outbound itinerary. `price` is in `currency` (the sandbox may not honour TND)."""

    airline: str  # carrier code, e.g. "TU"
    airline_name: str  # from Amadeus' dictionaries, e.g. "TUNISAIR" (falls back to the code)
    flight_number: str  # e.g. "TU752"
    departure_time: str  # local ISO time at the departure airport
    arrival_time: str  # local ISO time at the final airport
    duration: str  # ISO 8601, e.g. "PT3H15M"
    stops: int
    price: float
    currency: str
    cabin: str = "ECONOMY"
    stops_via: list[str] = field(default_factory=list)  # IATA codes of the connection airports

    @property
    def price_tnd(self) -> float | None:
        """The price when it is quoted in dinars, else None (no silent currency assumption)."""
        return self.price if self.currency == "TND" else None

    def to_llm_dict(self) -> dict[str, Any]:
        """Compact form for the LLM prompt: only facts from the offer."""
        data: dict[str, Any] = {
            "airline": self.airline_name, "flight": self.flight_number,
            "departure": _clock(self.departure_time), "arrival": _clock(self.arrival_time, self.departure_time),
            "duration": format_duration(self.duration), "stops": self.stops,
            "price": round(self.price), "currency": self.currency, "cabin": self.cabin,
        }
        if self.stops_via:
            data["via"] = self.stops_via
        return data


@dataclass
class FlightSearchResult:
    origin: str
    destination: str
    offers: list[FlightOffer]
    search_date: datetime


def fold_name(text: str) -> str:
    """Lowercase, accent-free, hyphens as spaces: 'New-York', 'Athènes' -> 'new york', 'athenes'."""
    text = unicodedata.normalize("NFKD", text.strip().lower().removeprefix("raw:"))
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).replace("-", " ").split())


def iata_code(city_name: str) -> str | None:
    """Main airport code for a city/slug/`raw:Name`, or None when we do not know it."""
    return IATA_CODES.get(fold_name(city_name))


def format_duration(iso: str) -> str:
    """'PT3H15M' -> '3h15', 'PT45M' -> '45min', 'P1DT2H' -> '26h'. Unparseable input is returned unchanged."""
    match = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", iso or "")
    if not match or not any(match.groups()):
        return iso
    days, hours, minutes = (int(g or 0) for g in match.groups())
    hours += days * 24
    if hours and minutes:
        return f"{hours}h{minutes:02d}"
    return f"{hours}h" if hours else f"{minutes}min"


def _clock(iso: str, reference: str | None = None) -> str:
    """'2026-12-20T07:30:00' -> '07:30' (with '+1j' when it lands the next day relative to `reference`)."""
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    text = moment.strftime("%H:%M")
    if reference:
        try:
            days = (moment.date() - datetime.fromisoformat(reference).date()).days
        except ValueError:
            days = 0
        if days > 0:
            text += f" (+{days}j)"
    return text


class AmadeusService:
    """Searches flight offers. The OAuth token is cached until shortly before it expires."""

    AUTH_URL = "https://test.api.amadeus.com/v1/security/oauth2/token"
    BASE_URL = "https://test.api.amadeus.com"

    def __init__(
        self, api_key: str, api_secret: str, *, base_url: str | None = None,
        client: httpx.AsyncClient | None = None, timeout: float = 15.0,
    ) -> None:
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = (base_url or self.BASE_URL).rstrip("/")
        self.auth_url = f"{self.base_url}/v1/security/oauth2/token"
        self.client = client or httpx.AsyncClient(timeout=timeout)
        self._token: str | None = None
        self._token_expires: float = 0.0
        self._lock = asyncio.Lock()  # one token refresh at a time

    async def _get_token(self) -> str:
        async with self._lock:
            if self._token and time.monotonic() < self._token_expires:
                return self._token
            try:
                response = await self.client.post(
                    self.auth_url,
                    data={"grant_type": "client_credentials", "client_id": self.api_key, "client_secret": self.api_secret},
                )
            except httpx.HTTPError as exc:
                raise AmadeusServiceError(f"authentication network error: {type(exc).__name__}") from exc
            if response.status_code != 200:
                raise AmadeusServiceError(f"authentication refused (HTTP {response.status_code})")
            try:
                data = response.json()
                self._token = data["access_token"]
                self._token_expires = time.monotonic() + int(data["expires_in"]) - TOKEN_SAFETY_MARGIN_SECONDS
            except (ValueError, KeyError, TypeError) as exc:
                raise AmadeusServiceError("unexpected authentication response") from exc
            return self._token  # type: ignore[return-value]

    async def search_flights(
        self, origin: str, destination: str, departure_date: str, adults: int = 1, max_results: int = 3,
    ) -> FlightSearchResult:
        """One-way offers (IATA codes, ISO date). Raises AmadeusServiceError on any failure."""
        origin, destination = origin.strip().upper(), destination.strip().upper()
        if not (re.fullmatch(r"[A-Z]{3}", origin) and re.fullmatch(r"[A-Z]{3}", destination)):
            raise AmadeusServiceError("origin and destination must be 3-letter IATA codes")
        try:
            date.fromisoformat(departure_date)
        except ValueError as exc:
            raise AmadeusServiceError("departure_date must be YYYY-MM-DD") from exc
        token = await self._get_token()
        try:
            response = await self.client.get(
                f"{self.base_url}/v2/shopping/flight-offers",
                headers={"Authorization": f"Bearer {token}"},
                params={
                    "originLocationCode": origin, "destinationLocationCode": destination,
                    "departureDate": departure_date, "adults": min(max(adults, 1), MAX_ADULTS),
                    "max": min(max(max_results, 1), 10), "currencyCode": "TND",
                },
            )
        except httpx.HTTPError as exc:
            raise AmadeusServiceError(f"search network error: {type(exc).__name__}") from exc
        if response.status_code == 401:
            self._token = None  # expired early: the next call fetches a new one
        if response.status_code != 200:
            raise AmadeusServiceError(f"search refused (HTTP {response.status_code})")
        try:
            payload = response.json()
        except ValueError as exc:
            raise AmadeusServiceError("search returned invalid JSON") from exc
        return self._parse_flight_offers(payload, origin, destination)

    def _parse_flight_offers(self, data: dict[str, Any], origin: str = "", destination: str = "") -> FlightSearchResult:
        """Amadeus response -> clean dataclasses. Offers that do not have the expected shape are skipped."""
        carriers: dict[str, str] = (data.get("dictionaries") or {}).get("carriers") or {}
        offers: list[FlightOffer] = []
        for offer in data.get("data", []):
            try:
                itinerary = offer["itineraries"][0]
                segments = itinerary["segments"]
                first, last = segments[0], segments[-1]
                code = first["carrierCode"]
                price = offer["price"]
                cabin = "ECONOMY"
                try:
                    cabin = offer["travelerPricings"][0]["fareDetailsBySegment"][0]["cabin"]
                except (KeyError, IndexError, TypeError):
                    pass
                offers.append(FlightOffer(
                    airline=code, airline_name=carriers.get(code, code),
                    flight_number=f"{code}{first['number']}",
                    departure_time=first["departure"]["at"], arrival_time=last["arrival"]["at"],  # final arrival, not the stop's
                    duration=itinerary["duration"], stops=len(segments) - 1,
                    price=float(price.get("grandTotal") or price["total"]), currency=price.get("currency", ""),
                    cabin=cabin, stops_via=[s["arrival"]["iataCode"] for s in segments[:-1] if "iataCode" in s["arrival"]],
                ))
            except (KeyError, IndexError, TypeError, ValueError):
                logger.warning("Skipping an Amadeus offer with an unexpected shape")
        meta = data.get("meta") or {}
        return FlightSearchResult(
            origin=meta.get("originLocationCode") or origin, destination=meta.get("destinationLocationCode") or destination,
            offers=offers, search_date=datetime.now(),
        )

    async def get_iata_code(self, city_name: str) -> str | None:
        """Airport code for a city (hardcoded table: no API call)."""
        return iata_code(city_name)

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        await self.client.aclose()


@lru_cache(maxsize=1)
def get_amadeus_service() -> AmadeusService | None:
    """Shared service, or None when AMADEUS_API_KEY / AMADEUS_API_SECRET are not configured."""
    settings = get_settings()
    if not (settings.amadeus_api_key and settings.amadeus_api_secret):
        return None
    return AmadeusService(settings.amadeus_api_key, settings.amadeus_api_secret)
