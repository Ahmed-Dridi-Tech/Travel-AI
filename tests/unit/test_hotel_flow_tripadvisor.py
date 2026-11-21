"""The hotel conversation on the real TripAdvisorService (only HTTP is mocked): list -> choice -> inquiry with the hotel's details."""

from datetime import date
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import ToolRegistry
from app.database.models import InquiryStatusEnum
from app.database.repositories import conversation_repo, inquiry_repo
from app.integrations.llm.mock import MockLLMProvider
from app.integrations.tripadvisor import TripAdvisorService
from app.nlp.entity_extractor import DateEntity, EntityResult
from app.nlp.intent_classifier import PROJECT_ROOT
from tests.unit.test_hotel_flow import CONV, DB, FakeInquiries, FakeDestinations, dest
from tests.unit.test_tripadvisor_hotels import FakeRapid, booking_link, detail_json, list_item

_MODELS = PROJECT_ROOT / "data" / "models"
needs_models = pytest.mark.skipif(
    not (_MODELS / "intent_classifier.pkl").exists() or not (_MODELS / "lid.176.bin").exists(),
    reason="run scripts/download_models.py and scripts/train_intent.py first",
)


class EchoRapid(FakeRapid):
    """Like the real API, prices every listed hotel for the stay that was asked for (the link carries those dates)."""

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/hotels/list":
            return super().handler(request)
        self.requests.append(request)
        params = request.url.params
        stay = (date.fromisoformat(params["check_in_date"]), date.fromisoformat(params["check_out_date"]))
        guests, currency = int(params["adults"]), params["currency"]
        results = []
        for item in self.pages[0]:
            offer = item["booking_offers"]["offer"]
            rate = float(offer["booking_link"].split("rate=")[1].split("&")[0])
            fees = float(offer["booking_link"].split("fees=")[1].split("&")[0])
            results.append({**item, "booking_offers": {**item["booking_offers"], "offer": {**offer, "booking_link": booking_link(rate, fees, stay=stay, adults=guests, cur=currency)}}})
        return httpx.Response(200, json={"count": len(results), "per_page": 30, "current_page": 1, "total_pages": 1, "results": results})


def rapid() -> EchoRapid:
    return EchoRapid(
        pages=[[list_item(11, "Hotel Le Marais", 100, 20, provider="Booking.com"), list_item(12, "Grand Hotel Opera", 140, 25, provider="Expedia.com"),
                list_item(13, "Ibis Styles Montmartre", 180, 30, provider="Agoda.com")]],
        details=detail_json(breakfast=["Free breakfast", "Bar / lounge"]),
    )


def service(fake: FakeRapid) -> TripAdvisorService:
    return TripAdvisorService("rapid-key", client=httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)))


def registry(svc: Any, inq: Any = None) -> ToolRegistry:
    return ToolRegistry(
        weather_provider=lambda: None, exchange_provider=lambda: None, destinations=FakeDestinations([dest()]),
        inquiries=inq or FakeInquiries(), flight_provider=lambda: None, hotel_provider=lambda: svc,
    )


# ------------------------------------------------------------------ a source that cannot re-price
class NoRepricing:
    """Like TripAdvisor: search and describe, but no get_hotel_offer."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def describe_offer(self, offer: dict[str, Any]) -> dict[str, Any]:
        if self.error:
            raise self.error
        return {**offer, "amenities": ["free breakfast", "free wifi"], "breakfast_included": True, "website": "https://hotel.example", "phone": "+33 1 00"}


CHOSEN = {
    "number": 2, "hotel_id": "12", "hotel_name": "Grand Hotel Opera", "offer_id": "12", "city_code": "187147", "city": "Paris", "check_in": "2026-12-20",
    "check_out": "2026-12-27", "nights": 7, "guests": 2, "total_price": 1155.0, "price_per_night": 165.0, "currency": "TND", "room_type": "", "bed_type": "",
    "beds": None, "room_description": "3-star · 1 Rue Test", "board_type": None, "breakfast_included": None, "refundable": None, "free_cancellation_until": None,
    "cancellation_text": "", "payment_type": None, "amenities": [], "provider": "Expedia.com", "rating": 4.4, "review_count": 640, "stars": 3.0,
    "hotel_link": "https://www.tripadvisor.com/Hotel_Review-g1-d12.html", "address": "1 Rue Test", "website": None, "phone": None,
}
STAY = EntityResult(destinations=["raw:Paris"], dates=[DateEntity("x", "2026-12-20/2026-12-27", "range")], travelers=2)


async def test_a_source_that_cannot_reprice_records_the_choice_as_indicative_with_the_hotels_details() -> None:
    inq = FakeInquiries()
    result = await registry(NoRepricing(), inq).confirm_hotel_choice(CHOSEN, STAY, CONV, DB, "la deuxième", "fr")
    assert result.success and result.data["verified"] is False and "price_changed" not in result.data
    (created,) = inq.created
    summary = created["agent_summary"]
    assert "Grand Hotel Opera (Paris), option 2" in summary and "total 1155 TND" in summary
    assert "Hôtel : 3★ · note 4.4/5 (640 avis) · 1 Rue Test" in summary and "Équipements : free breakfast, free wifi" in summary
    assert "prix indicatif via Expedia.com" in summary and "fiche : https://www.tripadvisor.com/Hotel_Review-g1-d12.html" in summary
    assert "site : https://hotel.example" in summary and "tél : +33 1 00" in summary and "prix non revérifié" in summary
    assert created["agent_recommendation"].endswith("via Expedia.com") and "total 1155 TND" in created["agent_recommendation"]
    assert result.data["chosen_hotel"]["amenities"] == ["free breakfast", "free wifi"] and result.data["chosen_hotel"]["provider"] == "Expedia.com"


async def test_when_the_details_cannot_be_fetched_the_choice_is_still_recorded() -> None:
    inq = FakeInquiries()
    result = await registry(NoRepricing(error=RuntimeError("quota used up")), inq).confirm_hotel_choice(CHOSEN, STAY, CONV, DB, "2", "fr")
    assert result.success and len(inq.created) == 1 and "Équipements" not in inq.created[0]["agent_summary"]  # what the list showed is kept


# ------------------------------------------------------------------ the tool on the real service
async def test_the_tool_lists_real_shaped_offers_and_tells_what_the_prices_mean() -> None:
    fake = rapid()
    entities = EntityResult(destinations=["raw:Paris"], dates=[DateEntity("x", "2099-12-20/2099-12-27", "range")], travelers=2)
    result = await registry(service(fake)).execute("hotel_inquiry", entities, CONV, DB, message="hôtel à Paris")
    assert result.data["status"] == "options"
    options = result.data["hotel_options"]
    assert [o["hotel"] for o in options] == ["Hotel Le Marais", "Grand Hotel Opera", "Ibis Styles Montmartre"]
    assert options[0]["total"] == 840 and options[0]["price_night"] == 120 and options[0]["provider"] == "Booking.com" and options[0]["breakfast"] is True
    assert "estimated total" in result.data["price_basis"] and "confirmed at booking" in result.data["price_basis"]
    assert fake.paths().count("/hotels/list") == 1


# ------------------------------------------------------------------ the whole conversation
def orchestrator(svc: Any) -> AgentOrchestrator:
    from app.nlp.pipeline import get_nlp_pipeline

    tools = ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None, flight_provider=lambda: None, hotel_provider=lambda: svc)
    return AgentOrchestrator(nlp=get_nlp_pipeline(), tool_registry=tools, llm=MockLLMProvider())


@needs_models
async def test_search_choose_and_record_through_the_real_service(db_session: AsyncSession) -> None:
    fake, sid = rapid(), "tripadvisor-flow-1"
    orch = orchestrator(service(fake))
    shown = await orch.process("hôtel à Paris du 20 au 27 décembre pour 2 personnes", sid, db_session)
    assert shown.tool_used == "submit_hotel_inquiry" and shown.inquiry_status is None
    for needle in ("Hotel Le Marais", "Grand Hotel Opera", "Ibis Styles Montmartre", "Répondez par son numéro"):
        assert needle in shown.response_text, (needle, shown.response_text)
    listing = next(r for r in fake.requests if r.url.path == "/hotels/list")
    assert listing.url.params["adults"] == "2" and listing.url.params["currency"] == "TND" and listing.url.params["check_in_date"].endswith("-12-20")

    booked = await orch.process("la deuxième", sid, db_session)
    assert booked.inquiry_status == "pending_approval" and booked.tool_success and "Grand Hotel Opera" in booked.response_text
    conversation = await conversation_repo.get_by_session_id(db_session, sid)
    (inquiry,) = await inquiry_repo.list_by_conversation(db_session, conversation.id)  # type: ignore[union-attr]
    assert inquiry.status == InquiryStatusEnum.PENDING_APPROVAL and inquiry.destination == "Grand Hotel Opera, Paris" and inquiry.travelers == 2
    assert "Équipements : free breakfast" in inquiry.agent_summary and "prix indicatif via Expedia.com" in inquiry.agent_summary
    assert "prix non revérifié" in inquiry.agent_summary and "via Expedia.com" in inquiry.agent_recommendation
    assert fake.paths().count("/hotels/detail") >= 1  # the chosen hotel's details were fetched (cached from the list when already known)


# ------------------------------------------------------------------ the reply budget
class RecordingLLM(MockLLMProvider):
    def __init__(self) -> None:
        self.max_tokens: list[int] = []

    async def complete(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self.max_tokens.append(kwargs["max_tokens"])
        return await super().complete(messages, *args, **kwargs)


async def test_hotel_lists_get_more_room_than_ordinary_replies() -> None:
    from types import SimpleNamespace

    from app.agent.orchestrator import HOTEL_LIST_MAX_TOKENS
    from app.agent.tool_registry import ToolResult
    from app.nlp.pipeline import NLPResult

    nlp = NLPResult(original_text="x", normalized_text="x", language="fr", script="latin", language_confidence=0.9, is_tunisian=False,
                    intent="hotel_inquiry", intent_confidence=0.9, is_out_of_domain=False, ood_reason="in_domain")
    settings = SimpleNamespace(llm_max_tokens=500, llm_temperature=0.3)
    llm = RecordingLLM()
    orch = AgentOrchestrator(nlp=object(), tool_registry=ToolRegistry(), llm=llm)
    options = {"inquiry_type": "hotel", "status": "options", "destination": "Paris", "check_in": "2026-12-20", "check_out": "2026-12-27", "nights": 7,
               "guests": 2, "hotel_options": [{"n": 1, "hotel": "H", "price_night": 100, "total": 700, "currency": "TND", "room": "", "breakfast": None, "cancellation": None}]}
    await orch._format_reply(nlp, ToolResult(True, options, tool_name="submit_hotel_inquiry"), [], "fr", "fr", settings)
    await orch._format_reply(nlp, ToolResult(True, {"temperature_c": 20}, tool_name="get_weather"), [], "fr", "fr", settings)
    assert llm.max_tokens == [HOTEL_LIST_MAX_TOKENS, 500] and HOTEL_LIST_MAX_TOKENS > 500
