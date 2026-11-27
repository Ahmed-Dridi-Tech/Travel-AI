"""Human-in-the-loop approval: the agent records inquiries as pending_approval, an agent of the agency decides."""

import uuid
from collections.abc import AsyncIterator
from datetime import date
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tool_registry import ToolRegistry
from app.database.models import Conversation, Inquiry, InquiryStatusEnum, InquiryTypeEnum
from app.database.repositories import inquiry_repo
from app.database.session import get_db
from app.integrations.amadeus import FlightOffer
from app.nlp.entity_extractor import DateEntity, EntityResult
from app.nlp.intent_classifier import PROJECT_ROOT

_MODELS = PROJECT_ROOT / "data" / "models"
needs_models = pytest.mark.skipif(
    not (_MODELS / "intent_classifier.pkl").exists() or not (_MODELS / "lid.176.bin").exists(),
    reason="run scripts/download_models.py and scripts/train_intent.py first",
)


@pytest_asyncio.fixture
async def client(db_session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    from app.main import create_app

    app = create_app()

    async def override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db] = override_db
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest_asyncio.fixture
async def conversation(db_session: AsyncSession) -> Conversation:
    conv = Conversation(session_id=f"approval-{uuid.uuid4()}", language="fr")
    db_session.add(conv)
    await db_session.flush()
    return conv


async def make_inquiry(
    db: AsyncSession, conv: Conversation, status: InquiryStatusEnum = InquiryStatusEnum.PENDING_APPROVAL,
    kind: InquiryTypeEnum = InquiryTypeEnum.FLIGHT, destination: str | None = "Tunis → Paris", **extra: Any,
) -> Inquiry:
    return await inquiry_repo.create(
        db, conversation_id=conv.id, inquiry_type=kind, destination=destination, language="fr",
        raw_message="je cherche un vol pas cher", status=status, travelers=2, departure_date=date(2099, 12, 20), **extra,
    )


class FakeFlights:
    async def search_flights(self, origin: str, destination: str, departure_date: str, adults: int = 1, max_results: int = 3) -> Any:
        d = departure_date
        return SimpleNamespace(offers=[
            FlightOffer("AF", "AIR FRANCE", "AF1234", f"{d}T14:00:00", f"{d}T19:20:00", "PT6H20M", 1, 720.0, "TND", stops_via=["FCO"]),
            FlightOffer("TU", "TUNISAIR", "TU752", f"{d}T07:30:00", f"{d}T10:45:00", "PT3H15M", 0, 850.0, "TND"),
            FlightOffer("TK", "TURKISH AIRLINES", "TK456", f"{d}T06:00:00", f"{d}T16:30:00", "PT11H30M", 1, 650.0, "TND", stops_via=["IST"]),
        ])


def registry(flights: Any = None) -> ToolRegistry:
    return ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None, flight_provider=lambda: flights)


# ------------------------------------------------------------------ creation by the agent
async def test_create_pending_approval_inquiry(db_session: AsyncSession, conversation: Conversation) -> None:
    entities = EntityResult(
        destinations=["tunis", "raw:Paris"], origin="tunis", flight_destination="raw:Paris", travelers=2, budget="1500 TND",
        dates=[DateEntity("du 20 au 27 décembre 2099", "2099-12-20/2099-12-27", "range")],
    )
    result = await registry(FakeFlights()).execute("flight_inquiry", entities, str(conversation.id), db_session, message="vol Tunis Paris")
    assert result.success and result.data["inquiry_status"] == "pending_approval"
    stored = (await inquiry_repo.list_by_conversation(db_session, conversation.id))[0]
    assert stored.status == InquiryStatusEnum.PENDING_APPROVAL
    assert stored.agent_summary == "Client demande un vol Tunis → Paris, 2099-12-20–2099-12-27, 2 pers., budget : 1500 TND"
    assert stored.agent_recommendation == "TK456 (TURKISH AIRLINES) · 06:00→16:30 · 650 TND au total pour 2 pers."  # the cheapest option
    assert stored.approved_at is None and stored.approved_by is None


async def test_hotel_inquiry_is_pending_approval_without_recommendation(db_session: AsyncSession, conversation: Conversation) -> None:
    entities = EntityResult(destinations=["sousse"], travelers=3)
    await registry(FakeFlights()).execute("hotel_inquiry", entities, str(conversation.id), db_session, message="hotel sousse")
    stored = (await inquiry_repo.list_by_conversation(db_session, conversation.id))[0]
    assert stored.status == InquiryStatusEnum.PENDING_APPROVAL and stored.agent_recommendation is None
    assert stored.agent_summary == "Client demande un hôtel à Sousse, dates à préciser, 3 pers., budget : non précisé"


@needs_models
async def test_chat_reports_the_pending_approval_status(client: httpx.AsyncClient) -> None:
    from app.agent.orchestrator import AgentOrchestrator
    from app.api.routes.chat import get_orchestrator
    from app.integrations.llm.mock import MockLLMProvider
    from app.main import create_app
    from app.nlp.pipeline import get_nlp_pipeline

    app = client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_orchestrator] = lambda: AgentOrchestrator(
        nlp=get_nlp_pipeline(), tool_registry=registry(), llm=MockLLMProvider()
    )
    sid = f"approval-chat-{uuid.uuid4()}"
    chat = (await client.post("/api/v1/chat", json={"session_id": sid, "message": "vol Tunis Paris 20 décembre 2 personnes"})).json()
    assert chat["tool_used"] == "submit_flight_inquiry" and chat["inquiry_status"] == "pending_approval"
    weather = (await client.post("/api/v1/chat", json={"session_id": sid, "message": "météo Djerba"})).json()
    assert weather["inquiry_status"] is None
    listed = (await client.get("/api/v1/inquiries?status=pending_approval&limit=100")).json()
    mine = next(i for i in listed if i["raw_message"] == "vol Tunis Paris 20 décembre 2 personnes")
    assert (mine["origin"], mine["destination"], mine["travelers"]) == ("Tunis", "Paris", 2)
    assert create_app  # imported only to make sure the factory still builds


# ------------------------------------------------------------------ listing
async def test_list_pending_approvals(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    waiting = await make_inquiry(db_session, conversation, agent_summary="Client demande un vol", agent_recommendation="TU752 · 850 TND")
    hotel = await make_inquiry(db_session, conversation, kind=InquiryTypeEnum.HOTEL, destination="Sousse")
    await make_inquiry(db_session, conversation, status=InquiryStatusEnum.APPROVED)
    await make_inquiry(db_session, conversation, status=InquiryStatusEnum.REJECTED)
    await make_inquiry(db_session, conversation, status=InquiryStatusEnum.PENDING)

    r = await client.get("/api/v1/inquiries?status=pending_approval&limit=100")
    assert r.status_code == 200
    rows = r.json()
    assert {x["status"] for x in rows} == {"pending_approval"}  # only the ones awaiting a decision
    by_id = {x["id"]: x for x in rows}
    assert {str(waiting.id), str(hotel.id)} <= set(by_id)
    flight = by_id[str(waiting.id)]
    assert flight["inquiry_type"] == "flight" and flight["origin"] == "Tunis" and flight["destination"] == "Paris"
    assert flight["agent_summary"] == "Client demande un vol" and flight["agent_recommendation"] == "TU752 · 850 TND"
    assert flight["departure_date"] == "2099-12-20" and flight["travelers"] == 2 and flight["language"] == "fr"
    assert flight["raw_message"] == "je cherche un vol pas cher" and flight["created_at"]
    assert by_id[str(hotel.id)]["origin"] is None and by_id[str(hotel.id)]["destination"] == "Sousse"
    created = [x["created_at"] for x in rows]
    assert created == sorted(created, reverse=True)  # newest first


async def test_list_filters_limit_and_validation(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    for _ in range(3):
        await make_inquiry(db_session, conversation)
    assert len((await client.get("/api/v1/inquiries?status=pending_approval&limit=2")).json()) == 2
    everything = {x["status"] for x in (await client.get("/api/v1/inquiries?limit=100")).json()}
    assert "pending_approval" in everything
    assert (await client.get("/api/v1/inquiries?status=bogus")).status_code == 422
    assert (await client.get("/api/v1/inquiries?limit=0")).status_code == 422
    assert (await client.get("/api/v1/inquiries?limit=101")).status_code == 422


# ------------------------------------------------------------------ decisions
async def test_approve_inquiry(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    inquiry = await make_inquiry(db_session, conversation)
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={"notes": "Confirmed TU752, seat 14A", "approved_by": "Agent Sarra"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "approved" and body["approved_by"] == "Agent Sarra" and body["approval_notes"] == "Confirmed TU752, seat 14A"
    assert body["approved_at"] is not None
    await db_session.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.APPROVED and inquiry.approved_at is not None
    waiting = {x["id"] for x in (await client.get("/api/v1/inquiries?status=pending_approval&limit=100")).json()}
    assert str(inquiry.id) not in waiting  # the card disappears from the dashboard


async def test_reject_inquiry(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    inquiry = await make_inquiry(db_session, conversation)
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/reject", json={"notes": "No availability on that date"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert r.json()["approval_notes"] == "No availability on that date" and r.json()["approved_at"] is not None
    await db_session.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.REJECTED


async def test_approve_without_a_body_is_allowed_and_blank_notes_are_dropped(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    inquiry = await make_inquiry(db_session, conversation)
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={"notes": "   ", "approved_by": ""})
    assert r.status_code == 200 and r.json()["approval_notes"] is None and r.json()["approved_by"] is None


async def test_a_decision_is_final(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    inquiry = await make_inquiry(db_session, conversation)
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={})).status_code == 200
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={})).status_code == 409  # no double approval
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/reject", json={})).status_code == 409  # no flipping the decision
    await db_session.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.APPROVED


async def test_legacy_pending_inquiries_can_be_decided(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    inquiry = await make_inquiry(db_session, conversation, status=InquiryStatusEnum.PENDING)
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/reject", json={})).json()["status"] == "rejected"


async def test_unknown_and_malformed_ids(client: httpx.AsyncClient) -> None:
    assert (await client.patch(f"/api/v1/inquiries/{uuid.uuid4()}/approve", json={})).status_code == 404
    assert (await client.patch("/api/v1/inquiries/not-a-uuid/reject", json={})).status_code == 422


async def test_overlong_notes_are_rejected(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    inquiry = await make_inquiry(db_session, conversation)
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={"notes": "x" * 1001})).status_code == 422
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={"approved_by": "x" * 129})).status_code == 422


async def test_generic_status_update(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    inquiry = await make_inquiry(db_session, conversation, status=InquiryStatusEnum.APPROVED, approved_by="Sarra")
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/status", json={"status": "handled", "notes": "Client called back"})
    assert r.status_code == 200 and r.json()["status"] == "handled" and r.json()["approval_notes"] == "Client called back"
    assert r.json()["approved_by"] == "Sarra"  # who approved stays on record
    only_notes = await client.patch(f"/api/v1/inquiries/{inquiry.id}/status", json={"status": "handled"})
    assert only_notes.json()["approval_notes"] == "Client called back"  # notes untouched when not sent


async def test_generic_status_can_add_notes_without_deciding(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    inquiry = await make_inquiry(db_session, conversation)
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/status", json={"status": "pending_approval", "notes": "Waiting for the client's passport"})
    assert r.json()["status"] == "pending_approval" and r.json()["approval_notes"] == "Waiting for the client's passport"
    assert r.json()["approved_at"] is None


@pytest.mark.parametrize("status", ["approved", "rejected", "bogus", ""])
async def test_generic_status_cannot_decide(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation, status: str) -> None:
    inquiry = await make_inquiry(db_session, conversation)
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/status", json={"status": status})).status_code == 422  # decisions record who decided


# ------------------------------------------------------------------ counts and protection
async def test_analytics_includes_pending_count(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    before = (await client.get("/api/v1/analytics")).json()["pending_approvals"]
    assert isinstance(before, int)
    first = await make_inquiry(db_session, conversation)
    await make_inquiry(db_session, conversation)
    await make_inquiry(db_session, conversation, status=InquiryStatusEnum.APPROVED)  # decided ones do not count
    assert (await client.get("/api/v1/analytics")).json()["pending_approvals"] == before + 2
    assert (await client.get("/api/v1/inquiries/pending-count")).json() == {"pending_approvals": before + 2}
    await client.patch(f"/api/v1/inquiries/{first.id}/approve", json={})
    assert (await client.get("/api/v1/analytics")).json()["pending_approvals"] == before + 1


async def test_inquiry_endpoints_require_the_agency_key_when_one_is_set(
    client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import get_settings

    monkeypatch.setenv("ANALYTICS_API_KEY", "agency-secret")
    get_settings.cache_clear()
    inquiry = await make_inquiry(db_session, conversation)
    for method, path in [("GET", "/api/v1/inquiries"), ("GET", "/api/v1/inquiries/pending-count"),
                         ("PATCH", f"/api/v1/inquiries/{inquiry.id}/approve"), ("PATCH", f"/api/v1/inquiries/{inquiry.id}/reject"),
                         ("PATCH", f"/api/v1/inquiries/{inquiry.id}/status")]:
        assert (await client.request(method, path, json={"status": "handled"})).status_code == 401, path
        assert (await client.request(method, path, json={"status": "handled"}, headers={"X-API-Key": "wrong"})).status_code == 401, path
    await db_session.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.PENDING_APPROVAL  # nothing changed
    ok = await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={}, headers={"X-API-Key": "agency-secret"})
    assert ok.status_code == 200


# ------------------------------------------------------------------ terminal states cannot be reopened
@pytest.mark.parametrize("terminal", ["approved", "rejected", "closed", "handled"])
@pytest.mark.parametrize("target", ["pending", "pending_approval"])
async def test_terminal_inquiry_cannot_be_reopened(
    client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation, terminal: str, target: str,
) -> None:
    inquiry = await make_inquiry(db_session, conversation, status=InquiryStatusEnum(terminal))
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/status", json={"status": target, "notes": "try again"})
    assert r.status_code == 409
    assert r.json()["detail"] == "Inquiry is already in a terminal state and cannot be reopened."
    await db_session.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum(terminal) and inquiry.approval_notes is None  # nothing changed


async def test_double_approval_through_status_reset_is_blocked(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    inquiry = await make_inquiry(db_session, conversation)
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={})).status_code == 200
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/status", json={"status": "pending_approval"})).status_code == 409
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={})).status_code == 409  # still decided: no second WhatsApp
