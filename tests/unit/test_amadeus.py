"""Amadeus flight search: parsing, OAuth token caching and error handling against a mocked API."""

from datetime import date, timedelta
from typing import Any

import httpx
import pytest

from app.core.config import get_settings
from app.integrations import amadeus
from app.integrations.amadeus import (
    AmadeusService,
    AmadeusServiceError,
    FlightOffer,
    FlightSearchResult,
    format_duration,
    iata_code,
)


def _segment(code: str, number: str, dep_iata: str, dep: str, arr_iata: str, arr: str) -> dict[str, Any]:
    return {"carrierCode": code, "number": number, "departure": {"iataCode": dep_iata, "at": dep}, "arrival": {"iataCode": arr_iata, "at": arr}}


def _offer(segments: list[dict[str, Any]], duration: str, total: str, cabin: str = "ECONOMY") -> dict[str, Any]:
    return {
        "itineraries": [{"duration": duration, "segments": segments}],
        "price": {"currency": "TND", "total": total, "grandTotal": total},
        "travelerPricings": [{"fareDetailsBySegment": [{"cabin": cabin}]}],
    }


RESPONSE: dict[str, Any] = {
    "meta": {"count": 3},
    "dictionaries": {"carriers": {"TU": "TUNISAIR", "AF": "AIR FRANCE", "TK": "TURKISH AIRLINES"}},
    "data": [
        _offer([_segment("TU", "752", "TUN", "2026-12-20T07:30:00", "CDG", "2026-12-20T10:45:00")], "PT3H15M", "850.00"),
        _offer([
            _segment("AF", "1234", "TUN", "2026-12-20T14:00:00", "FCO", "2026-12-20T15:40:00"),
            _segment("AF", "1235", "FCO", "2026-12-20T17:30:00", "CDG", "2026-12-20T19:20:00"),
        ], "PT6H20M", "720.50", "PREMIUM_ECONOMY"),
        _offer([
            _segment("TK", "456", "TUN", "2026-12-20T06:00:00", "IST", "2026-12-20T10:10:00"),
            _segment("TK", "457", "IST", "2026-12-20T12:00:00", "CDG", "2026-12-21T00:30:00"),
        ], "PT11H30M", "650"),
    ],
}


def service(handler: Any = None) -> AmadeusService:
    transport = httpx.MockTransport(handler or (lambda request: httpx.Response(404)))
    return AmadeusService("key", "secret", client=httpx.AsyncClient(transport=transport))


def test_iata_code_tunis() -> None:
    assert iata_code("tunis") == "TUN"


@pytest.mark.parametrize(
    ("city", "code"),
    [("PARIS", "CDG"), ("Paris", "CDG"), ("raw:Londres", "LHR"), ("New-York", "JFK"), ("new york", "JFK"),
     ("Athènes", "ATH"), ("Abou Dhabi", "AUH"), ("raw:Le Caire", "CAI"), ("djerba", "DJE"), ("  Bali ", "DPS")],
)
def test_iata_code_case_accent_and_prefix_insensitive(city: str, code: str) -> None:
    assert iata_code(city) == code


def test_iata_code_unknown_place() -> None:
    assert iata_code("Oslo") is None and iata_code("") is None


async def test_get_iata_code_method_matches_the_function() -> None:
    assert await service().get_iata_code("PARIS") == "CDG"


@pytest.mark.parametrize(
    ("iso", "text"),
    [("PT3H15M", "3h15"), ("PT3H", "3h"), ("PT45M", "45min"), ("PT11H05M", "11h05"), ("P1DT2H", "26h"), ("garbage", "garbage"), ("", "")],
)
def test_duration_format(iso: str, text: str) -> None:
    assert format_duration(iso) == text


def test_parse_flight_offers() -> None:
    result = service()._parse_flight_offers(RESPONSE, "TUN", "CDG")
    assert isinstance(result, FlightSearchResult) and (result.origin, result.destination) == ("TUN", "CDG")
    assert len(result.offers) == 3 and all(isinstance(o, FlightOffer) for o in result.offers)

    direct, one_stop, via_istanbul = result.offers
    assert (direct.airline, direct.airline_name, direct.flight_number) == ("TU", "TUNISAIR", "TU752")
    assert (direct.departure_time, direct.arrival_time, direct.duration) == ("2026-12-20T07:30:00", "2026-12-20T10:45:00", "PT3H15M")
    assert (direct.stops, direct.stops_via, direct.price, direct.currency, direct.cabin) == (0, [], 850.0, "TND", "ECONOMY")
    assert direct.price_tnd == 850.0
    assert (one_stop.flight_number, one_stop.stops, one_stop.stops_via, one_stop.cabin) == ("AF1234", 1, ["FCO"], "PREMIUM_ECONOMY")
    assert one_stop.arrival_time == "2026-12-20T19:20:00"  # the final arrival, not the connection's
    assert (via_istanbul.airline_name, via_istanbul.stops_via, via_istanbul.price) == ("TURKISH AIRLINES", ["IST"], 650.0)


def test_offers_are_presented_compactly_for_the_llm() -> None:
    direct, one_stop, via_istanbul = service()._parse_flight_offers(RESPONSE).offers
    assert direct.to_llm_dict() == {
        "airline": "TUNISAIR", "flight": "TU752", "departure": "07:30", "arrival": "10:45", "duration": "3h15",
        "stops": 0, "price": 850, "currency": "TND", "cabin": "ECONOMY",
    }
    assert one_stop.to_llm_dict()["via"] == ["FCO"] and one_stop.to_llm_dict()["price"] == 720  # whole dinars
    assert via_istanbul.to_llm_dict()["arrival"] == "00:30 (+1j)"  # lands the next day


def test_price_is_never_labelled_dinars_when_it_is_not() -> None:
    eur = FlightOffer("AF", "AIR FRANCE", "AF1", "2026-12-20T10:00:00", "2026-12-20T13:00:00", "PT3H", 0, 200.0, "EUR")
    assert eur.price_tnd is None and eur.to_llm_dict()["currency"] == "EUR"


def test_parse_skips_malformed_offers_and_survives_empty_data() -> None:
    broken = {"data": [{"itineraries": []}, RESPONSE["data"][0]], "dictionaries": {}}
    result = service()._parse_flight_offers(broken)
    assert [o.flight_number for o in result.offers] == ["TU752"] and result.offers[0].airline_name == "TU"  # code when no name
    assert service()._parse_flight_offers({}).offers == []


async def test_search_flights_sends_the_expected_request_and_caches_the_token() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": "tok-123", "expires_in": 1799})
        return httpx.Response(200, json=RESPONSE)

    svc = service(handler)
    first = await svc.search_flights("tun", "cdg", "2026-12-20", adults=2)
    await svc.search_flights("TUN", "CDG", "2026-12-21")
    assert len(first.offers) == 3
    auth = [r for r in seen if r.url.path.endswith("/oauth2/token")]
    searches = [r for r in seen if r.url.path.endswith("/v2/shopping/flight-offers")]
    assert len(auth) == 1 and len(searches) == 2  # one token for both searches
    assert b"client_id=key" in auth[0].content and b"grant_type=client_credentials" in auth[0].content
    assert searches[0].headers["authorization"] == "Bearer tok-123"
    params = dict(searches[0].url.params)
    assert params == {
        "originLocationCode": "TUN", "destinationLocationCode": "CDG", "departureDate": "2026-12-20",
        "adults": "2", "max": "3", "currencyCode": "TND",
    }


async def test_expired_token_is_refreshed() -> None:
    tokens = iter(["tok-1", "tok-2"])
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(200, json={"access_token": next(tokens), "expires_in": 1799})
        seen.append(request.headers["authorization"])
        return httpx.Response(200, json=RESPONSE)

    svc = service(handler)
    await svc.search_flights("TUN", "CDG", "2026-12-20")
    svc._token_expires = 0.0  # pretend the token ran out
    await svc.search_flights("TUN", "CDG", "2026-12-20")
    assert seen == ["Bearer tok-1", "Bearer tok-2"]


@pytest.mark.parametrize(
    ("auth_status", "search_status"),
    [(401, 200), (500, 200), (200, 400), (200, 429), (200, 500)],
)
async def test_http_failures_become_amadeus_errors(auth_status: int, search_status: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/oauth2/token"):
            return httpx.Response(auth_status, json={"access_token": "t", "expires_in": 1799})
        return httpx.Response(search_status, json={"errors": [{"detail": "secret details"}]})

    with pytest.raises(AmadeusServiceError) as error:
        await service(handler).search_flights("TUN", "CDG", "2026-12-20")
    assert "secret" not in str(error.value)  # neither credentials nor provider details leak into the message


async def test_network_error_becomes_amadeus_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    with pytest.raises(AmadeusServiceError):
        await service(handler).search_flights("TUN", "CDG", "2026-12-20")


@pytest.mark.parametrize(("origin", "destination", "day"), [("TUNIS", "CDG", "2026-12-20"), ("TUN", "C1G", "2026-12-20"), ("TUN", "CDG", "20/12/2026")])
async def test_invalid_input_is_rejected_before_any_request(origin: str, destination: str, day: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    with pytest.raises(AmadeusServiceError):
        await service(handler).search_flights(origin, destination, day)


def test_service_is_none_without_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoKeys:
        amadeus_api_key, amadeus_api_secret = None, None

    monkeypatch.setattr(amadeus, "get_settings", lambda: NoKeys())
    amadeus.get_amadeus_service.cache_clear()
    assert amadeus.get_amadeus_service() is None
    NoKeys.amadeus_api_key = "k"  # one of the two is not enough
    amadeus.get_amadeus_service.cache_clear()
    assert amadeus.get_amadeus_service() is None
    amadeus.get_amadeus_service.cache_clear()


@pytest.mark.live_amadeus
@pytest.mark.skipif(not get_settings().amadeus_api_key, reason="AMADEUS_API_KEY / AMADEUS_API_SECRET not set")
async def test_live_sandbox_search() -> None:
    live = amadeus.get_amadeus_service()
    assert live is not None
    try:
        result = await live.search_flights("TUN", "CDG", (date.today() + timedelta(days=45)).isoformat(), adults=1)
    finally:
        await live.close()
    assert isinstance(result, FlightSearchResult) and result.destination == "CDG"
    assert all(o.price > 0 and o.currency for o in result.offers)
