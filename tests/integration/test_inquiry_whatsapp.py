"""WhatsApp confirmation when an inquiry is approved (Twilio mocked), and the phone number captured in the chat."""

import uuid
from datetime import date
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Conversation, InquiryStatusEnum
from tests.integration.test_inquiry_approval import (  # noqa: F401  (fixtures are imported on purpose)
    client,
    conversation,
    make_inquiry,
    needs_models,
    registry,
)


class FakeWhatsApp:
    def __init__(self, result: bool = True, error: Exception | None = None) -> None:
        self.result, self.error, self.calls = result, error, []

    async def send_confirmation(self, **kwargs: Any) -> bool:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.result


def use_whatsapp(client: httpx.AsyncClient, service: Any) -> None:
    from app.api.routes.inquiries import get_whatsapp

    client._transport.app.dependency_overrides[get_whatsapp] = lambda: service  # type: ignore[attr-defined]


async def test_approve_sends_the_whatsapp_confirmation(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    fake = FakeWhatsApp()
    use_whatsapp(client, fake)
    inquiry = await make_inquiry(db_session, conversation, customer_phone="+21699123456")
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={"notes": "Confirmed TU752", "approved_by": "Sarra"})
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["whatsapp"] == "sent"
    assert r.json()["customer_phone"] == "+21699123456"
    (call,) = fake.calls
    assert call["to_phone"] == "+21699123456" and call["inquiry_type"] == "flight" and call["language"] == "fr"
    assert call["reference"] == str(inquiry.id)[:8].upper()
    assert call["details"] == {"origin": "Tunis", "destination": "Paris", "departure_date": date(2099, 12, 20), "return_date": None, "travelers": 2}
    assert "Confirmed TU752" not in str(call)  # the internal notes stay internal


async def test_approve_without_a_phone_sends_nothing(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    fake = FakeWhatsApp()
    use_whatsapp(client, fake)
    inquiry = await make_inquiry(db_session, conversation)
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={})
    assert r.status_code == 200 and r.json()["whatsapp"] == "no_phone" and fake.calls == []


async def test_the_number_typed_in_the_modal_is_saved_and_used(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    fake = FakeWhatsApp()
    use_whatsapp(client, fake)
    inquiry = await make_inquiry(db_session, conversation, customer_phone="+21611111111")
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={"customer_phone": " 99 123 456 "})
    assert r.json()["customer_phone"] == "+21699123456" and r.json()["whatsapp"] == "sent"  # normalised; replaces the extracted one
    assert fake.calls[0]["to_phone"] == "+21699123456"
    await db_session.refresh(inquiry)
    assert inquiry.customer_phone == "+21699123456"


@pytest.mark.parametrize("phone", ["12345", "abc", "+216 12 345 678", "9" * 41])
async def test_an_invalid_number_is_refused_and_nothing_changes(
    client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation, phone: str
) -> None:
    fake = FakeWhatsApp()
    use_whatsapp(client, fake)
    inquiry = await make_inquiry(db_session, conversation)
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={"customer_phone": phone})).status_code == 422
    await db_session.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.PENDING_APPROVAL and fake.calls == []


@pytest.mark.parametrize("service", [FakeWhatsApp(result=False), FakeWhatsApp(error=RuntimeError("twilio is down"))], ids=["refused", "raises"])
async def test_a_failed_whatsapp_never_fails_the_approval(
    client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation, service: FakeWhatsApp
) -> None:
    use_whatsapp(client, service)
    inquiry = await make_inquiry(db_session, conversation, customer_phone="+21699123456")
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={})
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["whatsapp"] == "failed"
    await db_session.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.APPROVED and inquiry.approved_at is not None


async def test_approve_without_twilio_configured(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    use_whatsapp(client, None)
    inquiry = await make_inquiry(db_session, conversation, customer_phone="+21699123456")
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={})
    assert r.status_code == 200 and r.json()["status"] == "approved" and r.json()["whatsapp"] == "not_configured"


async def test_a_second_approval_never_sends_a_second_message(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    fake = FakeWhatsApp()
    use_whatsapp(client, fake)
    inquiry = await make_inquiry(db_session, conversation, customer_phone="+21699123456")
    await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={})
    assert (await client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", json={})).status_code == 409
    assert len(fake.calls) == 1


async def test_rejecting_sends_no_whatsapp(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    fake = FakeWhatsApp()
    use_whatsapp(client, fake)
    inquiry = await make_inquiry(db_session, conversation, customer_phone="+21699123456")
    r = await client.patch(f"/api/v1/inquiries/{inquiry.id}/reject", json={"notes": "No availability"})
    assert r.status_code == 200 and "whatsapp" not in r.json() and fake.calls == []


async def test_pending_inquiries_list_the_customer_phone(client: httpx.AsyncClient, db_session: AsyncSession, conversation: Conversation) -> None:
    inquiry = await make_inquiry(db_session, conversation, customer_phone="+21699123456")
    rows = (await client.get("/api/v1/inquiries?status=pending_approval&limit=100")).json()
    assert next(x for x in rows if x["id"] == str(inquiry.id))["customer_phone"] == "+21699123456"


# ------------------------------------------------------------------ the demo flow: the phone given in the conversation
def _chat_with_real_nlp(client: httpx.AsyncClient) -> None:
    from app.agent.orchestrator import AgentOrchestrator
    from app.api.routes.chat import get_orchestrator
    from app.integrations.llm.mock import MockLLMProvider
    from app.nlp.pipeline import get_nlp_pipeline

    orchestrator = AgentOrchestrator(nlp=get_nlp_pipeline(), tool_registry=registry(), llm=MockLLMProvider())
    client._transport.app.dependency_overrides[get_orchestrator] = lambda: orchestrator  # type: ignore[attr-defined]


@needs_models
async def test_phone_given_in_the_message_is_stored_on_the_inquiry(client: httpx.AsyncClient) -> None:
    _chat_with_real_nlp(client)
    message = "vol Tunis Paris 20 décembre 2 personnes, mon numéro c'est 99123456"
    chat = (await client.post("/api/v1/chat", json={"session_id": f"wa-phone-{uuid.uuid4()}", "message": message})).json()
    assert chat["tool_used"] == "submit_flight_inquiry" and chat["inquiry_status"] == "pending_approval"
    rows = (await client.get("/api/v1/inquiries?status=pending_approval&limit=100")).json()
    mine = next(i for i in rows if i["raw_message"] == message)
    assert mine["customer_phone"] == "+21699123456" and (mine["origin"], mine["destination"], mine["travelers"]) == ("Tunis", "Paris", 2)


@needs_models
async def test_a_number_given_earlier_in_the_session_reaches_the_inquiry(client: httpx.AsyncClient) -> None:
    _chat_with_real_nlp(client)
    sid = f"wa-phone-late-{uuid.uuid4()}"
    await client.post("/api/v1/chat", json={"session_id": sid, "message": "météo Djerba, mon numéro c'est +216 98 765 432"})
    message = "je cherche un vol Tunis Rome 12 janvier pour 1 personne"
    await client.post("/api/v1/chat", json={"session_id": sid, "message": message})
    rows = (await client.get("/api/v1/inquiries?status=pending_approval&limit=100")).json()
    assert next(i for i in rows if i["raw_message"] == message)["customer_phone"] == "+21698765432"
