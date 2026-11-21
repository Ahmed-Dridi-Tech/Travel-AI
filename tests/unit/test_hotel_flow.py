"""Hotel booking flow: collect the stay -> real offers -> the customer chooses -> an inquiry with that exact offer."""

from datetime import date, timedelta
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import hotels
from app.agent.context import ConversationContext
from app.agent.hotels import HotelRequest, apply_to_entities, choose_offer, offer_recommendation, offer_summary, request_from_entities
from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import ToolRegistry
from app.database.models import InquiryStatusEnum
from app.database.repositories import conversation_repo, inquiry_repo
from app.integrations.hotel_models import HotelOffer
from app.integrations.tripadvisor import TripAdvisorError
from app.integrations.llm.mock import MockLLMProvider
from app.nlp.entity_extractor import DateEntity, EntityResult
from app.nlp.intent_classifier import PROJECT_ROOT
from tests.unit.test_tool_registry import CONV, DB, FakeDestinations, FakeInquiries, dest

TODAY = date.today()
IN, OUT = TODAY + timedelta(days=60), TODAY + timedelta(days=67)
RANGE = DateEntity("du .. au ..", f"{IN.isoformat()}/{OUT.isoformat()}", "range")


def make_offer(n: int, total: float = 0, check_in: date = IN, check_out: date = OUT, **extra: Any) -> HotelOffer:
    nights = (check_out - check_in).days
    total = total or 1000.0 + 100 * n
    values: dict[str, Any] = dict(
        hotel_id=f"HID{n}", hotel_name=["Hotel Le Marais", "Grand Hotel Opera", "Ibis Styles Montmartre", "Hotel Bastille", "Hotel Louvre"][n - 1],
        offer_id=f"OFFER{n}", city_code="PAR", check_in=check_in.isoformat(), check_out=check_out.isoformat(), nights=nights, guests=2,
        total_price=total, price_per_night=round(total / nights, 2), currency="TND", room_type="Standard room", bed_type="King", beds=1,
        room_description="Room with free wifi", board_type="BREAKFAST", breakfast_included=True, refundable=True,
        free_cancellation_until=(check_in - timedelta(days=2)).isoformat(), cancellation_text="", payment_type="guarantee",
    )
    return HotelOffer(**{**values, **extra})


class FakeHotels:
    def __init__(self, offers: list[HotelOffer] | None = None, error: Exception | None = None, fresh: Any = "same", verify_error: Exception | None = None) -> None:
        self.offers = offers if offers is not None else [make_offer(i) for i in (1, 2, 3)]
        self.error, self.fresh, self.verify_error = error, fresh, verify_error
        self.searches: list[tuple[Any, ...]] = []
        self.verified: list[str] = []
        self.searched: dict[str, HotelOffer] = {}

    async def search_hotels(self, city: str, check_in: str, check_out: str, adults: int = 1, max_results: int = 5, currency: str = "TND") -> Any:
        self.searches.append((city, check_in, check_out, adults))
        if self.error:
            raise self.error
        offers = [replace(o, check_in=check_in, check_out=check_out, guests=adults,  # every other field (breakfast, policy...) is kept
                          nights=(date.fromisoformat(check_out) - date.fromisoformat(check_in)).days) for o in self.offers]
        self.searched = {o.offer_id: o for o in offers}
        return SimpleNamespace(offers=offers, check_in=check_in, check_out=check_out, nights=(date.fromisoformat(check_out) - date.fromisoformat(check_in)).days,
                               guests=adults, city_code="PAR", hotels_checked=20)

    async def get_hotel_offer(self, offer_id: str) -> HotelOffer | None:
        self.verified.append(offer_id)
        if self.verify_error:
            raise self.verify_error
        if self.fresh is None:
            return None
        if self.fresh == "same":
            return self.searched.get(offer_id) or next(o for o in self.offers if o.offer_id == offer_id)  # same stay, same price
        return self.fresh


def registry(hotels_service: Any = None, inq: Any = None) -> ToolRegistry:
    return ToolRegistry(
        weather_provider=lambda: None, exchange_provider=lambda: None, destinations=FakeDestinations([dest()]),
        inquiries=inq or FakeInquiries(), flight_provider=lambda: None, hotel_provider=lambda: hotels_service,
    )


def stay(**extra: Any) -> EntityResult:
    base: dict[str, Any] = dict(destinations=["raw:Paris"], dates=[RANGE], travelers=2)
    return EntityResult(**{**base, **extra})


# ------------------------------------------------------------------ collecting the stay
def test_missing_fields_follow_the_order_the_agent_asks() -> None:
    assert HotelRequest().missing() == ["destination", "dates", "travelers"]
    assert HotelRequest(city="paris").missing() == ["dates", "travelers"]
    assert HotelRequest(city="paris", check_in=IN, check_out=OUT).missing() == ["travelers"]
    assert HotelRequest(city="paris", check_in=IN, check_out=OUT, guests=2).missing() == []


def test_request_from_a_date_range_and_from_absolute_dates() -> None:
    assert request_from_entities(stay()) == HotelRequest(city="raw:Paris", check_in=IN, check_out=OUT, guests=2)
    absolute = [DateEntity("a", OUT.isoformat(), "absolute"), DateEntity("b", IN.isoformat(), "absolute")]
    assert request_from_entities(EntityResult(dates=absolute)).check_in == IN  # the earlier date is the check-in
    assert request_from_entities(EntityResult(dates=absolute)).check_out == OUT
    assert request_from_entities(EntityResult(dates=[DateEntity("décembre", "2026-12", "month", 12)])) == HotelRequest()  # a month is not a stay
    assert request_from_entities(EntityResult()) == HotelRequest()


def test_the_stay_is_completed_across_messages() -> None:
    first = HotelRequest(city="paris")
    second = first.merged_with(HotelRequest(check_in=IN, check_out=OUT))
    third = second.merged_with(HotelRequest(guests=3))
    assert third == HotelRequest(city="paris", check_in=IN, check_out=OUT, guests=3)
    assert third.merged_with(HotelRequest(city="rome")).city == "rome"  # a correction wins
    assert third.merged_with(HotelRequest(guests=4)).check_in == IN  # nothing else changes


def test_a_lone_later_date_completes_a_check_in_as_the_check_out() -> None:
    merged = HotelRequest(city="paris", check_in=IN).merged_with(HotelRequest(check_in=OUT))  # "du 20 décembre" ... "jusqu'au 27"
    assert (merged.check_in, merged.check_out) == (IN, OUT)


def test_the_accumulated_stay_fills_the_entities_of_this_turn() -> None:
    filled = apply_to_entities(HotelRequest(city="raw:Paris", check_in=IN, check_out=OUT, guests=2, budget="1500 TND"), EntityResult(phone="+21699123456"))
    assert filled.destinations == ["raw:Paris"] and filled.travelers == 2 and filled.budget == "1500 TND" and filled.phone == "+21699123456"
    assert [(d.type, d.normalized) for d in filled.dates] == [("range", f"{IN.isoformat()}/{OUT.isoformat()}")]


# ------------------------------------------------------------------ which offer did the customer pick?
OFFERS = [make_offer(i).to_state(i) for i in (1, 2, 3)]


@pytest.mark.parametrize(
    ("text", "number"),
    [("2", 2), ("la deuxième", 2), ("le deuxieme svp", 2), ("the third one", 3), ("option 1", 1), ("الثاني", 2), ("je prends le premier", 1),
     ("numéro 3", 3), ("le moins cher", 1), ("I'll take the cheapest", 1), ("Opera", 2), ("Montmartre please", 3), ("le Marais", 1)],
)
def test_the_customer_picks_an_offer(text: str, number: int) -> None:
    chosen = choose_offer(text, OFFERS)
    assert chosen is not None and chosen["number"] == number


@pytest.mark.parametrize(
    "text",
    ["pour 2 personnes", "du 20 au 27 décembre", "le 2 janvier", "5", "et la météo à Paris ?", "Marais ou Opera ?", "1 ou 2", "budget 2 000 TND", "",
     "je voudrais plutôt chercher un hôtel à Rome pour le deuxième week-end de mars avec mes parents"],
)
def test_dates_guests_questions_and_ambiguity_are_not_a_choice(text: str) -> None:
    assert choose_offer(text, OFFERS) is None


def test_nothing_is_chosen_without_offers() -> None:
    assert choose_offer("2", []) is None


def test_the_recommendation_fits_the_255_character_column() -> None:
    offer = make_offer(1, hotel_name="H" * 400).to_state(1)
    assert len(offer_recommendation(offer)) == 255 and offer_recommendation(offer).endswith("…")
    short = offer_recommendation(make_offer(1).to_state(1))
    assert short == f"Hotel Le Marais · {round(1100 / 7)} TND/nuit · total 1100 TND · Standard room (King) · petit-déjeuner inclus · annulation gratuite jusqu'au {(IN - timedelta(days=2)).strftime('%d/%m/%Y')}"


def test_the_summary_carries_what_an_advisor_needs_to_book() -> None:
    text = offer_summary(make_offer(2, breakfast_included=None, refundable=False).to_state(2), "Paris")
    assert "Grand Hotel Opera (Paris), option 2" in text and "petit-déjeuner : non précisé" in text and "annulation : non remboursable" in text
    assert "hôtel HID2 · offre OFFER2" in text and f"{IN.strftime('%d/%m/%Y')} → {OUT.strftime('%d/%m/%Y')} (7 nuit(s)), 2 pers." in text


# ------------------------------------------------------------------ the session
def test_offers_are_remembered_then_expire(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = ConversationContext("s")
    clock = {"now": 1000.0}
    monkeypatch.setattr("app.agent.context.time.monotonic", lambda: clock["now"])
    ctx.show_hotel_offers(OFFERS)
    assert len(ctx.pending_hotel_offers()) == 3
    clock["now"] += hotels.OFFER_TTL_SECONDS - 1
    assert len(ctx.pending_hotel_offers()) == 3
    clock["now"] += 2  # prices and rooms move: an old list is never booked blindly
    assert ctx.pending_hotel_offers() == [] and ctx.hotel_offers == []


def test_finishing_a_booking_clears_offers_and_the_request() -> None:
    ctx = ConversationContext("s", hotel_request=HotelRequest(city="paris"))
    ctx.show_hotel_offers(OFFERS)
    ctx.finish_hotel_booking()
    assert ctx.hotel_offers == [] and ctx.hotel_request is None


# ------------------------------------------------------------------ the tool: search
async def test_complete_details_return_real_offers_and_record_nothing_yet() -> None:
    inq, service = FakeInquiries(), FakeHotels()
    result = await registry(service, inq).execute("hotel_inquiry", stay(), CONV, DB, message="hôtel à Paris")
    assert result.success and result.data["status"] == "options" and result.data["hotel_search"] == "results"
    assert service.searches == [("paris", IN.isoformat(), OUT.isoformat(), 2)]  # the catalogue slug is the English city name
    assert inq.created == []  # the customer has not chosen yet
    options = result.data["hotel_options"]
    assert [o["n"] for o in options] == [1, 2, 3] and options[0]["hotel"] == "Hotel Le Marais" and options[0]["breakfast"] is True
    assert (result.data["nights"], result.data["guests"], result.data["destination"]) == (7, 2, "Paris")
    assert "HID1" not in str(result.data) and "OFFER1" not in str(result.data)  # ids stay in the session
    assert [o["offer_id"] for o in result.state["hotel_offers"]] == ["OFFER1", "OFFER2", "OFFER3"]


@pytest.mark.parametrize(
    ("entities", "missing"),
    [(stay(dates=[]), ["dates"]), (stay(travelers=None), ["travelers"]), (stay(dates=[], travelers=None), ["dates", "travelers"]),
     (stay(dates=[DateEntity("passé", "2020-01-05/2020-01-10", "range")]), ["dates"]),
     (stay(dates=[DateEntity("inversé", f"{OUT.isoformat()}/{IN.isoformat()}", "range")]), ["dates"])],
)
async def test_missing_details_are_asked_for_before_searching(entities: EntityResult, missing: list[str]) -> None:
    inq, service = FakeInquiries(), FakeHotels()
    result = await registry(service, inq).execute("hotel_inquiry", entities, CONV, DB, message="hôtel à Paris")
    assert result.data["status"] == "need_details" and result.data["missing_fields"] == missing and result.data["hotel_search"] == "needs_details"
    assert service.searches == [] and inq.created == []  # no search, and no inquiry recorded for an incomplete request


async def test_without_amadeus_the_inquiry_is_recorded_as_before() -> None:
    inq = FakeInquiries()
    result = await registry(None, inq).execute("hotel_inquiry", stay(), CONV, DB, message="hôtel à Paris")
    assert result.data["status"] == "recorded" and "hotel_options" not in result.data and len(inq.created) == 1


async def test_a_failed_search_records_the_inquiry_for_an_advisor() -> None:
    inq = FakeInquiries()
    result = await registry(FakeHotels(error=TripAdvisorError("down")), inq).execute("hotel_inquiry", stay(), CONV, DB, message="hôtel")
    assert result.success and result.data["status"] == "recorded" and "hotel_options" not in result.data and len(inq.created) == 1


async def test_no_availability_is_recorded_and_flagged() -> None:
    inq = FakeInquiries()
    result = await registry(FakeHotels(offers=[]), inq).execute("hotel_inquiry", stay(), CONV, DB, message="hôtel")
    assert result.data["status"] == "recorded" and result.data["hotel_search"] == "no_results" and len(inq.created) == 1


async def test_a_dinar_budget_puts_what_fits_first_and_keeps_the_rest_visible() -> None:
    service = FakeHotels([make_offer(1, 1500), make_offer(2, 900), make_offer(3, 1200)])
    result = await registry(service).execute("hotel_inquiry", stay(budget="1300 TND", currencies=["TND"]), CONV, DB, message="hôtel")
    assert [o["hotel"] for o in result.data["hotel_options"]] == ["Grand Hotel Opera", "Ibis Styles Montmartre", "Hotel Le Marais"]
    assert result.data["within_budget"] == 2 and result.data["budget"] == "1300 TND"


@pytest.mark.parametrize("budget", ["pas cher", "300 EUR"])
async def test_other_budgets_do_not_reorder_the_offers(budget: str) -> None:
    result = await registry(FakeHotels()).execute("hotel_inquiry", stay(budget=budget, currencies=["EUR"] if "EUR" in budget else []), CONV, DB, message="hôtel")
    assert [o["n"] for o in result.data["hotel_options"]] == [1, 2, 3] and "within_budget" not in result.data


async def test_hotel_intent_never_searches_for_flights_and_flights_never_for_hotels() -> None:
    service = FakeHotels()
    await registry(service).execute("flight_inquiry", stay(origin="tunis", flight_destination="raw:Paris"), CONV, DB, message="vol")
    assert service.searches == []


# ------------------------------------------------------------------ the tool: the customer chose
async def test_the_chosen_offer_is_repriced_and_recorded_with_its_details() -> None:
    inq, service = FakeInquiries(), FakeHotels()
    chosen = service.offers[1].to_state(2)
    result = await registry(service, inq).confirm_hotel_choice(chosen, stay(phone="+21699123456"), CONV, DB, "la deuxième", "fr")
    assert result.success and result.data["status"] == "recorded" and result.data["inquiry_status"] == "pending_approval"
    assert service.verified == ["OFFER2"] and result.data["verified"] is True and "price_changed" not in result.data
    (created,) = inq.created
    assert created["status"] == InquiryStatusEnum.PENDING_APPROVAL and created["destination"] == "Grand Hotel Opera, Paris"
    assert (created["departure_date"], created["return_date"], created["travelers"], created["customer_phone"]) == (IN, OUT, 2, "+21699123456")
    assert created["agent_recommendation"].startswith("Grand Hotel Opera · ") and "total 1200 TND" in created["agent_recommendation"]
    assert "hôtel HID2 · offre OFFER2" in created["agent_summary"] and "non revérifié" not in created["agent_summary"]
    assert result.data["chosen_hotel"]["hotel"] == "Grand Hotel Opera" and result.data["chosen_hotel"]["total"] == 1200
    assert result.data["reference"] and "OFFER2" not in str(result.data)


async def test_a_price_change_since_the_list_is_reported_and_recorded() -> None:
    service = FakeHotels(fresh=make_offer(2, 1350))  # same stay (IN to OUT), new price
    inq = FakeInquiries()
    result = await registry(service, inq).confirm_hotel_choice(FakeHotels().offers[1].to_state(2), stay(), CONV, DB, "2", "fr")
    assert result.data["price_changed"] == {"from": 1200, "to": 1350, "currency": "TND"}
    assert "total 1350 TND" in inq.created[0]["agent_recommendation"]  # the advisor sees the current price


async def test_an_offer_that_no_longer_exists_is_never_recorded() -> None:
    inq = FakeInquiries()
    result = await registry(FakeHotels(fresh=None), inq).confirm_hotel_choice(OFFERS[0], stay(), CONV, DB, "1", "fr")
    assert not result.success and result.error == "offer_expired" and inq.created == []


async def test_an_offer_that_now_carries_other_dates_is_not_the_stay_that_was_shown() -> None:
    other_dates = make_offer(2, 1200, check_in=IN + timedelta(days=30), check_out=OUT + timedelta(days=30))
    inq = FakeInquiries()
    result = await registry(FakeHotels(fresh=other_dates), inq).confirm_hotel_choice(OFFERS[1], stay(), CONV, DB, "2", "fr")
    assert not result.success and result.error == "offer_expired" and inq.created == []


async def test_when_repricing_is_impossible_the_choice_is_recorded_as_unverified() -> None:
    for service in (FakeHotels(verify_error=TripAdvisorError("down")), None):
        inq = FakeInquiries()
        result = await registry(service, inq).confirm_hotel_choice(OFFERS[0], stay(), CONV, DB, "1", "fr")
        assert result.success and result.data["verified"] is False
        assert "Attention : prix non revérifié" in inq.created[0]["agent_summary"]


async def test_recording_the_choice_needs_a_database() -> None:
    result = await registry(FakeHotels()).confirm_hotel_choice(OFFERS[0], stay(), CONV, None, "1", "fr")
    assert not result.success and result.error == "no_database"


# ------------------------------------------------------------------ the whole conversation (real NLP, database, mock LLM)
_MODELS = PROJECT_ROOT / "data" / "models"
needs_models = pytest.mark.skipif(
    not (_MODELS / "intent_classifier.pkl").exists() or not (_MODELS / "lid.176.bin").exists(),
    reason="run scripts/download_models.py and scripts/train_intent.py first",
)


def orchestrator(service: Any) -> AgentOrchestrator:
    from app.nlp.pipeline import get_nlp_pipeline

    tools = ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None, flight_provider=lambda: None, hotel_provider=lambda: service)
    return AgentOrchestrator(nlp=get_nlp_pipeline(), tool_registry=tools, llm=MockLLMProvider())


async def stored(db: AsyncSession, session_id: str) -> list[Any]:
    conversation = await conversation_repo.get_by_session_id(db, session_id)
    return list(await inquiry_repo.list_by_conversation(db, conversation.id)) if conversation else []  # type: ignore[arg-type]


@needs_models
async def test_search_then_choose_then_the_inquiry_holds_the_chosen_hotel(db_session: AsyncSession) -> None:
    service, orch, sid = FakeHotels(), None, "hotel-flow-1"
    orch = orchestrator(service)
    shown = await orch.process("hôtel à Paris du 20 au 27 décembre pour 2 personnes", sid, db_session)
    assert shown.tool_used == "submit_hotel_inquiry" and shown.inquiry_status is None  # nothing is recorded before the choice
    for needle in ("Hotel Le Marais", "Grand Hotel Opera", "Ibis Styles Montmartre", "petit-déjeuner", "annulation", "Répondez par son numéro"):
        assert needle in shown.response_text, (needle, shown.response_text)
    assert await stored(db_session, sid) == []
    assert service.searches and service.searches[0][0] == "paris" and service.searches[0][3] == 2

    booked = await orch.process("la deuxième", sid, db_session)
    assert booked.tool_used == "submit_hotel_inquiry" and booked.tool_success and booked.inquiry_status == "pending_approval"
    assert "Grand Hotel Opera" in booked.response_text and "réf" in booked.response_text
    (inquiry,) = await stored(db_session, sid)
    assert inquiry.status == InquiryStatusEnum.PENDING_APPROVAL and inquiry.destination == "Grand Hotel Opera, Paris"
    assert inquiry.agent_recommendation.startswith("Grand Hotel Opera") and "offre OFFER2" in inquiry.agent_summary and inquiry.travelers == 2

    again = await orch.process("la deuxième", sid, db_session)  # the offers are used up: no second booking
    assert len(await stored(db_session, sid)) == 1 and again.inquiry_status is None


@needs_models
async def test_missing_details_are_collected_over_several_messages(db_session: AsyncSession) -> None:
    service, sid = FakeHotels(), "hotel-flow-2"
    orch = orchestrator(service)
    first = await orch.process("je cherche un hôtel à Paris", sid, db_session)
    assert first.tool_used == "submit_hotel_inquiry" and service.searches == [] and "hotels" not in first.response_text.lower().replace("hôtel", "")
    assert await stored(db_session, sid) == []  # asking, not recording
    second = await orch.process("du 20 au 27 décembre pour 2 personnes", sid, db_session)
    assert second.tool_used == "submit_hotel_inquiry" and service.searches, second.response_text
    assert "Hotel Le Marais" in second.response_text
    third = await orch.process("le moins cher", sid, db_session)
    assert third.inquiry_status == "pending_approval" and "Hotel Le Marais" in third.response_text


@needs_models
async def test_an_unrelated_message_between_search_and_choice_does_not_book(db_session: AsyncSession) -> None:
    sid = "hotel-flow-3"
    orch = orchestrator(FakeHotels())
    await orch.process("hôtel à Paris du 20 au 27 décembre pour 2 personnes", sid, db_session)
    weather = await orch.process("météo Djerba", sid, db_session)
    assert weather.tool_used == "get_weather" and await stored(db_session, sid) == []


@needs_models
async def test_an_expired_offer_asks_to_search_again(db_session: AsyncSession) -> None:
    sid = "hotel-flow-4"
    orch = orchestrator(FakeHotels(fresh=None))
    await orch.process("hôtel à Paris du 20 au 27 décembre pour 2 personnes", sid, db_session)
    reply = await orch.process("1", sid, db_session)
    assert reply.inquiry_status is None and not reply.tool_success and await stored(db_session, sid) == []


@needs_models
async def test_offers_older_than_thirty_minutes_are_not_booked_blindly(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = "hotel-flow-5"
    orch = orchestrator(FakeHotels())
    await orch.process("hôtel à Paris du 20 au 27 décembre pour 2 personnes", sid, db_session)
    orch.contexts.get(sid).hotel_offers_at -= hotels.OFFER_TTL_SECONDS + 5  # the list was shown more than 30 minutes ago
    reply = await orch.process("la deuxième", sid, db_session)
    assert reply.inquiry_status is None and await stored(db_session, sid) == []


@needs_models
async def test_english_customers_choose_too(db_session: AsyncSession) -> None:
    sid = "hotel-flow-6"
    orch = orchestrator(FakeHotels())
    shown = await orch.process("I need a hotel in Paris from 20 to 27 December for 2 people", sid, db_session)
    assert "breakfast" in shown.response_text and "Which option would you like" in shown.response_text, shown.response_text
    booked = await orch.process("the second one", sid, db_session)
    assert booked.inquiry_status == "pending_approval" and "Your choice: Grand Hotel Opera" in booked.response_text
