"""Phase 5: the AI pause on takeover, the WhatsApp provider abstraction (log / Twilio / BuzzBip), the calendar stub, and the hospitality and
healthcare industry packs (their tools, the symptom triage, and the agent versions that run them).

No network, no real key, no language model: HTTP is a mock transport, the keys are fakes, and wherever medical text is concerned the language
model is replaced by one that fails the test if it is ever called."""

import base64
import logging
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import AgentOrchestrator
from app.agent.prompts import PAUSED_MESSAGES
from app.agent.tool_registry import HEALTHCARE_TOOLS, INTENT_TO_TOOL, TOOL_REGISTRY, ToolRegistry
from app.api.routes.chat import get_orchestrator
from app.core.config import get_settings
from app.database.models import AgentVersion, Inquiry, InquiryStatusEnum, InquiryTypeEnum, OutboxEvent, RoleEnum, SenderTypeEnum, WorkflowDefinition
from app.database.models.base import utcnow
from app.industry_packs import IndustryPack, get_pack, list_packs, register_pack
from app.industry_packs.healthcare import messages, tools as clinic
from app.industry_packs.healthcare.routing import fold, route_intent, urgency_of
from app.industry_packs.registry import effective_instructions, effective_language_config, effective_tool_config
from app.integrations.calendar import factory as calendar_factory
from app.integrations.calendar.base import CalendarProvider
from app.integrations.calendar.google_calendar import GoogleCalendarProvider
from app.integrations.calendar.log_provider import LogProvider as CalendarLog
from app.integrations.llm.base import BaseLLMProvider, LLMMessage, LLMResponse
from app.integrations.llm.mock import MockLLMProvider
from app.integrations.whatsapp_providers import WhatsAppProviderError, factory as wa_factory, get_whatsapp_provider
from app.integrations.whatsapp_providers import buzzbip_provider, twilio_provider
from app.integrations.whatsapp_providers.base import MAX_ERROR_BODY_CHARS, WhatsAppProvider, scrub
from app.integrations.whatsapp_providers.buzzbip_provider import BuzzBipProvider
from app.integrations.whatsapp_providers.log_provider import LogProvider
from app.integrations.whatsapp_providers.templates import render_template
from app.integrations.whatsapp_providers.twilio_provider import TwilioProvider
from app.services import conversation_service as svc
from app.services import workflow_actions
from app.services.agent_service import agent_service
from app.services.workflow_actions import PermanentError
from app.workers.outbox_processor import OutboxProcessor
from tests.auth_helpers import Account, api, register  # noqa: F401  (fixture)
from tests.integration.test_agent_api import CONFIG, add_member, new_agent
from tests.knowledge_helpers import new_org
from tests.test_phase3 import factory_for, world  # noqa: F401  (fixture)
from tests.test_phase4 import Shop, new_user, shop, thread  # noqa: F401  (fixture)
from tests.unit.test_hotel_flow import needs_models

ROOT = Path(__file__).resolve().parents[1]
FAKE_TOKEN, FAKE_SID, FAKE_KEY = "fake-twilio-token-abc123", "ACfake00000000000000000000000000", "bb_live_fake_key_987654"


# ------------------------------------------------------------------ helpers
class ExplodingNLP:
    """The NLP pipeline of an orchestrator that must not use it."""

    def analyze(self, text: str) -> Any:
        raise AssertionError("the NLP pipeline must not run")


class ExplodingLLM(BaseLLMProvider):
    """A language model that fails the test the moment it is asked anything."""

    def get_model_name(self) -> str:
        return "exploding"

    async def complete(self, messages: list[LLMMessage], system_prompt: str | None = None, max_tokens: int = 500, temperature: float = 0.3) -> LLMResponse:
        raise AssertionError("the language model must not be called")


class SpyLLM(MockLLMProvider):
    def __init__(self) -> None:
        self.prompts: list[str | None] = []

    async def complete(self, messages: list[LLMMessage], system_prompt: str | None = None, max_tokens: int = 500, temperature: float = 0.3) -> LLMResponse:
        self.prompts.append(system_prompt)
        return await super().complete(messages, system_prompt, max_tokens, temperature)


def no_tools() -> ToolRegistry:
    return ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None, flight_provider=lambda: None, hotel_provider=lambda: None)


def quiet_orchestrator(**kwargs: Any) -> AgentOrchestrator:
    """An orchestrator that fails the test if it reaches the NLP pipeline or the language model."""
    return AgentOrchestrator(nlp=ExplodingNLP(), tool_registry=no_tools(), llm=ExplodingLLM(), require_contact=False, **kwargs)


def real_orchestrator(llm: BaseLLMProvider | None = None, *, require_contact: bool = False) -> AgentOrchestrator:
    from app.nlp.pipeline import get_nlp_pipeline

    return AgentOrchestrator(nlp=get_nlp_pipeline(), tool_registry=no_tools(), llm=llm or MockLLMProvider(), require_contact=require_contact)


def agent_version(pack: str | None, org_id: uuid.UUID, *, tools: list[str] | None = None, instructions: str = "Instructions de test", language: dict[str, Any] | None = None) -> AgentVersion:
    return AgentVersion(
        agent_id=uuid.uuid4(), organization_id=org_id, version_number=1, instructions=instructions, language_config=language or {},
        tool_config={"enabled_tools": tools} if tools else {}, memory_config={}, knowledge_base_ids=[], industry_pack=pack,
    )


async def paused_chat(shop: Shop, language: str = "fr") -> Any:
    """A chat session whose conversation a human agent has taken over (the assistant is paused in it)."""
    chat = await shop.chat((RoleEnum.USER, "Je cherche un hôtel"))
    chat.language = language
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry(chat)).id)
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, (await new_user(shop.db, shop.org_id, name="Sarra")).id)
    return chat, conversation


def mock_httpx(monkeypatch: pytest.MonkeyPatch, handler: Any) -> list[httpx.Request]:
    """Every httpx.AsyncClient a provider creates talks to `handler` instead of the network; returns the requests it saw."""
    seen: list[httpx.Request] = []
    real = httpx.AsyncClient

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: real(transport=httpx.MockTransport(answer), **kwargs))
    return seen


def set_env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for name, value in values.items():
        monkeypatch.setenv(name.upper(), value)
    get_settings.cache_clear()


# ================================================================== AI pause
async def test_takeover_pauses_the_assistant_and_says_so_in_french(shop: Shop) -> None:
    chat, conversation = await paused_chat(shop)
    assert conversation.ai_paused is True
    events = [m.content for m in await thread(shop.db, conversation) if m.sender_type == SenderTypeEnum.SYSTEM]
    assert events[-1] == "Un agent humain a pris en charge cette conversation. L'assistant IA est mis en pause."


async def test_a_new_inbox_conversation_is_not_paused(shop: Shop) -> None:
    assert (await shop.conversation()).ai_paused is False


async def test_assigning_a_conversation_does_not_pause_the_assistant(shop: Shop) -> None:
    conversation = await shop.conversation()
    await svc.assign_conversation(shop.db, shop.org_id, conversation.id, (await new_user(shop.db, shop.org_id)).id)
    assert conversation.ai_paused is False  # only a takeover (a person answering) silences it


async def test_a_second_takeover_does_not_write_the_pause_twice(shop: Shop) -> None:
    chat, conversation = await paused_chat(shop)
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, (await new_user(shop.db, shop.org_id)).id)
    paused = [m for m in await thread(shop.db, conversation) if m.content == svc.AI_PAUSED_EVENT]
    assert len(paused) == 1


async def test_resuming_gives_the_conversation_back_and_says_so(shop: Shop) -> None:
    chat, conversation = await paused_chat(shop)
    await svc.resume_ai(shop.db, shop.org_id, conversation.id)
    assert conversation.ai_paused is False
    assert (await thread(shop.db, conversation))[-1].content == "L'assistant IA a repris."
    assert await svc.is_ai_paused(shop.db, shop.org_id, chat.session_id) is False


async def test_resuming_a_conversation_that_is_not_paused_changes_nothing(shop: Shop) -> None:
    conversation = await shop.conversation()
    before = len(await thread(shop.db, conversation))
    await svc.resume_ai(shop.db, shop.org_id, conversation.id)
    assert len(await thread(shop.db, conversation)) == before and conversation.ai_paused is False


async def test_resolving_a_conversation_gives_it_back_to_the_assistant(shop: Shop) -> None:
    chat, conversation = await paused_chat(shop)
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)
    assert conversation.ai_paused is False and await svc.is_ai_paused(shop.db, shop.org_id, chat.session_id) is False


async def test_is_ai_paused_is_per_organization_and_per_session(shop: Shop) -> None:
    chat, _ = await paused_chat(shop)
    assert await svc.is_ai_paused(shop.db, shop.org_id, chat.session_id) is True
    assert await svc.is_ai_paused(shop.db, shop.org_id, "some-other-session") is False
    assert await svc.is_ai_paused(shop.db, await new_org(shop.db), chat.session_id) is False  # the same session id in another organization


async def test_a_paused_conversation_answers_with_the_fixed_message_and_nothing_else(shop: Shop) -> None:
    chat, _ = await paused_chat(shop)
    reply = await quiet_orchestrator().process("Allô ? Il y a quelqu'un ?", chat.session_id, shop.db, org_id=shop.org_id)  # NLP and LLM would fail the test
    assert reply.response_text == "Un agent de notre équipe prend en charge votre demande. Vous serez contacté(e) très prochainement."
    assert (reply.intent, reply.tool_used, reply.llm_tokens_used, reply.is_out_of_domain, reply.language) == ("human_takeover", "none", 0, False, "fr")


@pytest.mark.parametrize(
    ("language", "expected"),
    [("fr", "fr"), ("en", "en"), ("ar", "ar"), ("tun_ar", "ar"), ("tun_lat", "fr"), ("unknown", "fr")],
)
async def test_the_fixed_message_follows_the_conversations_language(shop: Shop, language: str, expected: str) -> None:
    chat, _ = await paused_chat(shop, language)
    reply = await quiet_orchestrator().process("hello", chat.session_id, shop.db, org_id=shop.org_id)
    assert reply.response_text == PAUSED_MESSAGES[expected]


def test_the_three_fixed_messages_are_the_ones_of_the_brief() -> None:
    assert PAUSED_MESSAGES == {
        "fr": "Un agent de notre équipe prend en charge votre demande. Vous serez contacté(e) très prochainement.",
        "en": "A member of our team has taken over your request. You will be contacted very soon.",
        "ar": "سيتولى أحد أعضاء فريقنا طلبك. سيتم التواصل معك قريباً.",
    }


async def test_the_customers_message_is_still_stored_and_reaches_the_agent(shop: Shop) -> None:
    from app.database.models import Message

    chat, conversation = await paused_chat(shop)
    await quiet_orchestrator().process("Je rappelle que je suis disponible après 18h", chat.session_id, shop.db, org_id=shop.org_id)
    stored = (await shop.db.execute(select(Message.role, Message.content).where(Message.conversation_id == chat.id).order_by(Message.created_at))).all()
    assert stored[-2] == (RoleEnum.USER, "Je rappelle que je suis disponible après 18h") and stored[-1][0] == RoleEnum.ASSISTANT
    thread_texts = [(m.sender_type, m.content) for m in await thread(shop.db, conversation)]
    assert (SenderTypeEnum.CUSTOMER, "Je rappelle que je suis disponible après 18h") in thread_texts  # the agent reads it in the inbox
    assert (SenderTypeEnum.AI, PAUSED_MESSAGES["fr"]) in thread_texts


async def test_a_session_without_an_inbox_conversation_is_not_paused(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "bonjour"))
    assert await svc.is_ai_paused(shop.db, shop.org_id, chat.session_id) is False
    assert await AgentOrchestrator._ai_paused(shop.db, shop.org_id, chat.session_id) is False


async def test_the_pause_check_fails_open(shop: Shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(svc, "is_ai_paused", AsyncMock(side_effect=RuntimeError("down")))
    with caplog.at_level(logging.ERROR):
        assert await AgentOrchestrator._ai_paused(shop.db, shop.org_id, "x") is False  # the customer is answered rather than ignored
    assert "Could not check whether the assistant is paused" in caplog.text


@needs_models
async def test_after_resuming_the_assistant_answers_again(shop: Shop) -> None:
    chat, conversation = await paused_chat(shop)
    orch = real_orchestrator()
    paused = await orch.process("quel temps fait-il à Djerba ?", chat.session_id, shop.db, org_id=shop.org_id)
    assert paused.response_text == PAUSED_MESSAGES["fr"]
    await svc.resume_ai(shop.db, shop.org_id, conversation.id)
    answered = await orch.process("quel temps fait-il à Djerba ?", chat.session_id, shop.db, org_id=shop.org_id)
    assert answered.response_text != PAUSED_MESSAGES["fr"] and answered.tool_used == "get_weather"


async def test_the_chat_endpoint_returns_the_fixed_message_in_the_usual_shape(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    from app.schemas.chat import ChatResponse

    owner = await register(api)
    shop = Shop(db_session, uuid.UUID(owner.org_id))
    chat, _ = await paused_chat(shop, "en")
    api._transport.app.dependency_overrides[get_orchestrator] = lambda: quiet_orchestrator()  # type: ignore[attr-defined]
    r = await api.post("/api/v1/chat", headers=owner.headers, json={"session_id": chat.session_id, "message": "hello?"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == set(ChatResponse.model_fields)  # exactly the existing response schema
    assert body["response"] == PAUSED_MESSAGES["en"] and body["intent"] == "human_takeover" and body["llm_tokens_used"] == 0 and body["language"] == "en"
    ChatResponse.model_validate(body)


async def test_resume_ai_over_http(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator = await add_member(db_session, api, owner, "operator")
    shop = Shop(db_session, uuid.UUID(owner.org_id))
    chat, conversation = await paused_chat(shop)
    url = f"/api/v1/organizations/{owner.org_id}/conversations/{conversation.id}"
    assert (await api.get(url, headers=owner.headers)).json()["ai_paused"] is True
    r = await api.post(f"{url}/resume-ai", headers=operator.headers)
    assert r.status_code == 200, r.text
    assert r.json()["ai_paused"] is False and r.json()["id"] == str(conversation.id)
    assert (await api.get(url, headers=owner.headers)).json()["ai_paused"] is False


async def test_resume_ai_needs_an_operator_and_the_right_organization(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, b = await register(api), await register(api)
    viewer = await add_member(db_session, api, a, "viewer")
    chat, conversation = await paused_chat(Shop(db_session, uuid.UUID(a.org_id)))
    url = f"/api/v1/organizations/{a.org_id}/conversations/{conversation.id}/resume-ai"
    assert (await api.post(url, headers=viewer.headers)).status_code == 403
    assert (await api.post(url)).status_code == 401
    assert (await api.post(url, headers=b.headers)).status_code == 403  # B is not a member of A
    assert (await api.post(f"/api/v1/organizations/{b.org_id}/conversations/{conversation.id}/resume-ai", headers=b.headers)).status_code == 404
    await db_session.refresh(conversation)
    assert conversation.ai_paused is True  # none of the refused calls changed it


async def test_takeover_over_http_pauses_the_assistant(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    shop = Shop(db_session, uuid.UUID(owner.org_id))
    conversation = await shop.conversation()
    r = await api.post(f"/api/v1/organizations/{owner.org_id}/conversations/{conversation.id}/takeover", headers=owner.headers)
    assert r.status_code == 200 and r.json()["ai_paused"] is True


# ================================================================== WhatsApp: the log provider, templates, scrubbing
async def test_the_log_provider_logs_and_sends_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="app.integrations.whatsapp_providers.log_provider"):
        assert await LogProvider().send_message("+21655123456", "Bonjour Ahmed, votre dossier est prêt") == {"status": "logged"}
        assert await LogProvider().send_template("+21655123456", "booking_confirmed", {"reference": "AB12"}) == {"status": "logged"}
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "***3456" in text and "+21655123456" not in text and "Bonjour Ahmed" not in text and "booking_confirmed" in text  # the number masked, the text left out
    assert LogProvider().provider_name == "log"


def test_every_provider_has_a_name_and_the_interface() -> None:
    assert {p().provider_name for p in (LogProvider, TwilioProvider, BuzzBipProvider)} == {"log", "twilio", "buzzbip"}
    assert all(issubclass(p, WhatsAppProvider) for p in (LogProvider, TwilioProvider, BuzzBipProvider))
    with pytest.raises(TypeError):
        WhatsAppProvider()  # type: ignore[abstract]


def test_scrub_hides_secrets_and_cuts_long_text() -> None:
    assert scrub("key=SECRET123 failed", "SECRET123") == "key=*** failed"
    assert scrub("a   b\n c") == "a b c"
    long = scrub("x" * 5000)
    assert len(long) == MAX_ERROR_BODY_CHARS and long.endswith("…")
    assert scrub("nothing secret", None, "") == "nothing secret"


@pytest.mark.parametrize(
    ("name", "language", "expected"),
    [
        ("booking_confirmed", "fr", "Votre demande (AB12) est confirmée."), ("booking_confirmed", "en", "Your request (AB12) is confirmed."),
        ("booking_confirmed", "ar", "تم تأكيد طلبك (AB12)."), ("booking_rejected", "tun_lat", "Nous sommes désolés : votre demande (AB12)"),
    ],
)
def test_the_templates_are_written_in_the_customers_language(name: str, language: str, expected: str) -> None:
    assert expected in render_template(name, {"reference": "AB12", "language": language})


def test_a_template_without_a_reference_has_no_empty_brackets_and_an_unknown_one_is_not_lost() -> None:
    assert "()" not in render_template("booking_confirmed", {}) and "( )" not in render_template("reminder", None)
    assert render_template("loyalty_offer", {"points": 120, "language": "fr"}) == "loyalty_offer: points=120"
    assert render_template("loyalty_offer", None) == "loyalty_offer"


# ================================================================== WhatsApp: Twilio
def twilio_env(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, twilio_account_sid=FAKE_SID, twilio_auth_token=FAKE_TOKEN, twilio_whatsapp_from="whatsapp:+14155238886")


async def test_twilio_posts_the_message_to_its_rest_api(monkeypatch: pytest.MonkeyPatch) -> None:
    twilio_env(monkeypatch)
    seen = mock_httpx(monkeypatch, lambda request: httpx.Response(201, json={"sid": "SM123", "status": "queued"}))
    result = await TwilioProvider().send_message("+21655123456", "Bonjour")
    assert result == {"sid": "SM123", "status": "queued"}
    (request,) = seen
    assert str(request.url) == f"https://api.twilio.com/2010-04-01/Accounts/{FAKE_SID}/Messages.json"
    form = dict(pair.split("=", 1) for pair in request.content.decode().split("&"))
    assert form["Body"] == "Bonjour" and form["From"] == "whatsapp%3A%2B14155238886" and form["To"] == "whatsapp%3A%2B21655123456"
    assert request.headers["authorization"] == "Basic " + base64.b64encode(f"{FAKE_SID}:{FAKE_TOKEN}".encode()).decode()


async def test_twilio_raises_a_provider_error_on_http_400(monkeypatch: pytest.MonkeyPatch) -> None:
    twilio_env(monkeypatch)
    mock_httpx(monkeypatch, lambda request: httpx.Response(400, json={"code": 63007, "message": "Channel not found"}))
    with pytest.raises(WhatsAppProviderError) as caught:
        await TwilioProvider().send_message("+21655123456", "Bonjour")
    assert caught.value.status_code == 400 and "HTTP 400" in str(caught.value) and "Channel not found" in str(caught.value)


async def test_a_twilio_error_never_carries_the_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    twilio_env(monkeypatch)
    mock_httpx(monkeypatch, lambda request: httpx.Response(401, text=f"bad credentials {FAKE_SID}:{FAKE_TOKEN}"))  # a provider that echoes them back
    with pytest.raises(WhatsAppProviderError) as caught:
        await TwilioProvider().send_message("+21655123456", "Bonjour")
    assert FAKE_TOKEN not in str(caught.value) and FAKE_SID not in str(caught.value) and "***" in str(caught.value)


async def test_twilio_without_credentials_or_with_a_bad_number_is_refused_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, twilio_account_sid="", twilio_auth_token="")
    seen = mock_httpx(monkeypatch, lambda request: httpx.Response(201, json={}))
    with pytest.raises(WhatsAppProviderError, match="not configured"):
        await TwilioProvider().send_message("+21655123456", "x")
    twilio_env(monkeypatch)
    with pytest.raises(WhatsAppProviderError, match="not valid"):
        await TwilioProvider().send_message("not a number", "x")
    assert seen == []


async def test_twilio_network_failure_is_a_provider_error_without_details(monkeypatch: pytest.MonkeyPatch) -> None:
    twilio_env(monkeypatch)

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    mock_httpx(monkeypatch, down)
    with pytest.raises(WhatsAppProviderError, match="could not be reached") as caught:
        await TwilioProvider().send_message("+21655123456", "x")
    assert FAKE_SID not in str(caught.value) and caught.value.status_code is None


async def test_twilio_sends_a_template_as_its_text(monkeypatch: pytest.MonkeyPatch) -> None:
    twilio_env(monkeypatch)
    seen = mock_httpx(monkeypatch, lambda request: httpx.Response(201, json={"sid": "SM1"}))
    await TwilioProvider().send_template("+21655123456", "booking_confirmed", {"reference": "AB12", "language": "fr"})
    assert "Votre+demande" in seen[0].content.decode() or "Votre%20demande" in seen[0].content.decode() or "Votre" in seen[0].content.decode()
    assert "AB12" in seen[0].content.decode()


# ================================================================== WhatsApp: BuzzBip
def buzzbip_env(monkeypatch: pytest.MonkeyPatch, url: str = "https://api.buzzbip.test/v9") -> None:
    set_env(monkeypatch, buzzbip_api_key=FAKE_KEY, buzzbip_api_url=url)


async def test_buzzbip_sends_the_text_body_of_the_brief(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    buzzbip_env(monkeypatch)
    seen = mock_httpx(monkeypatch, lambda request: httpx.Response(200, json={"id": "msg_1", "status": "accepted"}))
    result = await BuzzBipProvider().send_message("+21655123456", "Bonjour")
    assert result == {"id": "msg_1", "status": "accepted"}
    (request,) = seen
    assert (request.method, str(request.url)) == ("POST", "https://api.buzzbip.test/v9/messages")
    assert json.loads(request.content) == {"to": "+21655123456", "type": "text", "text": {"body": "Bonjour"}}
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}" and request.headers["content-type"] == "application/json"


async def test_buzzbip_sends_a_template_with_its_components(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    buzzbip_env(monkeypatch)
    seen = mock_httpx(monkeypatch, lambda request: httpx.Response(200, json={"id": "msg_2"}))
    await BuzzBipProvider().send_template("+21655123456", "booking_confirmed", {"reference": "AB12"})
    assert json.loads(seen[0].content) == {"to": "+21655123456", "type": "template", "template": {"name": "booking_confirmed", "components": {"reference": "AB12"}}}


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
async def test_buzzbip_raises_a_provider_error_on_any_http_error(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    buzzbip_env(monkeypatch)
    mock_httpx(monkeypatch, lambda request: httpx.Response(status, json={"error": "nope"}))
    with pytest.raises(WhatsAppProviderError) as caught:
        await BuzzBipProvider().send_message("+21655123456", "x")
    assert caught.value.status_code == status and f"HTTP {status}" in str(caught.value) and "nope" in str(caught.value)


async def test_buzzbip_key_never_appears_in_an_error_even_when_the_api_echoes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    buzzbip_env(monkeypatch)
    mock_httpx(monkeypatch, lambda request: httpx.Response(401, text=f"invalid token {FAKE_KEY}"))
    with pytest.raises(WhatsAppProviderError) as caught:
        await BuzzBipProvider().send_template("+21655123456", "t", {})
    assert FAKE_KEY not in str(caught.value) and FAKE_KEY not in repr(caught.value) and "401" in str(caught.value)


async def test_buzzbip_never_logs_its_key(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    buzzbip_env(monkeypatch)
    mock_httpx(monkeypatch, lambda request: httpx.Response(500, text="boom"))
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(WhatsAppProviderError):
            await BuzzBipProvider().send_message("+21655123456", "x")
    assert FAKE_KEY not in caplog.text


async def test_buzzbip_without_a_key_is_refused_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, buzzbip_api_key="")
    seen = mock_httpx(monkeypatch, lambda request: httpx.Response(200, json={}))
    with pytest.raises(WhatsAppProviderError, match="BUZZBIP_API_KEY"):
        await BuzzBipProvider().send_message("+21655123456", "x")
    assert seen == []


async def test_buzzbip_network_failure_keeps_only_the_error_type(monkeypatch: pytest.MonkeyPatch) -> None:
    buzzbip_env(monkeypatch)

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out talking to https://api.buzzbip.test with key " + FAKE_KEY)

    mock_httpx(monkeypatch, down)
    with pytest.raises(WhatsAppProviderError) as caught:
        await BuzzBipProvider().send_message("+21655123456", "x")
    assert "ConnectTimeout" in str(caught.value) and FAKE_KEY not in str(caught.value)


async def test_buzzbip_default_url_and_a_trailing_slash(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, buzzbip_api_key=FAKE_KEY)
    monkeypatch.delenv("BUZZBIP_API_URL", raising=False)
    get_settings.cache_clear()
    seen = mock_httpx(monkeypatch, lambda request: httpx.Response(200, json={}))
    await BuzzBipProvider().send_message("+21655123456", "x")
    assert str(seen[0].url) == "https://api.buzzbip.com/v1/messages"
    buzzbip_env(monkeypatch, "https://api.buzzbip.test/v2/")
    await BuzzBipProvider().send_message("+21655123456", "x")
    assert str(seen[1].url) == "https://api.buzzbip.test/v2/messages"


async def test_buzzbip_normalizes_a_local_number_and_tolerates_an_empty_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    buzzbip_env(monkeypatch)
    seen = mock_httpx(monkeypatch, lambda request: httpx.Response(204))
    assert await BuzzBipProvider().send_message("55 123 456", "x") == {}
    assert json.loads(seen[0].content)["to"] == "+21655123456"


# ================================================================== WhatsApp: the factory and the outbox
@pytest.mark.parametrize(("value", "cls"), [("log", LogProvider), ("twilio", TwilioProvider), ("buzzbip", BuzzBipProvider), ("  BuzzBip ", BuzzBipProvider), ("LOG", LogProvider)])
def test_the_factory_picks_the_provider_the_setting_names(monkeypatch: pytest.MonkeyPatch, value: str, cls: type) -> None:
    set_env(monkeypatch, whatsapp_provider=value)
    assert type(get_whatsapp_provider()) is cls


def test_the_factory_defaults_to_the_log_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WHATSAPP_PROVIDER", raising=False)
    get_settings.cache_clear()
    assert isinstance(get_whatsapp_provider(), LogProvider)


def test_the_factory_refuses_an_unknown_provider_and_lists_the_valid_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, whatsapp_provider="carrier-pigeon")
    with pytest.raises(ValueError) as caught:
        get_whatsapp_provider()
    assert "carrier-pigeon" in str(caught.value) and all(name in str(caught.value) for name in ("log", "twilio", "buzzbip"))
    assert set(wa_factory.PROVIDERS) == {"log", "twilio", "buzzbip"}


async def add_whatsapp_event(shop: Shop, **payload: Any) -> OutboxEvent:
    await shop.db.execute(__import__("sqlalchemy").text("UPDATE outbox_events SET status = 'delivered' WHERE status = 'pending'"))
    event = OutboxEvent(organization_id=shop.org_id, event_type="whatsapp_message", payload=payload, process_after=utcnow() - timedelta(seconds=5))
    shop.db.add(event)
    await shop.db.commit()
    return event


class SpyProvider(WhatsAppProvider):
    def __init__(self, error: Exception | None = None) -> None:
        self.messages: list[tuple[str, str]] = []
        self.templates: list[tuple[str, str, dict[str, Any]]] = []
        self.error = error

    @property
    def provider_name(self) -> str:
        return "spy"

    async def send_message(self, to_phone: str, body: str) -> dict[str, Any]:
        if self.error:
            raise self.error
        self.messages.append((to_phone, body))
        return {"status": "spied"}

    async def send_template(self, to_phone: str, template_name: str, variables: dict[str, Any]) -> dict[str, Any]:
        if self.error:
            raise self.error
        self.templates.append((to_phone, template_name, variables))
        return {"status": "spied"}


async def test_the_outbox_sends_a_template_through_the_provider(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = SpyProvider()
    monkeypatch.setattr("app.integrations.whatsapp_providers.get_whatsapp_provider", lambda: spy)
    event = await add_whatsapp_event(shop, phone="+21655123456", template="booking_confirmed", variables={"reference": "AB12"})
    assert await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch() == 1
    await shop.db.refresh(event)
    assert event.status == "delivered" and spy.templates == [("+21655123456", "booking_confirmed", {"reference": "AB12"})] and spy.messages == []


async def test_the_outbox_sends_a_plain_text_through_the_provider(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = SpyProvider()
    monkeypatch.setattr("app.integrations.whatsapp_providers.get_whatsapp_provider", lambda: spy)
    event = await add_whatsapp_event(shop, phone="+21655123456", body="Votre rendez-vous est confirmé")
    await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    await shop.db.refresh(event)
    assert event.status == "delivered" and spy.messages == [("+21655123456", "Votre rendez-vous est confirmé")] and spy.templates == []


async def test_a_provider_error_is_retried_by_the_outbox_and_the_key_stays_out_of_the_event(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    buzzbip_env(monkeypatch)
    set_env(monkeypatch, whatsapp_provider="buzzbip")
    mock_httpx(monkeypatch, lambda request: httpx.Response(401, text=f"unauthorized {FAKE_KEY}"))
    event = await add_whatsapp_event(shop, phone="+21655123456", template="booking_confirmed", variables={})
    await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    await shop.db.refresh(event)
    assert (event.status, event.attempt_count) == ("pending", 1) and "HTTP 401" in (event.last_error or "")  # the retry logic is unchanged
    assert FAKE_KEY not in (event.last_error or "")


async def test_an_event_without_a_phone_fails(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.integrations.whatsapp_providers.get_whatsapp_provider", lambda: SpyProvider())
    event = await add_whatsapp_event(shop, template="booking_confirmed")
    await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    await shop.db.refresh(event)
    assert event.status == "pending" and "no phone" in (event.last_error or "")


async def test_the_default_provider_still_delivers_a_workflow_message_by_logging(shop: Shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    set_env(monkeypatch, whatsapp_provider="log")
    event = await add_whatsapp_event(shop, phone="+21655123456", template="booking_confirmed", variables={})
    with caplog.at_level(logging.INFO, logger="app.integrations.whatsapp_providers.log_provider"):
        await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    await shop.db.refresh(event)
    assert event.status == "delivered" and "***3456" in caplog.text


# ================================================================== calendar
async def test_the_calendar_log_provider_returns_a_mock_event() -> None:
    start = datetime(2030, 12, 1, 10, 0)
    event = await CalendarLog().create_event("Consultation", start, start + timedelta(minutes=30), "patient@example.test", "Première visite")
    assert event["title"] == "Consultation" and event["start_dt"] == start.isoformat() and event["end_dt"] == (start + timedelta(minutes=30)).isoformat()
    assert event["id"].startswith("log-") and event["attendee_email"] == "patient@example.test" and event["description"] == "Première visite"
    assert (await CalendarLog().create_event("x", start, start))["id"] != event["id"]


async def test_the_calendar_log_provider_offers_slots() -> None:
    slots = await CalendarLog().list_slots(date(2030, 12, 2), 30)
    assert len(slots) == 16 and slots[0] == {"start": "2030-12-02T09:00:00", "end": "2030-12-02T09:30:00"} and slots[-1]["end"] == "2030-12-02T17:00:00"
    assert len(await CalendarLog().list_slots(date(2030, 12, 2), 120)) == 4
    assert await CalendarLog().list_slots(date(2030, 12, 2), 600) == []  # no slot that long fits in the day
    assert len(await CalendarLog().list_slots(date(2030, 12, 2), 0)) > 0  # a nonsense duration is clamped, never an endless loop


@pytest.mark.parametrize(("value", "cls"), [("log", CalendarLog), ("google", GoogleCalendarProvider), (" GOOGLE ", GoogleCalendarProvider)])
def test_the_calendar_factory_picks_by_setting(monkeypatch: pytest.MonkeyPatch, value: str, cls: type) -> None:
    set_env(monkeypatch, calendar_provider=value)
    assert type(calendar_factory.get_calendar_provider()) is cls


def test_the_calendar_defaults_to_log_and_refuses_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CALENDAR_PROVIDER", raising=False)
    get_settings.cache_clear()
    assert isinstance(calendar_factory.get_calendar_provider(), CalendarLog)
    set_env(monkeypatch, calendar_provider="outlook")
    with pytest.raises(ValueError, match="outlook"):
        calendar_factory.get_calendar_provider()


async def test_google_calendar_is_a_stub_with_a_clear_message() -> None:
    provider = GoogleCalendarProvider()
    assert provider.provider_name == "google" and isinstance(provider, CalendarProvider)
    with pytest.raises(NotImplementedError, match="Phase 6.*CALENDAR_PROVIDER=log"):
        await provider.create_event("x", datetime(2030, 1, 1, 9), datetime(2030, 1, 1, 10))
    with pytest.raises(NotImplementedError, match="Phase 6"):
        await provider.list_slots(date(2030, 1, 1), 30)


GRAPH_CALENDAR: dict[str, Any] = {
    "start_node": "start",
    "nodes": {
        "start": {"type": "trigger", "next_node": "book"},
        "book": {"type": "action", "action_type": "create_calendar_event", "next_node": "end",
                 "params": {"title": "Consultation Ahmed Dridi", "start": "2030-12-01T10:00:00", "duration_minutes": 45, "attendee_email": "a@example.test", "description": "x"}},
        "end": {"type": "end"},
    },
}


class SpyCalendar(CalendarProvider):
    def __init__(self) -> None:
        self.events: list[tuple[Any, ...]] = []

    @property
    def provider_name(self) -> str:
        return "spy"

    async def create_event(self, title: str, start_dt: datetime, end_dt: datetime, attendee_email: str | None = None, description: str | None = None) -> dict[str, Any]:
        self.events.append((title, start_dt, end_dt, attendee_email, description))
        return {"id": "evt-1", "title": title, "start_dt": start_dt.isoformat(), "end_dt": end_dt.isoformat()}

    async def list_slots(self, date: date, duration_minutes: int) -> list[dict[str, Any]]:
        return []


async def test_the_calendar_action_is_registered_and_never_repeated_blindly() -> None:
    assert "create_calendar_event" in workflow_actions.ACTION_HANDLERS
    assert "create_calendar_event" not in workflow_actions.IDEMPOTENT_ACTIONS  # a real calendar would get the event twice


async def test_the_workflow_action_calls_the_calendar_provider(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = SpyCalendar()
    monkeypatch.setattr("app.integrations.calendar.get_calendar_provider", lambda: spy)
    execution, _ = await world.start(GRAPH_CALENDAR)
    assert execution.status == "completed"
    ((title, start, end, attendee, description),) = spy.events
    assert (title, start, end - start, attendee, description) == ("Consultation Ahmed Dridi", datetime(2030, 12, 1, 10), timedelta(minutes=45), "a@example.test", "x")
    step = next(s for s in await world.steps(execution) if s.node_id == "book")
    assert step.status == "completed" and step.output_data["status"] == "created" and step.output_data["event"]["id"] == "evt-1"


async def test_the_workflow_action_runs_with_the_default_log_calendar(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, calendar_provider="log")
    execution, _ = await world.start(GRAPH_CALENDAR)
    step = next(s for s in await world.steps(execution) if s.node_id == "book")
    assert execution.status == "completed" and step.output_data["event"]["status"] == "logged" and step.output_data["event"]["title"] == "Consultation Ahmed Dridi"


async def test_the_calendar_action_without_a_start_uses_a_default_and_bad_parameters_fail_for_good(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = SpyCalendar()
    monkeypatch.setattr("app.integrations.calendar.get_calendar_provider", lambda: spy)
    execution, _ = await world.start(GRAPH_CALENDAR, run=False)
    out = await workflow_actions.handle_create_calendar_event(world.db, execution, {})
    assert out["status"] == "created" and spy.events[0][0] == "Rendez-vous" and spy.events[0][2] - spy.events[0][1] == timedelta(minutes=30)
    for bad in ({"start": "next tuesday"}, {"start_in_hours": "soon"}, {"duration_minutes": "long"}):
        with pytest.raises(PermanentError, match="bad calendar parameters"):
            await workflow_actions.handle_create_calendar_event(world.db, execution, bad)


async def test_a_calendar_that_is_not_built_fails_the_step_for_good_with_the_way_out(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, calendar_provider="google")
    execution, _ = await world.start(GRAPH_CALENDAR)
    assert execution.status == "failed" and "CALENDAR_PROVIDER=log" in (execution.error_message or "")
    assert execution.attempt_count == 2  # one failure, no retries: waiting cannot make Google Calendar exist
    set_env(monkeypatch, calendar_provider="outlook")
    with pytest.raises(PermanentError, match="outlook"):
        await workflow_actions.handle_create_calendar_event(world.db, execution, {})


# ================================================================== industry packs: the registry
def test_the_registry_lists_both_packs() -> None:
    assert [p.name for p in list_packs()] == ["hospitality", "healthcare"]
    assert get_pack("hospitality").display_name == "Tourisme & Hôtellerie" and get_pack("healthcare").display_name == "Santé & Cliniques"  # type: ignore[union-attr]


@pytest.mark.parametrize("name", ["unknown", "", None, "HOSPITALITY"])
def test_an_unknown_pack_is_none(name: str | None) -> None:
    assert get_pack(name) is None


def test_the_hospitality_pack_has_six_tools_that_exist() -> None:
    pack = get_pack("hospitality")
    assert pack is not None and len(pack.tools) == 6 and len(set(pack.tools)) == 6
    assert set(pack.tools) <= set(TOOL_REGISTRY) and set(pack.tools) == {"weather", "exchange_rate", "flight_inquiry", "hotel_search", "destination_info", "faq"}
    assert pack.inquiry_types == ["flight", "hotel", "package"] and pack.workflow_trigger == "inquiry_created" and pack.default_language == "fr"


def test_the_healthcare_pack_has_four_tools_that_exist() -> None:
    pack = get_pack("healthcare")
    assert pack is not None and len(pack.tools) == 4 and set(pack.tools) == HEALTHCARE_TOOLS <= set(TOOL_REGISTRY)
    assert pack.inquiry_types == ["appointment", "clinic_info", "symptom_triage"] and pack.workflow_trigger == "inquiry_created"
    assert "JAMAIS de diagnostic" in pack.system_prompt_addition and "190 (SAMU)" in pack.system_prompt_addition


def test_a_pack_that_records_requests_also_gets_the_recording_tool() -> None:
    """Without create_inquiry an agent could collect a flight request and never save it."""
    assert get_pack("hospitality").effective_tools() == [*get_pack("hospitality").tools, "create_inquiry"]  # type: ignore[union-attr]
    assert get_pack("healthcare").effective_tools()[-1] == "create_inquiry" and len(get_pack("healthcare").effective_tools()) == 5  # type: ignore[union-attr]
    quiet = IndustryPack("quiet", "Quiet", "no requests", ["weather"], "fr", "", [])
    assert quiet.effective_tools() == ["weather"]


def test_a_pack_can_be_registered() -> None:
    from app.industry_packs import registry

    pack = IndustryPack("legal", "Juridique", "x", ["faq"], "fr", "Tu es juriste.")
    try:
        register_pack(pack)
        assert get_pack("legal") is pack and "legal" in [p.name for p in list_packs()]
    finally:
        registry.PACKS.pop("legal", None)


def test_every_pack_tool_has_a_route_in_the_registry() -> None:
    for pack in list_packs():
        for name in pack.effective_tools():
            assert name in TOOL_REGISTRY, (pack.name, name)
    for name in HEALTHCARE_TOOLS:
        assert all(trigger in INTENT_TO_TOOL for trigger in TOOL_REGISTRY[name].intent_triggers)


def test_the_brief_triggers_of_the_healthcare_tools() -> None:
    assert TOOL_REGISTRY["clinic_info"].intent_triggers[:4] == ("clinic_info", "horaires", "adresse", "contact_clinic")
    assert {"symptomes", "malade", "douleur"} <= set(TOOL_REGISTRY["symptom_triage"].intent_triggers)
    assert {"rendez_vous", "consultation", "reserver"} <= set(TOOL_REGISTRY["appointment_booking"].intent_triggers)
    assert {"urgence", "emergency", "secours"} <= set(TOOL_REGISTRY["emergency_numbers"].intent_triggers)


def test_what_a_pack_does_to_a_version() -> None:
    merged = effective_tool_config({"enabled_tools": ["weather", "faq"], "other": 1}, "hospitality")
    assert merged["enabled_tools"][:2] == ["weather", "faq"] and len(merged["enabled_tools"]) == 7 and merged["other"] == 1  # own tools kept, pack's added, no duplicates
    assert effective_tool_config({}, "healthcare")["enabled_tools"] == get_pack("healthcare").effective_tools()  # type: ignore[union-attr]
    assert effective_tool_config({"enabled_tools": ["faq"]}, None) == {"enabled_tools": ["faq"]} and effective_tool_config(None, "unknown") == {}
    assert effective_instructions("Sois bref.", "healthcare").startswith("Sois bref.\n\n") and "JAMAIS de diagnostic" in effective_instructions("Sois bref.", "healthcare")
    assert effective_instructions("Sois bref.", None) == "Sois bref."
    assert effective_language_config({}, "healthcare") == {"primary": "fr"} and effective_language_config({"primary": "ar"}, "healthcare") == {"primary": "ar"}
    assert effective_language_config({"supported": ["fr"]}, None) == {"supported": ["fr"]}


# ================================================================== industry packs: the public API
async def test_the_pack_list_is_public(api: httpx.AsyncClient) -> None:
    r = await api.get("/api/v1/industry-packs")  # no token
    assert r.status_code == 200
    packs = {p["name"]: p for p in r.json()}
    assert set(packs) == {"hospitality", "healthcare"} and packs["hospitality"]["display_name"] == "Tourisme & Hôtellerie"
    assert len(packs["hospitality"]["tools"]) == 6 and len(packs["healthcare"]["tools"]) == 4 and "create_inquiry" in packs["healthcare"]["effective_tools"]


async def test_a_pack_detail_lists_its_tools(api: httpx.AsyncClient) -> None:
    r = await api.get("/api/v1/industry-packs/healthcare")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tools"] == ["appointment_booking", "clinic_info", "symptom_triage", "emergency_numbers"] and body["default_language"] == "fr"
    assert [t["name"] for t in body["tool_details"]] == body["effective_tools"] and all(t["description"] for t in body["tool_details"])
    assert (await api.get("/api/v1/industry-packs/nope")).status_code == 404


async def test_the_public_pack_api_does_not_publish_the_prompt(api: httpx.AsyncClient) -> None:
    for path in ("/api/v1/industry-packs", "/api/v1/industry-packs/healthcare"):
        text = (await api.get(path)).text
        assert "JAMAIS de diagnostic" not in text and "system_prompt" not in text


# ================================================================== healthcare tools
async def test_the_emergency_numbers_are_the_tunisian_ones() -> None:
    numbers = await clinic.get_emergency_numbers({})
    assert (numbers["samu"], numbers["police"], numbers["pompiers"], numbers["garde_nationale"]) == ("190", "197", "198", "193")
    assert "190" in numbers["message"] and "SAMU" in numbers["message"]


@pytest.mark.parametrize(
    "symptoms",
    ["J'ai une douleur thoracique", "chest pain since this morning", "il a des difficultés à respirer", "perte de connaissance", "saignement abondant",
     "un accident de voiture", "mon fils fait une convulsion", "je pense à un AVC", "I think it is a stroke", "DOULEUR THORACIQUE",
     "douleur thoracique", "difficultes a respirer", "he can't breathe", "crise cardiaque", "ألم في الصدر", "فقدان الوعي"],
)
async def test_an_emergency_symptom_is_an_emergency(symptoms: str) -> None:
    result = await clinic.triage_symptoms({"symptoms": symptoms, "duration": "1h", "age": 50}, {})
    assert result["urgency"] == "emergency" and "190" in result["message"]


@pytest.mark.parametrize("symptoms", ["fièvre élevée depuis deux jours", "vomissements répétés", "diarrhée sévère", "douleur intense au ventre", "une blessure à la jambe", "high fever", "حمى شديدة"])
async def test_a_worrying_symptom_is_urgent(symptoms: str) -> None:
    assert (await clinic.triage_symptoms({"symptoms": symptoms}, {}))["urgency"] == "urgent"


@pytest.mark.parametrize("symptoms", ["fatigue", "un léger rhume", "mal de dos léger", "", "avec plaisir", "j'ai envie de dormir"])
async def test_everything_else_is_routine(symptoms: str) -> None:
    assert (await clinic.triage_symptoms({"symptoms": symptoms}, {}))["urgency"] == "routine"


def test_a_keyword_is_a_word_not_a_piece_of_a_word() -> None:
    assert urgency_of("je viens avec ma mère") == "routine"  # "avc" is not in "avec"
    assert urgency_of("un avc") == "emergency" and urgency_of("accidentel") == "routine"


@pytest.mark.parametrize("language", ["fr", "en", "ar", "tun_ar", "tun_lat", "unknown", None, "de"])
@pytest.mark.parametrize("symptoms", ["douleur thoracique", "fièvre élevée", "fatigue"])
async def test_the_disclaimer_is_always_the_last_words_of_a_triage(symptoms: str, language: str | None) -> None:
    result = await clinic.triage_symptoms({"symptoms": symptoms}, {"language": language})
    group = messages.group(language)
    assert result["message"].endswith(messages.DISCLAIMER[group])


async def test_the_french_disclaimer_is_the_one_of_the_brief() -> None:
    for symptoms in ("fatigue", "fièvre élevée", "douleur thoracique"):
        message = (await clinic.triage_symptoms({"symptoms": symptoms}, {}))["message"]
        assert "Ceci n'est pas un avis médical" in message and message.endswith("Consultez un professionnel de santé.")


@pytest.mark.parametrize("symptoms", ["douleur thoracique", "fièvre élevée", "fatigue"])
async def test_a_triage_always_sends_the_patient_to_a_doctor_and_never_diagnoses(symptoms: str) -> None:
    message = (await clinic.triage_symptoms({"symptoms": symptoms}, {}))["message"].lower()
    assert "médecin" in message
    assert not any(word in message for word in ("vous avez une", "diagnostic", "prenez du", "paracétamol", "ibuprof", "mg "))


async def test_triage_gives_the_emergency_numbers() -> None:
    assert (await clinic.triage_symptoms({"symptoms": "fatigue"}, {}))["emergency_numbers"] == {"samu": "190", "police": "197", "pompiers": "198"}


async def test_triage_never_calls_a_language_model(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("no language model for a medical triage")

    monkeypatch.setattr("app.integrations.llm.provider.get_llm_provider", boom)
    monkeypatch.setattr(MockLLMProvider, "complete", boom)
    for symptoms in ("douleur thoracique", "fièvre élevée", "fatigue"):
        await clinic.triage_symptoms({"symptoms": symptoms, "duration": "2j", "age": 8}, {"language": "fr"})
    assert "anthropic" not in __import__("inspect").getsource(clinic).lower()  # the module does not even know about a model


async def test_the_clinic_info_says_what_is_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CLINIC_NAME", "CLINIC_ADDRESS", "CLINIC_PHONE", "CLINIC_HOURS", "CLINIC_SPECIALTIES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLINIC_NAME", "")
    get_settings.cache_clear()
    info = await clinic.get_clinic_info({})
    assert info["name"] == "Clinique" and info["address"] == "Non configuré" and info["phone"] == "Non configuré" and info["hours"] == "Non configuré"
    assert info["samu"] == "190" and info["police"] == "197" and info["specialties"] == []


async def test_the_clinic_info_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, clinic_name="Clinique Les Oliviers", clinic_address="12 rue de Carthage, Tunis", clinic_phone="+21671000000",
            clinic_hours="Lun-Ven 8h-18h", clinic_specialties="Cardiologie, Pédiatrie ,, Dermatologie")
    info = await clinic.get_clinic_info({})
    assert (info["name"], info["address"], info["phone"], info["hours"]) == ("Clinique Les Oliviers", "12 rue de Carthage, Tunis", "+21671000000", "Lun-Ven 8h-18h")
    assert info["specialties"] == ["Cardiologie", "Pédiatrie", "Dermatologie"]


def test_the_clinic_text_is_honest_about_what_is_missing() -> None:
    text = messages.clinic_message({"name": "Clinique", "address": "Non configuré", "phone": "Non configuré", "hours": "Lun 8h", "specialties": []}, "fr")
    assert "Adresse : non renseigné" in text and "Horaires : Lun 8h" in text and "190" in text and "Non configuré" not in text


async def book(shop: Shop, params: dict[str, Any], **extra: Any) -> dict[str, Any]:
    chat = await shop.chat()
    context = {"db": shop.db, "org_id": shop.org_id, "conversation_id": chat.id, "language": "fr", **extra}
    return await clinic.book_appointment(params, context)


async def test_booking_an_appointment_creates_a_pending_inquiry(shop: Shop) -> None:
    result = await book(shop, {"patient_name": "Ahmed Dridi", "patient_phone": "+21655123456", "reason": "Douleur au dos depuis une semaine", "preferred_date": "2030-12-03", "preferred_time": "le matin"})
    assert result["status"] == "pending" and result["inquiry_status"] == "pending_approval" and len(result["reference"]) == 8
    assert "rendez-vous a été enregistrée" in result["message"]
    inquiry = await shop.db.get(Inquiry, uuid.UUID(result["inquiry_id"]))
    assert inquiry.inquiry_type == InquiryTypeEnum.APPOINTMENT and inquiry.status == InquiryStatusEnum.PENDING_APPROVAL and inquiry.org_id == shop.org_id
    assert (inquiry.customer_name, inquiry.customer_phone, inquiry.raw_message) == ("Ahmed Dridi", "+21655123456", "Douleur au dos depuis une semaine")
    assert inquiry.callback_time == "2030-12-03 le matin" and "Disponibilités : 2030-12-03 le matin" in inquiry.agent_summary


async def test_booking_needs_a_reason(shop: Shop) -> None:
    assert (await book(shop, {"patient_name": "A", "reason": "   "}))["status"] == "need_details"
    assert (await shop.db.execute(select(func.count()).select_from(Inquiry).where(Inquiry.org_id == shop.org_id))).scalar_one() == 0


async def test_booking_opens_an_inbox_conversation(shop: Shop) -> None:
    from app.database.models import InboxConversation

    result = await book(shop, {"patient_name": "Ahmed Dridi", "patient_phone": "+21655123456", "reason": "Consultation de contrôle"})
    inquiry = await shop.db.get(Inquiry, uuid.UUID(result["inquiry_id"]))
    conversation = await shop.db.get(InboxConversation, inquiry.inbox_conversation_id)
    assert conversation.subject.startswith("Rendez-vous") and conversation.customer_name == "Ahmed Dridi" and conversation.organization_id == shop.org_id


async def test_booking_triggers_the_workflow_with_the_reason_and_the_slot(shop: Shop) -> None:
    from app.database.models import WorkflowExecution
    from tests.test_phase3 import GRAPH_END

    shop.db.add(WorkflowDefinition(organization_id=shop.org_id, name="rdv", trigger_type="inquiry_created", version=1, definition=GRAPH_END, status="active"))
    await shop.db.commit()
    result = await book(shop, {"patient_name": "A B", "patient_phone": "+21655123456", "reason": "Vaccin", "preferred_date": "2030-12-03", "preferred_time": "14h"})
    execution = (await shop.db.execute(select(WorkflowExecution).where(WorkflowExecution.inquiry_id == uuid.UUID(result["inquiry_id"])))).scalar_one()
    payload = execution.trigger_payload
    assert payload["intent"] == "appointment" and payload["reason"] == "Vaccin" and payload["preferred_date"] == "2030-12-03" and payload["preferred_time"] == "14h"
    assert payload["customer_phone"] == "+21655123456" and payload["inquiry_id"] == result["inquiry_id"]


async def test_booking_for_one_organization_never_touches_another(shop: Shop) -> None:
    other = Shop(shop.db, await new_org(shop.db))
    await book(shop, {"reason": "Vaccin"})
    assert (await shop.db.execute(select(func.count()).select_from(Inquiry).where(Inquiry.org_id == other.org_id))).scalar_one() == 0


async def test_booking_cuts_an_endless_reason(shop: Shop) -> None:
    result = await book(shop, {"reason": "mal " * 5000})
    inquiry = await shop.db.get(Inquiry, uuid.UUID(result["inquiry_id"]))
    assert len(inquiry.raw_message) == clinic.MAX_REASON_CHARS


# ================================================================== healthcare: reading a message
@pytest.mark.parametrize(
    ("message", "intent"),
    [
        ("J'ai une douleur thoracique, je voudrais un rendez-vous", "symptom_triage"),  # an emergency symptom wins over everything
        ("I have chest pain, what are your opening hours?", "symptom_triage"),
        ("Quel est le numéro d'urgence ?", "emergency_numbers"), ("I need an ambulance number", "emergency_numbers"), ("رقم الإسعاف", "emergency_numbers"),
        ("Je voudrais prendre rendez-vous", "appointment"), ("I want to book an appointment", "appointment"), ("أريد حجز موعد", "appointment"),
        ("J'ai de la fièvre depuis hier", "symptom_triage"), ("j'ai mal à la tête", "symptom_triage"), ("I have a cough", "symptom_triage"),
        ("Quels sont vos horaires ?", "clinic_info"), ("Quelle est votre adresse ?", "clinic_info"), ("what is your address", "clinic_info"),
        ("Je veux un rendez-vous parce que j'ai mal au dos", "appointment"),
        ("Bonjour", None), ("hôtel à Sousse du 1 au 10 décembre", None), ("quel temps fait-il à Djerba ?", None), ("taux de change euro dinar", None), ("", None),
    ],
)
def test_the_healthcare_router_reads_french_english_and_arabic(message: str, intent: str | None) -> None:
    assert route_intent(message) == intent


def test_the_router_is_insensitive_to_accents_and_case() -> None:
    assert route_intent("DOULEUR THORACIQUE") == route_intent("douleur thoracique") == "symptom_triage"
    assert fold("Fièvre É’l’ève") == "fievre e'l'eve" and fold("أمراض") == "امراض"


# ================================================================== healthcare: the whole conversation (real NLP, database, mock LLM)
@needs_models
async def test_a_symptom_is_answered_by_the_fixed_triage_and_never_by_the_model(shop: Shop) -> None:
    orch = real_orchestrator(ExplodingLLM())  # a model call would fail the test
    version = agent_version("healthcare", shop.org_id)
    reply = await orch.process("J'ai une douleur thoracique", f"hc-{uuid.uuid4()}", shop.db, org_id=shop.org_id, agent_version=version)
    assert reply.tool_used == "triage_symptoms" and reply.llm_tokens_used == 0 and reply.intent == "symptom_triage"
    assert reply.response_text.startswith("⚠️") and "190" in reply.response_text and reply.response_text.endswith(messages.DISCLAIMER["fr"])


@needs_models
@pytest.mark.parametrize(
    ("message", "tool", "needle"),
    [
        ("J'ai de la fièvre élevée depuis deux jours", "triage_symptoms", "consultez un médecin"),
        ("Quel est le numéro des urgences ?", "get_emergency_numbers", "SAMU : 190"),
        ("Quels sont vos horaires ?", "get_clinic_info", "Horaires"),
    ],
)
async def test_the_other_healthcare_answers_are_fixed_texts_too(shop: Shop, message: str, tool: str, needle: str) -> None:
    reply = await real_orchestrator(ExplodingLLM()).process(message, f"hc-{uuid.uuid4()}", shop.db, org_id=shop.org_id, agent_version=agent_version("healthcare", shop.org_id))
    assert reply.tool_used == tool and reply.llm_tokens_used == 0 and needle in reply.response_text
    if tool == "triage_symptoms":
        assert reply.response_text.endswith(messages.DISCLAIMER["fr"])


@needs_models
async def test_the_triage_answers_in_the_customers_language(shop: Shop) -> None:
    reply = await real_orchestrator(ExplodingLLM()).process("I have chest pain and I cannot breathe", f"hc-{uuid.uuid4()}", shop.db, org_id=shop.org_id,
                                                             agent_version=agent_version("healthcare", shop.org_id))
    assert reply.language == "en" and reply.response_text.endswith(messages.DISCLAIMER["en"]) and "190" in reply.response_text


@needs_models
async def test_an_appointment_is_collected_one_question_at_a_time_then_recorded(shop: Shop) -> None:
    from app.agent.contact import QUESTIONS

    orch, session, version = real_orchestrator(ExplodingLLM(), require_contact=True), f"hc-{uuid.uuid4()}", agent_version("healthcare", shop.org_id)
    ask = lambda text: orch.process(text, session, shop.db, org_id=shop.org_id, agent_version=version)  # noqa: E731
    first = await ask("Je voudrais prendre rendez-vous pour une consultation")
    assert first.response_text == QUESTIONS["fr"]["name"] and first.inquiry_status is None
    assert (await ask("Ahmed Dridi")).response_text == QUESTIONS["fr"]["phone"]
    assert (await ask("55 123 456")).response_text == QUESTIONS["fr"]["callback_time"]
    done = await ask("demain matin")
    inquiry = (await shop.db.execute(select(Inquiry).where(Inquiry.org_id == shop.org_id))).scalar_one()
    assert inquiry.inquiry_type == InquiryTypeEnum.APPOINTMENT and inquiry.status == InquiryStatusEnum.PENDING_APPROVAL
    assert (inquiry.customer_name, inquiry.customer_phone, inquiry.callback_time) == ("Ahmed Dridi", "+21655123456", "demain matin")
    assert inquiry.raw_message == "Je voudrais prendre rendez-vous pour une consultation" and done.inquiry_status == "pending_approval"
    assert str(inquiry.id)[:8].upper() in done.response_text and done.llm_tokens_used == 0  # the reference, and never a model


@needs_models
async def test_an_agent_without_a_pack_is_not_a_clinic(shop: Shop) -> None:
    """Backward compatibility: no pack, no clinic routing (the travel classifier says what it always said)."""
    plain = await real_orchestrator().process("J'ai une douleur thoracique", f"hc-{uuid.uuid4()}", shop.db, org_id=shop.org_id)
    assert plain.tool_used != "triage_symptoms" and plain.intent != "symptom_triage" and plain.response_text != ""
    with_everything = agent_version(None, shop.org_id)  # a version with no tool list has every tool, yet still reads nothing as a clinic
    version_reply = await real_orchestrator().process("Quels sont vos horaires ?", f"hc-{uuid.uuid4()}", shop.db, org_id=shop.org_id, agent_version=with_everything)
    assert version_reply.tool_used != "get_clinic_info"


@needs_models
async def test_a_hospitality_agent_does_not_triage_either(shop: Shop) -> None:
    reply = await real_orchestrator().process("J'ai une douleur thoracique", f"hc-{uuid.uuid4()}", shop.db, org_id=shop.org_id, agent_version=agent_version("hospitality", shop.org_id))
    assert reply.tool_used != "triage_symptoms" and reply.intent != "symptom_triage"


@needs_models
async def test_a_hospitality_agent_runs_the_travel_tools_with_the_pack_prompt(shop: Shop) -> None:
    spy = SpyLLM()
    version = agent_version("hospitality", shop.org_id, instructions="Instructions propres à l'agence XYZ")
    reply = await real_orchestrator(spy).process("quel temps fait-il à Djerba ?", f"hc-{uuid.uuid4()}", shop.db, org_id=shop.org_id, agent_version=version)
    assert reply.tool_used == "get_weather" and len(spy.prompts) == 1
    assert "agence XYZ" in spy.prompts[0] and "expert pour la Tunisie" in spy.prompts[0]  # its own instructions, then the pack's addition


@needs_models
async def test_a_hospitality_agent_can_still_record_a_request(shop: Shop) -> None:
    """The pack carries the recording tool: a request is saved, not just collected."""
    version = agent_version("hospitality", shop.org_id)
    reply = await real_orchestrator(MockLLMProvider()).process("je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", f"hc-{uuid.uuid4()}", shop.db,
                                                               org_id=shop.org_id, agent_version=version)
    inquiry = (await shop.db.execute(select(Inquiry).where(Inquiry.org_id == shop.org_id))).scalar_one()
    assert reply.inquiry_status == "pending_approval" and inquiry.inquiry_type == InquiryTypeEnum.FLIGHT


@needs_models
async def test_a_healthcare_agent_without_the_recording_tool_cannot_book() -> None:
    registry = no_tools()
    from app.nlp.entity_extractor import EntityResult

    result = await registry.execute("appointment", EntityResult(), str(uuid.uuid4()), AsyncMock(), message="rdv", enabled_tools=frozenset({"appointment_booking"}))
    assert result.success is False and "create_inquiry" in (result.error or "")


# ================================================================== agent versions that name a pack
def versions(org: str, agent: str) -> str:
    return f"/api/v1/organizations/{org}/agents/{agent}/versions"


async def test_a_version_can_name_a_pack(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    r = await api.post(versions(owner.org_id, agent["id"]), headers=owner.headers, json={**CONFIG, "tool_config": {}, "industry_pack": "hospitality"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["industry_pack"] == "hospitality" and body["tool_config"] == {}  # what was stored is what was sent
    assert set(body["effective_tools"]) == set(get_pack("hospitality").effective_tools())  # type: ignore[union-attr]
    assert len(body["effective_tools"]) == 7 and "create_inquiry" in body["effective_tools"]


async def test_the_healthcare_pack_makes_exactly_its_tools_available(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    body = (await api.post(versions(owner.org_id, agent["id"]), headers=owner.headers, json={**CONFIG, "tool_config": {}, "industry_pack": "healthcare"})).json()
    assert set(body["effective_tools"]) == {"appointment_booking", "clinic_info", "symptom_triage", "emergency_numbers", "create_inquiry"}


async def test_a_pack_adds_to_the_tools_a_version_lists_itself(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    body = (await api.post(versions(owner.org_id, agent["id"]), headers=owner.headers,
                           json={**CONFIG, "tool_config": {"enabled_tools": ["weather", "exchange_rate"]}, "industry_pack": "healthcare"})).json()
    assert body["tool_config"]["enabled_tools"] == ["weather", "exchange_rate"] and set(body["effective_tools"]) == {"weather", "exchange_rate", "appointment_booking",
                                                                                                                    "clinic_info", "symptom_triage", "emergency_numbers", "create_inquiry"}


async def test_a_version_without_a_pack_behaves_exactly_as_before(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    manual = (await api.post(versions(owner.org_id, agent["id"]), headers=owner.headers, json=CONFIG)).json()
    assert manual["industry_pack"] is None and manual["effective_tools"] == sorted(CONFIG["tool_config"]["enabled_tools"])
    everything = (await api.post(versions(owner.org_id, agent["id"]), headers=owner.headers, json={**CONFIG, "tool_config": {}})).json()
    assert everything["effective_tools"] == sorted(TOOL_REGISTRY)  # no list, no pack: every tool, as before


@pytest.mark.parametrize("pack", ["teleport", "HEALTHCARE", "x" * 33])
async def test_an_unknown_pack_is_refused(api: httpx.AsyncClient, pack: str) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    r = await api.post(versions(owner.org_id, agent["id"]), headers=owner.headers, json={**CONFIG, "industry_pack": pack})
    assert r.status_code == 422
    assert (await api.get(versions(owner.org_id, agent["id"]), headers=owner.headers)).json() == []  # nothing was created


async def test_a_blank_pack_means_no_pack(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    r = await api.post(versions(owner.org_id, agent["id"]), headers=owner.headers, json={**CONFIG, "industry_pack": "  "})
    assert r.status_code == 201 and r.json()["industry_pack"] is None


async def test_the_active_version_reports_the_merged_tools(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    agent = await new_agent(api, owner)
    created = (await api.post(versions(owner.org_id, agent["id"]), headers=owner.headers, json={**CONFIG, "tool_config": {}, "industry_pack": "healthcare"})).json()
    published = await api.post(f"{versions(owner.org_id, agent['id'])}/{created['id']}/publish", headers=owner.headers)
    assert published.status_code == 200 and published.json()["industry_pack"] == "healthcare"
    active = (await api.get(f"{versions(owner.org_id, agent['id'])}/active", headers=owner.headers)).json()
    assert active["industry_pack"] == "healthcare" and "symptom_triage" in active["effective_tools"] and len(active["effective_tools"]) == 5


async def test_the_service_returns_a_version_whose_effective_tools_include_the_pack(shop: Shop) -> None:
    owner = await new_user(shop.db, shop.org_id, "owner")
    agent = await agent_service.create_agent(shop.db, shop.org_id, "Dawa", "medical", owner.id)
    draft = await agent_service.create_draft_version(shop.db, agent.id, shop.org_id, "Clinique", industry_pack="healthcare", tool_config={"enabled_tools": ["faq"]})
    await agent_service.publish_version(shop.db, draft.id, shop.org_id, owner.id, agent_id=agent.id)
    active = await agent_service.get_active_version(shop.db, agent.id, shop.org_id)
    assert active is not None and active.industry_pack == "healthcare"
    assert active.effective_tool_config["enabled_tools"] == ["faq", *get_pack("healthcare").effective_tools()]  # type: ignore[union-attr]
    assert active.tool_config == {"enabled_tools": ["faq"]}  # the stored configuration is untouched
    assert "JAMAIS de diagnostic" in active.effective_instructions and active.instructions == "Clinique"
    assert active.effective_language_config == {"primary": "fr"}


def test_a_version_without_a_pack_has_the_stored_configuration_as_its_effective_one() -> None:
    version = agent_version(None, uuid.uuid4(), tools=["weather"], instructions="Mes instructions", language={"primary": "ar"})
    assert version.effective_tool_config == {"enabled_tools": ["weather"]} and version.effective_instructions == "Mes instructions"
    assert version.effective_language_config == {"primary": "ar"}


def test_a_pack_is_the_default_language_only_when_the_version_names_none() -> None:
    assert agent_version("healthcare", uuid.uuid4(), language={"primary": "en"}).effective_language_config["primary"] == "en"
    assert agent_version("healthcare", uuid.uuid4()).effective_language_config["primary"] == "fr"


# ================================================================== configuration
def test_the_new_settings_have_safe_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("WHATSAPP_PROVIDER", "BUZZBIP_API_KEY", "BUZZBIP_API_URL", "CALENDAR_PROVIDER", "CLINIC_NAME", "CLINIC_ADDRESS"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.whatsapp_provider == "log" and settings.calendar_provider == "log" and settings.buzzbip_api_url == "https://api.buzzbip.com/v1"
    assert settings.buzzbip_api_key in (None, "") and settings.clinic_name in ("Clinique", "")  # nothing real by default; a developer's own .env may fill some


def test_the_example_environment_documents_every_new_variable() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for name in ("WHATSAPP_PROVIDER=log", "BUZZBIP_API_KEY=", "BUZZBIP_API_URL=https://api.buzzbip.com/v1", "CALENDAR_PROVIDER=log", "GOOGLE_CALENDAR_ID=",
                 "GOOGLE_SERVICE_ACCOUNT_JSON=", "CLINIC_NAME=", "CLINIC_ADDRESS=", "CLINIC_PHONE=", "CLINIC_HOURS="):
        assert name in text, name
    assert FAKE_KEY not in text and "sk-" not in text  # an example file holds no key
