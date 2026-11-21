"""International destinations and flight options, end to end: real NLP + dev database (rolled back) + mock LLM."""

from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import ToolRegistry
from app.database.repositories import conversation_repo, destination_repo, inquiry_repo
from app.integrations.amadeus import FlightOffer
from app.integrations.llm.mock import MockLLMProvider
from app.nlp.intent_classifier import PROJECT_ROOT

_MODELS = PROJECT_ROOT / "data" / "models"
pytestmark = pytest.mark.skipif(
    not (_MODELS / "intent_classifier.pkl").exists() or not (_MODELS / "lid.176.bin").exists(),
    reason="run scripts/download_models.py and scripts/train_intent.py first",
)


class FakeFlights:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def search_flights(self, origin: str, destination: str, departure_date: str, adults: int = 1, max_results: int = 3) -> Any:
        self.calls.append((origin, destination, departure_date, adults))
        return SimpleNamespace(offers=[
            FlightOffer("TU", "TUNISAIR", "TU752", f"{departure_date}T07:30:00", f"{departure_date}T10:45:00", "PT3H15M", 0, 850.0, "TND"),
            FlightOffer("AF", "AIR FRANCE", "AF1234", f"{departure_date}T14:00:00", f"{departure_date}T19:20:00", "PT6H20M", 1, 720.0, "TND", stops_via=["FCO"]),
            FlightOffer("TK", "TURKISH AIRLINES", "TK456", f"{departure_date}T06:00:00", f"{departure_date}T16:30:00", "PT11H30M", 1, 650.0, "TND", stops_via=["IST"]),
        ])


def orchestrator(flights: Any = None) -> AgentOrchestrator:
    from app.nlp.pipeline import get_nlp_pipeline

    tools = ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None, flight_provider=lambda: flights)
    return AgentOrchestrator(nlp=get_nlp_pipeline(), tool_registry=tools, llm=MockLLMProvider())


async def test_the_catalogue_holds_55_destinations(db_session: AsyncSession) -> None:
    active = await destination_repo.get_all_active(db_session)
    international = [d for d in active if d.slug in {"rome", "paris", "new-york", "bali", "abu-dhabi"}]
    assert len(active) == 55 and len(international) == 5, "run scripts/seed_destinations.py"


async def test_i_want_to_go_to_rome_returns_destination_info(db_session: AsyncSession) -> None:
    r = await orchestrator().process("Je veux aller à Rome", "intl-rome", db_session)
    assert r.tool_used == "get_destination_info" and r.tool_success and not r.is_out_of_domain
    assert "Rome" in r.response_text and "Colisée" in r.response_text  # the curated description, not an invention


@pytest.mark.parametrize(("message", "needle"), [("I want to visit Tokyo", "Tokyo"), ("نحب نمشي لدبي", "Dubaï"), ("Je veux aller à New York", "New York"), ("que visiter à Barcelone ?", "Barcelone")])
async def test_other_international_destinations_are_answered_from_the_catalogue(db_session: AsyncSession, message: str, needle: str) -> None:
    r = await orchestrator().process(message, f"intl-{needle}", db_session)
    assert r.tool_used == "get_destination_info" and r.tool_success, r.response_text


async def test_flight_request_shows_three_real_options_and_stores_the_route(db_session: AsyncSession) -> None:
    flights = FakeFlights()
    r = await orchestrator(flights).process("vol Tunis Paris 20 décembre 2 personnes", "intl-flight", db_session)
    assert r.tool_used == "submit_flight_inquiry" and r.tool_success
    assert flights.calls and flights.calls[0][:2] == ("TUN", "CDG") and flights.calls[0][2].endswith("-12-20") and flights.calls[0][3] == 2
    for expected in ("TUNISAIR TU752", "07:30", "10:45", "850 TND", "AIR FRANCE AF1234", "FCO", "TURKISH AIRLINES TK456", "650 TND", "direct"):
        assert expected in r.response_text, (expected, r.response_text)
    assert "conseiller" in r.response_text and "2 voyageur" in r.response_text  # prices are for the whole party
    conversation = await conversation_repo.get_by_session_id(db_session, "intl-flight")
    stored = await inquiry_repo.list_by_conversation(db_session, conversation.id)  # type: ignore[union-attr]
    assert len(stored) == 1 and stored[0].destination == "Tunis → Paris" and stored[0].travelers == 2


async def test_flight_request_without_amadeus_still_records_the_inquiry(db_session: AsyncSession) -> None:
    r = await orchestrator(None).process("vol Tunis Paris 20 décembre 2 personnes", "intl-flight-none", db_session)
    assert r.tool_success and "réf" in r.response_text and "TUNISAIR" not in r.response_text
