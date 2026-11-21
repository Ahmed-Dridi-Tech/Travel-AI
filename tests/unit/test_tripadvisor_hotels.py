"""TripAdvisor hotel search (RapidAPI): city search -> priced list -> details. Mocked API shaped like the real responses."""

import logging
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest

from app.core.config import get_settings
from app.integrations import tripadvisor
from app.integrations.hotel_models import HotelOffer, HotelSearchResult
from app.integrations.tripadvisor import (
    HotelDetails,
    TripAdvisorError,
    TripAdvisorService,
    apply_details,
    get_tripadvisor_service,
    parse_details,
    parse_list_item,
)

CHECK_IN, CHECK_OUT = date(2026, 12, 20), date(2026, 12, 27)  # 7 nights


def booking_link(rate: float, fees: float = 0, stay: tuple[date, date] = (CHECK_IN, CHECK_OUT), adults: int = 2, cur: str = "TND", hac: str = "AVAILABLE") -> str:
    a, b = stay
    return "https://www.tripadvisor.com/Commerce?" + urlencode({
        "p": "BookingCom", "priceShown": f"{rate:.2f}", "hac": hac, "rate": f"{rate:.2f}", "taxesRate": f"{fees:.2f}", "feesRate": "0.00", "fees": f"{fees:.2f}",
        "cur": cur, "adults": adults, "inDay": a.day, "outDay": b.day, "rooms": 1, "inMonth": a.month, "inYear": a.year,
        "outMonth": b.month, "outYear": b.year, "def_d": "false",
    })


def list_item(hotel_id: int, name: str, rate: float | None = 100.0, fees: float = 20.0, rating: float | None = 4.4, reviews: int | None = 640, stars: float | None = 3,
              provider: str = "Booking.com", **link_args: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "tripadvisor_entity_id": hotel_id, "name": name, "link": f"https://www.tripadvisor.com/Hotel_Review-g187147-d{hotel_id}-Reviews-X.html",
        "rating": rating, "reviews": reviews, "hotel_class": stars, "address": "37 Avenue Marceau, 75116 Paris France", "phone": "+33 1 47 20 43 37",
        "website": None, "price": rate, "booking_offers": None,
    }
    if rate is not None:
        item["booking_offers"] = {"lowest_price": rate, "offer_count": 11, "available_offer_count": 11,
                                  "offer": {"offer_id": 1, "provider_name": provider, "booking_link": booking_link(rate, fees, **link_args)}}
    return item


def detail_json(breakfast: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "tripadvisor_entity_id": 1, "name": "X", "rating": 4.5, "reviews": 3137, "hotel_class": 3.0, "address": "10 Rue Test, Paris", "phone": "+33 1 00",
        "website": "https://hotel.example", "link": "https://www.tripadvisor.com/Hotel_Review-g1-d1.html",
        "amenities": {
            "internet": ["Free internet", "Wifi"], "food_drink": breakfast if breakfast is not None else ["Bar / lounge", "Breakfast available"],
            "parking": ["Paid private parking on-site"], "room_types": ["Suites", "Non-smoking rooms"], "room_features": ["Air conditioning", "Safe"],
        },
        **extra,
    }


class FakeRapid:
    """Routes the three endpoints like the real API and records every request."""

    def __init__(self, pages: list[list[dict[str, Any]]] | None = None, places: list[dict[str, Any]] | None = None, details: Any = None, list_error: int | None = None) -> None:
        self.requests: list[httpx.Request] = []
        self.pages = pages if pages is not None else [[list_item(1, "Hotel A", 100), list_item(2, "Hotel B", 80), list_item(3, "Hotel C", 120)]]
        self.places = places if places is not None else [
            {"tripadvisor_entity_id": 187147, "name": "Paris", "place_type": "MUNICIPALITY", "link": "https://www.tripadvisor.com/Hotels-g187147-Paris_Ile_de_France-Hotels.html"},
            {"tripadvisor_entity_id": 9, "name": "Paris Hotel", "place_type": "HOTEL", "link": "https://www.tripadvisor.com/Hotel_Review-g1-d9-Reviews-X.html"},
        ]
        self.details, self.list_error = details, list_error

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/hotels/search":
            return httpx.Response(200, json={"count": len(self.places), "results": self.places})
        if path == "/hotels/list":
            if self.list_error:
                return httpx.Response(self.list_error, json={"message": "nope", "key": "secret-key-value"})
            page = int(request.url.params.get("page", 1))
            results = self.pages[page - 1] if page <= len(self.pages) else []
            return httpx.Response(200, json={"count": 99, "per_page": 30, "current_page": page, "total_pages": len(self.pages), "results": results})
        if path == "/hotels/detail":
            if callable(self.details):
                return self.details(request)
            return httpx.Response(200, json=self.details or detail_json())
        return httpx.Response(404)


def service(fake: FakeRapid, **kwargs: Any) -> TripAdvisorService:
    return TripAdvisorService("rapid-key-123", client=httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)), **kwargs)


# ------------------------------------------------------------------ parsing a list entry
def test_the_stay_total_is_nightly_rate_plus_nightly_taxes_times_nights() -> None:
    offer = parse_list_item(list_item(233512, "Hotel Marceau", rate=100, fees=20), CHECK_IN, CHECK_OUT, 2, "TND", "187147")
    assert isinstance(offer, HotelOffer)
    assert (offer.hotel_id, offer.hotel_name, offer.offer_id, offer.city_code) == ("233512", "Hotel Marceau", "233512", "187147")
    assert (offer.check_in, offer.check_out, offer.nights, offer.guests) == ("2026-12-20", "2026-12-27", 7, 2)
    assert (offer.price_per_night, offer.total_price, offer.currency) == (120.0, 840.0, "TND")  # (100 + 20) x 7: taxes and fees included
    assert (offer.provider, offer.rating, offer.review_count, offer.stars) == ("Booking.com", 4.4, 640, 3.0)
    assert offer.hotel_link and offer.phone == "+33 1 47 20 43 37" and offer.address.startswith("37 Avenue Marceau")
    assert offer.room_description == "" and offer.stars == 3.0  # stars, rating and address have their own fields: the model is not given an address to recite


def test_what_the_source_does_not_provide_stays_empty_never_guessed() -> None:
    offer = parse_list_item(list_item(1, "H"), CHECK_IN, CHECK_OUT, 2, "TND", "g")
    assert offer is not None
    assert (offer.room_type, offer.bed_type, offer.beds) == ("", "", None)
    assert (offer.breakfast_included, offer.board_type, offer.refundable, offer.free_cancellation_until, offer.cancellation_text) == (None, None, None, None, "")
    data = offer.to_llm_dict(1)
    assert data["breakfast"] is None and data["cancellation"] is None and data["room"] == "" and "bed" not in data  # the LLM says "not specified"


def test_the_orchestrator_format_is_unchanged() -> None:
    offer = parse_list_item(list_item(7, "Hotel Le Marais", rate=100, fees=20), CHECK_IN, CHECK_OUT, 2, "TND", "g")
    assert offer is not None
    assert offer.to_llm_dict(1) == {
        "n": 1, "hotel": "Hotel Le Marais", "price_night": 120, "total": 840, "currency": "TND", "room": "", "breakfast": None, "cancellation": None,
        "rating": 4.4, "stars": 3.0, "provider": "Booking.com",
    }
    state = offer.to_state(1)
    assert state["offer_id"] == "7" and state["hotel_id"] == "7" and state["number"] == 1 and state["total_price"] == 840.0 and state["currency"] == "TND"
    assert "7" not in str(offer.to_llm_dict(1).get("hotel_id"))  # ids stay in the session


@pytest.mark.parametrize(
    "item",
    [
        list_item(1, "Other dates", stay=(date(2026, 12, 1), date(2026, 12, 2))),  # the API falls back to default dates when it has no quote
        list_item(2, "Unpriced", rate=None),  # no booking offer at all
        list_item(3, "Sold out", hac="SOLD_OUT"),
        list_item(4, "Zero", rate=0.0),
        {**list_item(5, "No link"), "booking_offers": {"offer": {"provider_name": "X"}}},
        {**list_item(6, "Offers not a dict"), "booking_offers": 12},
    ],
)
def test_a_hotel_without_a_price_for_this_exact_stay_is_skipped(item: dict[str, Any]) -> None:
    assert parse_list_item(item, CHECK_IN, CHECK_OUT, 2, "TND", "g") is None


def test_missing_fees_fall_back_to_taxes_plus_fees_rate_or_zero() -> None:
    item = list_item(1, "H", rate=100, fees=0)
    item["booking_offers"]["offer"]["booking_link"] = booking_link(100, 0).replace("fees=0.00", "fees=&x=1") + "&taxesRate=15.00&feesRate=5.00"
    assert parse_list_item(item, CHECK_IN, CHECK_OUT, 2, "TND", "g").price_per_night == 120.0  # type: ignore[union-attr]
    assert parse_list_item(list_item(2, "H", rate=100, fees=0), CHECK_IN, CHECK_OUT, 2, "TND", "g").price_per_night == 100.0  # type: ignore[union-attr]


def test_the_currency_and_guests_come_from_the_priced_link() -> None:
    offer = parse_list_item(list_item(1, "H", cur="EUR", adults=3), CHECK_IN, CHECK_OUT, 2, "TND", "g")
    assert offer is not None and offer.currency == "EUR" and offer.guests == 3


def test_a_malformed_item_raises_for_the_caller_to_skip() -> None:
    with pytest.raises(KeyError):
        parse_list_item({"booking_offers": list_item(1, "H")["booking_offers"]}, CHECK_IN, CHECK_OUT, 2, "TND", "g")


# ------------------------------------------------------------------ parsing the details
def test_amenities_become_short_labels_most_useful_first() -> None:
    details = parse_details(detail_json())
    assert details.amenities[:3] == ["breakfast available", "free wifi", "parking"] and "air conditioning" in details.amenities and "wifi" not in details.amenities
    assert details.breakfast_included is None  # offered, but nothing says it is in the rate
    assert (details.room_types, details.rating, details.review_count, details.stars) == (["Suites", "Non-smoking rooms"], 4.5, 3137, 3.0)
    assert (details.website, details.phone, details.address) == ("https://hotel.example", "+33 1 00", "10 Rue Test, Paris")


@pytest.mark.parametrize("wording", ["Free breakfast", "Breakfast included", "Complimentary breakfast"])
def test_breakfast_is_included_only_when_the_hotel_says_so(wording: str) -> None:
    details = parse_details(detail_json(breakfast=[wording, "Bar / lounge"]))
    assert details.breakfast_included is True and details.amenities[0] == "free breakfast"


def test_no_breakfast_wording_means_not_specified_not_no() -> None:
    details = parse_details(detail_json(breakfast=["Bar / lounge", "Restaurant"]))
    assert details.breakfast_included is None and "breakfast available" not in details.amenities and "free breakfast" not in details.amenities


def test_a_paid_wifi_is_not_called_free() -> None:
    data = detail_json()
    data["amenities"]["internet"] = ["Paid wifi"]
    assert "free wifi" not in parse_details(data).amenities and "wifi" in parse_details(data).amenities


def test_details_tolerate_a_sparse_response() -> None:
    assert parse_details({}) == HotelDetails()
    assert parse_details({"amenities": None}).amenities == []


def test_details_complete_an_offer_without_erasing_what_is_known() -> None:
    offer = parse_list_item(list_item(1, "H", rating=4.4, reviews=640), CHECK_IN, CHECK_OUT, 2, "TND", "g")
    assert offer is not None
    done = apply_details(offer, parse_details(detail_json(breakfast=["Free breakfast"])))
    assert done.breakfast_included is True and done.amenities[0] == "free breakfast" and done.website == "https://hotel.example"
    assert done.room_description == "" and "Suites" not in str(done.to_llm_dict(1))  # the hotel's room categories are not this offer's room
    assert (done.total_price, done.hotel_name, done.provider) == (offer.total_price, offer.hotel_name, offer.provider)
    bare = apply_details(offer, HotelDetails())
    assert bare.amenities == [] and bare.rating == 4.4 and bare.phone == offer.phone  # nothing known is overwritten by nothing


# ------------------------------------------------------------------ the three-step search
async def test_search_hotels_runs_search_then_list_then_details() -> None:
    fake = FakeRapid()
    result = await service(fake).search_hotels("Paris", "2026-12-20", "2026-12-27", adults=2, max_results=2)
    assert isinstance(result, HotelSearchResult) and (result.city_code, result.nights, result.guests, result.hotels_checked) == ("187147", 7, 2, 3)
    assert [o.hotel_name for o in result.offers] == ["Hotel B", "Hotel A"]  # cheapest total first, cut to max_results
    assert fake.paths()[:2] == ["/hotels/search", "/hotels/list"] and set(fake.paths()[2:]) == {"/hotels/detail"} and len(fake.paths()) == 4
    search, listing = fake.requests[0], fake.requests[1]
    assert dict(search.url.params) == {"query": "paris"}
    assert dict(listing.url.params) == {
        "query": "187147", "check_in_date": "2026-12-20", "check_out_date": "2026-12-27", "adults": "2", "rooms": "1", "currency": "TND", "page": "1",
    }
    assert all(r.headers["x-rapidapi-key"] == "rapid-key-123" and r.headers["x-rapidapi-host"] == tripadvisor.DEFAULT_HOST for r in fake.requests)
    assert all(o.amenities and o.breakfast_included is None for o in result.offers)  # completed by /hotels/detail


async def test_the_city_is_the_first_place_that_is_not_a_hotel() -> None:
    places = [{"tripadvisor_entity_id": 5, "name": "Paris Palace", "place_type": "HOTEL", "link": "https://x/Hotel_Review-g1-d5-Reviews-P.html"},
              {"tripadvisor_entity_id": 297941, "name": "Djerba Island", "place_type": "ISLAND", "link": "https://www.tripadvisor.com/Hotels-g297941-Djerba-Hotels.html"},
              {"tripadvisor_entity_id": 6, "name": "Other", "place_type": "CITY", "link": "https://www.tripadvisor.com/Hotels-g6-Other-Hotels.html"}]
    place = await service(FakeRapid(places=places)).resolve_place("djerba")
    assert place is not None and (place.geo_id, place.name) == ("297941", "Djerba Island")  # islands and municipalities count, hotels do not


async def test_an_unknown_city_is_an_error() -> None:
    with pytest.raises(TripAdvisorError, match="unknown city"):
        await service(FakeRapid(places=[])).search_hotels("Atlantis", "2026-12-20", "2026-12-27")
    assert await service(FakeRapid()).resolve_place("   ") is None


async def test_the_same_hotel_listed_twice_appears_once() -> None:
    page1 = [list_item(1, "Hotel A", 100), list_item(2, "Hotel B", 80)]
    page2 = [list_item(1, "Hotel A", 100), list_item(3, "Hotel C", 90)]
    result = await service(FakeRapid(pages=[page1, page2])).search_hotels("Paris", "2026-12-20", "2026-12-27", max_results=10)
    assert sorted(o.hotel_id for o in result.offers) == ["1", "2", "3"]


async def test_a_second_page_is_fetched_only_when_the_first_has_too_few_good_offers() -> None:
    enough = FakeRapid(pages=[[list_item(i, f"H{i}", 100 + i) for i in range(1, 8)], [list_item(50, "Never", 1)]])
    await service(enough).search_hotels("Paris", "2026-12-20", "2026-12-27", max_results=5)
    assert enough.paths().count("/hotels/list") == 1
    few = FakeRapid(pages=[[list_item(1, "A", 100)], [list_item(2, "B", 90)]])
    result = await service(few).search_hotels("Paris", "2026-12-20", "2026-12-27", max_results=5)
    assert few.paths().count("/hotels/list") == 2 and len(result.offers) == 2


async def test_well_rated_hotels_come_first_and_poorly_rated_ones_only_when_nothing_else_is_priced() -> None:
    page = [list_item(1, "Cheap but 2 reviews", 50, rating=5.0, reviews=2), list_item(2, "Cheap but bad", 40, rating=2.5, reviews=800),
            list_item(3, "Good", 120, rating=4.2, reviews=300), list_item(4, "Unrated", 130, rating=None, reviews=None)]
    result = await service(FakeRapid(pages=[page])).search_hotels("Paris", "2026-12-20", "2026-12-27")
    assert [o.hotel_name for o in result.offers] == ["Good", "Unrated"]
    only_bad = await service(FakeRapid(pages=[page[:2]])).search_hotels("Paris", "2026-12-20", "2026-12-27")
    assert [o.hotel_name for o in only_bad.offers] == ["Cheap but bad", "Cheap but 2 reviews"]  # better than telling the customer there is nothing


async def test_no_priced_hotel_is_an_empty_result_not_an_error() -> None:
    result = await service(FakeRapid(pages=[[list_item(1, "Unpriced", rate=None)]])).search_hotels("Paris", "2026-12-20", "2026-12-27")
    assert result.offers == [] and result.hotels_checked == 1


async def test_only_the_configured_number_of_offers_is_completed_with_details() -> None:
    fake = FakeRapid(pages=[[list_item(i, f"H{i}", 100 + i) for i in range(1, 6)]])
    result = await service(fake, detail_lookups=2).search_hotels("Paris", "2026-12-20", "2026-12-27", max_results=5)
    assert fake.paths().count("/hotels/detail") == 2
    assert [bool(o.amenities) for o in result.offers] == [True, True, False, False, False]
    none = FakeRapid()
    await service(none, detail_lookups=0).search_hotels("Paris", "2026-12-20", "2026-12-27")
    assert "/hotels/detail" not in none.paths()


async def test_a_failed_detail_lookup_does_not_fail_the_search() -> None:
    fake = FakeRapid(details=lambda r: httpx.Response(500))
    result = await service(fake).search_hotels("Paris", "2026-12-20", "2026-12-27")
    assert len(result.offers) == 3 and all(o.amenities == [] for o in result.offers)  # listed and priced, just not completed


async def test_repeated_searches_cost_one_request_each_step() -> None:
    fake, svc = FakeRapid(), None
    svc = service(fake)
    await svc.search_hotels("Paris", "2026-12-20", "2026-12-27", adults=2)
    first = len(fake.requests)
    await svc.search_hotels("PARIS", "2026-12-20", "2026-12-27", adults=2)  # same city, stay and party: nothing new is fetched
    assert len(fake.requests) == first
    await svc.search_hotels("Paris", "2026-12-20", "2026-12-27", adults=3)  # another party: a new list, but the city and the details are cached
    assert fake.paths()[first:] == ["/hotels/list"]


async def test_the_list_cache_expires(monkeypatch: pytest.MonkeyPatch) -> None:
    fake, svc, clock = FakeRapid(), None, {"now": 1000.0}
    svc = service(fake, detail_lookups=0)
    monkeypatch.setattr(tripadvisor.time, "monotonic", lambda: clock["now"])
    await svc.search_hotels("Paris", "2026-12-20", "2026-12-27")
    clock["now"] += tripadvisor.LIST_TTL_SECONDS + 1  # prices move: an old list is not reused
    await svc.search_hotels("Paris", "2026-12-20", "2026-12-27")
    assert fake.paths().count("/hotels/list") == 2 and fake.paths().count("/hotels/search") == 1


async def test_prices_can_be_requested_in_another_currency() -> None:
    fake = FakeRapid()
    await service(fake, detail_lookups=0).search_hotels("Paris", "2026-12-20", "2026-12-27", currency="EUR")
    assert fake.requests[1].url.params["currency"] == "EUR"


async def test_the_guest_count_is_kept_within_limits() -> None:
    fake = FakeRapid()
    await service(fake, detail_lookups=0).search_hotels("Paris", "2026-12-20", "2026-12-27", adults=40)
    assert fake.requests[1].url.params["adults"] == str(tripadvisor.MAX_GUESTS)


# ------------------------------------------------------------------ errors
@pytest.mark.parametrize("status", [400, 401, 403, 429, 500, 503])
async def test_http_failures_become_tripadvisor_errors_without_leaking_the_key(status: int) -> None:
    with pytest.raises(TripAdvisorError) as error:
        await service(FakeRapid(list_error=status)).search_hotels("Paris", "2026-12-20", "2026-12-27")
    assert error.value.status == status and "secret-key-value" not in str(error.value) and "rapid-key-123" not in str(error.value)


async def test_a_used_up_quota_is_recognisable() -> None:
    with pytest.raises(TripAdvisorError) as error:
        await service(FakeRapid(list_error=429)).search_hotels("Paris", "2026-12-20", "2026-12-27")
    assert error.value.status == 429


async def test_network_error_becomes_tripadvisor_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    svc = TripAdvisorService("k", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(TripAdvisorError):
        await svc.search_hotels("Paris", "2026-12-20", "2026-12-27")


async def test_invalid_json_becomes_tripadvisor_error() -> None:
    svc = TripAdvisorService("k", client=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>"))))
    with pytest.raises(TripAdvisorError, match="invalid JSON"):
        await svc.search_hotels("Paris", "2026-12-20", "2026-12-27")


@pytest.mark.parametrize(
    ("check_in", "check_out"), [("20/12/2026", "2026-12-27"), ("2026-12-20", "2026-12-20"), ("2026-12-27", "2026-12-20"), ("2026-12-01", "2027-02-01")],
)
async def test_invalid_stays_are_rejected_before_any_request(check_in: str, check_out: str) -> None:
    fake = FakeRapid()
    with pytest.raises(TripAdvisorError):
        await service(fake).search_hotels("Paris", check_in, check_out)
    assert fake.requests == []


async def test_a_low_quota_is_logged_without_the_key(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": []}, headers={"x-ratelimit-requests-remaining": "12"})

    svc = TripAdvisorService("super-secret-rapid-key", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with caplog.at_level(logging.WARNING, logger="app.integrations.tripadvisor"):
        await svc.resolve_place("paris")
    assert "12 requests left" in caplog.text and "super-secret-rapid-key" not in caplog.text


# ------------------------------------------------------------------ the chosen hotel
async def test_describe_offer_completes_the_chosen_offer_for_the_inquiry() -> None:
    svc = service(FakeRapid(details=detail_json(breakfast=["Free breakfast"])))
    offer = parse_list_item(list_item(1, "H"), CHECK_IN, CHECK_OUT, 2, "TND", "g")
    assert offer is not None
    described = await svc.describe_offer({**offer.to_state(2), "city": "Paris"})
    assert described["breakfast_included"] is True and described["amenities"][0] == "free breakfast" and described["website"] == "https://hotel.example"
    assert (described["number"], described["city"], described["total_price"], described["offer_id"]) == (2, "Paris", offer.total_price, "1")


async def test_the_source_cannot_reprice_so_the_price_stays_indicative() -> None:
    assert not hasattr(TripAdvisorService, "get_hotel_offer")  # /hotels/detail takes no dates: the price shown there is for default dates
    assert "indicative" in TripAdvisorService.price_basis and "taxes and fees" in TripAdvisorService.price_basis


# ------------------------------------------------------------------ configuration
@pytest.mark.parametrize("value", ["", "   ", "your-key", "change-me", "Your-Key"])
def test_no_service_without_a_real_key(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("RAPIDAPI_KEY", value)
    get_settings.cache_clear()
    get_tripadvisor_service.cache_clear()
    assert get_tripadvisor_service() is None


def test_the_service_is_built_from_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAPIDAPI_KEY", "abc123")
    monkeypatch.setenv("TRIPADVISOR_DETAIL_LOOKUPS", "1")
    get_settings.cache_clear()
    get_tripadvisor_service.cache_clear()
    svc = get_tripadvisor_service()
    assert isinstance(svc, TripAdvisorService) and svc.detail_lookups == 1 and svc.host == tripadvisor.DEFAULT_HOST
    assert svc._headers["x-rapidapi-key"] == "abc123"


# ------------------------------------------------------------------ live API (uses monthly quota)
@pytest.mark.live_tripadvisor
@pytest.mark.skipif(not get_settings().rapidapi_key, reason="RAPIDAPI_KEY not set")
async def test_live_hotel_search() -> None:
    live = get_tripadvisor_service()
    assert live is not None
    start = date.today() + timedelta(days=45)
    try:
        result = await live.search_hotels("Paris", start.isoformat(), (start + timedelta(days=3)).isoformat(), adults=2, max_results=3)
    finally:
        await live.close()
    assert isinstance(result, HotelSearchResult) and result.city_code and result.nights == 3
    for offer in result.offers:
        assert offer.total_price > 0 and offer.currency == "TND" and offer.nights == 3 and offer.provider and offer.hotel_id
