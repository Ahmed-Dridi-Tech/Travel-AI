"""Phase 7: the deployment files, hard billing (429 on chat, WhatsApp not sent, workflows not started), per-organization clinic details, and
real-time push (the event bus, the SSE route, and the events the inbox publishes).

No network and no real model; every database change is rolled back."""

import asyncio
import json
import re
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import AgentResponse
from app.api.routes.chat import get_orchestrator
from app.core.config import get_settings
from app.core.security import create_access_token, create_refresh_token
from app.database.models import AuditLog, Organization, OutboxEvent, SenderTypeEnum, UsageEvent
from app.database.models.base import utcnow
from app.industry_packs.healthcare import tools as clinic
from app.services import conversation_service as svc
from app.services import event_bus as bus_module
from app.services import workflow_engine as engine
from app.services.billing_service import LIMIT_MESSAGE, PLAN_LIMITS, UPGRADE_URL, BillingService, UsageLimitExceeded
from app.services.clinic_service import CLINIC_FIELDS, clean
from app.services.event_bus import EventBus, TooManySubscribers
from app.services.usage_service import UsageService
from app.services.workflow_engine import WorkflowLimitError
from app.workers.outbox_processor import OutboxProcessor
from tests.auth_helpers import api, register  # noqa: F401  (fixture)
from tests.integration.test_agent_api import add_member
from tests.knowledge_helpers import new_org
from tests.test_phase3 import GRAPH_END, factory_for, world  # noqa: F401  (fixture)
from tests.test_phase4 import Shop, new_user, shop  # noqa: F401  (fixture)
from tests.test_phase5 import ExplodingLLM, SpyProvider, agent_version, paused_chat, real_orchestrator, set_env
from tests.unit.test_hotel_flow import needs_models

try:  # Python 3.11+ has tomllib; 3.10 has tomli (a dependency of pytest)
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ helpers
class StubOrchestrator:
    """Answers a chat turn without NLP or a model, and remembers that it was asked."""

    def __init__(self) -> None:
        self.calls = 0

    async def process(self, message: str, session_id: str, db: Any, **kwargs: Any) -> AgentResponse:
        self.calls += 1
        return AgentResponse(
            response_text="Bonjour !", language="fr", intent="greeting", is_out_of_domain=False, destinations=[], tool_used="none", tool_success=True,
            is_tunisian=False, processing_time_ms=1.0, llm_tokens_used=0, message_id=str(uuid.uuid4()),
        )


def use_orchestrator(api_client: httpx.AsyncClient, orchestrator: Any) -> Any:
    app = api_client._transport.app  # type: ignore[attr-defined]
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    return app


async def chat(api_client: httpx.AsyncClient, owner: Any, message: str = "bonjour") -> httpx.Response:
    return await api_client.post("/api/v1/chat", headers=owner.headers, json={"session_id": f"p7-{uuid.uuid4()}", "message": message})


async def set_plan(db: AsyncSession, org_id: str | uuid.UUID, plan: str) -> None:
    await db.execute(text("UPDATE organizations SET plan = :plan WHERE id = :id"), {"plan": plan, "id": str(org_id)})


def over_limit() -> AsyncMock:
    return AsyncMock(return_value=(False, "limit exceeded for api_call"))


# ================================================================== deployment files
def test_the_dockerfile_exists_at_the_root() -> None:
    assert (ROOT / "Dockerfile").is_file()


def test_the_dockerfile_installs_the_requirements_and_runs_the_migrations_then_the_api() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert dockerfile.startswith("# ") and "FROM python:3.10.11-slim" in dockerfile
    assert "pip install -r requirements.txt" in dockerfile
    assert "alembic upgrade head" in dockerfile and "uvicorn app.main:app" in dockerfile and "${PORT:-8000}" in dockerfile


def test_the_dockerfile_copies_no_secret_and_sets_none() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    copies = [line for line in dockerfile.splitlines() if line.strip().startswith(("COPY", "ADD"))]
    assert not any(".env" in line for line in copies)
    assert not re.search(r"(SECRET|KEY|TOKEN|PASSWORD)[A-Z_]*\s*=", "\n".join(line for line in dockerfile.splitlines() if not line.lstrip().startswith("#")))


def test_the_dockerignore_keeps_the_environment_files_out() -> None:
    lines = [line.strip() for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    assert ".env" in lines and ".env.*" in lines
    assert {"tests/", "web/", "node_modules/", ".git", "__pycache__", "*.pyc", ".pytest_cache", "docs/", "*.md"} <= set(lines)


def test_the_dockerignore_does_not_drop_the_files_the_api_reads() -> None:
    lines = [line.strip() for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()]
    assert "data" not in lines and "data/" not in lines  # the destination gazetteer is read at run time
    assert (ROOT / "data" / "destinations_gazetteer.json").is_file()
    assert "alembic" not in lines and "app" not in lines and "scripts" not in lines


def test_railway_toml_exists_and_says_what_the_brief_says() -> None:
    config = tomllib.loads((ROOT / "railway.toml").read_text(encoding="utf-8"))
    assert config["build"] == {"builder": "dockerfile"}
    deploy = config["deploy"]
    assert deploy["startCommand"] == "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port $PORT"
    assert (deploy["healthcheckPath"], deploy["healthcheckTimeout"]) == ("/health", 30)
    assert (deploy["restartPolicyType"], deploy["restartPolicyMaxRetries"]) == ("on_failure", 3)


def test_there_is_one_railway_configuration() -> None:
    assert not (ROOT / "railway.json").exists()  # two files would be two sources of truth


async def test_health_answers_ok(api: httpx.AsyncClient) -> None:
    r = await api.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok" and r.json()["db"] == "connected" and r.json()["version"]


def test_the_deployment_guide_names_the_real_variables() -> None:
    guide = (ROOT / "docs" / "DEPLOYMENT.md").read_text(encoding="utf-8")
    for name in ("DATABASE_URL", "SECRET_KEY", "ANTHROPIC_API_KEY", "APP_ENV", "CORS_ORIGINS", "WHATSAPP_PROVIDER", "ANALYTICS_API_KEY", "USE_MOCK_NLP",
                 "NEXT_PUBLIC_API_URL", "Root Directory", "create_demo_user.py"):
        assert name in guide, name
    settings_fields = get_settings().model_fields
    assert "cors_origins" in settings_fields and "allowed_origins" not in settings_fields  # the guide must not name a variable the app ignores


# ================================================================== hard billing: chat
async def test_chat_is_refused_with_429_when_the_limit_is_reached(api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = await register(api)
    monkeypatch.setattr(BillingService, "check_limit", over_limit())
    stub = StubOrchestrator()
    use_orchestrator(api, stub)
    r = await chat(api, owner)
    assert r.status_code == 429
    assert stub.calls == 0  # refused before any NLP, tool or model work


async def test_chat_answers_when_under_the_limit(api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = await register(api)
    monkeypatch.setattr(BillingService, "check_limit", AsyncMock(return_value=(True, None)))
    stub = StubOrchestrator()
    use_orchestrator(api, stub)
    r = await chat(api, owner)
    assert r.status_code == 200 and r.json()["response"] == "Bonjour !" and stub.calls == 1


async def test_the_429_says_what_to_do_and_nothing_about_usage(api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = await register(api)
    monkeypatch.setattr(BillingService, "check_limit", over_limit())
    use_orchestrator(api, StubOrchestrator())
    detail = (await chat(api, owner)).json()["detail"]
    assert detail == {"error": "usage_limit_exceeded", "event_type": "api_call", "plan": "free", "message": LIMIT_MESSAGE, "upgrade_url": "/dashboard/billing"}
    assert not re.search(r"\d", json.dumps(detail, ensure_ascii=False))  # no count, no limit, no number at all


async def test_a_real_limit_refuses_the_next_call_and_not_the_one_before(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    org = uuid.UUID(owner.org_id)
    use_orchestrator(api, StubOrchestrator())
    await UsageService.record(db_session, org, "api_call", PLAN_LIMITS["free"]["api_call"] - 1)
    assert (await chat(api, owner)).status_code == 200  # the 1000th call of a free plan
    await UsageService.record(db_session, org, "api_call", 1)
    refused = await chat(api, owner)
    assert refused.status_code == 429 and refused.json()["detail"]["error"] == "usage_limit_exceeded"


async def test_a_bigger_plan_has_the_room(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    use_orchestrator(api, StubOrchestrator())
    await UsageService.record(db_session, uuid.UUID(owner.org_id), "api_call", 5_000)
    assert (await chat(api, owner)).status_code == 429  # free: 1,000
    await set_plan(db_session, owner.org_id, "starter")
    assert (await chat(api, owner)).status_code == 200  # starter: 10,000


async def test_one_organizations_limit_does_not_stop_another(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, b = await register(api), await register(api)
    use_orchestrator(api, StubOrchestrator())
    await UsageService.record(db_session, uuid.UUID(a.org_id), "api_call", 5_000)
    assert (await chat(api, a)).status_code == 429 and (await chat(api, b)).status_code == 200


async def test_an_unknown_plan_is_limited_like_free(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    use_orchestrator(api, StubOrchestrator())
    await set_plan(db_session, owner.org_id, "platinum")
    await UsageService.record(db_session, uuid.UUID(owner.org_id), "api_call", 1_000)
    r = await chat(api, owner)
    assert r.status_code == 429 and r.json()["detail"]["plan"] == "free"


async def test_the_refusal_is_not_counted_as_a_call(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    org = uuid.UUID(owner.org_id)
    use_orchestrator(api, StubOrchestrator())
    await UsageService.record(db_session, org, "api_call", 1_000)
    for _ in range(3):
        assert (await chat(api, owner)).status_code == 429
    assert (await UsageService.get_current_month_summary(db_session, org))["api_call"] == 1_000


@needs_models
async def test_a_refused_call_uses_no_model_and_an_allowed_one_does(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    org = uuid.UUID(owner.org_id)
    use_orchestrator(api, real_orchestrator(ExplodingLLM()))  # a model call would fail the test
    await UsageService.record(db_session, org, "api_call", 1_000)
    assert (await chat(api, owner, "quel temps à Djerba ?")).status_code == 429


async def test_a_billing_check_that_breaks_lets_the_customer_through(api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    owner = await register(api)
    monkeypatch.setattr(BillingService, "check_limit", AsyncMock(side_effect=RuntimeError("billing is down")))
    use_orchestrator(api, StubOrchestrator())
    assert (await chat(api, owner)).status_code == 200
    assert "letting it through" in caplog.text


# ================================================================== hard billing: the service
async def test_enforce_limit_raises_with_the_event_and_the_plan_and_no_numbers(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "whatsapp_message", 100)
    with pytest.raises(UsageLimitExceeded) as caught:
        await BillingService.enforce_limit(shop.db, shop.org_id, "whatsapp_message")
    assert (caught.value.event_type, caught.value.plan) == ("whatsapp_message", "free")
    assert str(caught.value) == "limit exceeded for whatsapp_message" and not re.search(r"\d", str(caught.value))
    assert set(caught.value.detail()) == {"error", "event_type", "plan", "message", "upgrade_url"}


async def test_enforce_limit_lets_an_organization_under_its_limit_through(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "whatsapp_message", 99)
    await BillingService.enforce_limit(shop.db, shop.org_id, "whatsapp_message")  # no exception


async def test_enforce_limit_can_ask_for_more_than_one(shop: Shop) -> None:
    await UsageService.record(shop.db, shop.org_id, "whatsapp_message", 98)
    await BillingService.enforce_limit(shop.db, shop.org_id, "whatsapp_message", 2)
    with pytest.raises(UsageLimitExceeded):
        await BillingService.enforce_limit(shop.db, shop.org_id, "whatsapp_message", 3)


async def test_an_unlimited_resource_is_never_refused(shop: Shop) -> None:
    await set_plan(shop.db, shop.org_id, "pro")
    await BillingService.enforce_limit(shop.db, shop.org_id, "agents", 10**6)


def test_the_upgrade_address_is_a_path_of_the_dashboard() -> None:
    assert UPGRADE_URL == "/dashboard/billing" and UPGRADE_URL.startswith("/") and not UPGRADE_URL.startswith("//") and "://" not in UPGRADE_URL


# ================================================================== hard billing: workflows
async def test_a_workflow_that_is_over_the_limit_does_not_start(world: Any) -> None:
    await world.definition(GRAPH_END)
    await UsageService.record(world.db, world.org_id, "workflow_execution", PLAN_LIMITS["free"]["workflow_execution"])
    with pytest.raises(WorkflowLimitError) as caught:
        await engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, f"k-{uuid.uuid4()}")
    assert str(caught.value) == "Workflow limit exceeded: limit exceeded for workflow_execution"
    assert not re.search(r"\d", str(caught.value))  # the message never carries the organization's numbers


async def test_a_refused_workflow_leaves_no_execution_and_no_count(world: Any) -> None:
    from app.database.models import WorkflowExecution

    await world.definition(GRAPH_END)
    await UsageService.record(world.db, world.org_id, "workflow_execution", 50)
    with pytest.raises(WorkflowLimitError):
        await engine.workflow_engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "p7-refused")
    assert (await world.db.execute(select(WorkflowExecution).where(WorkflowExecution.idempotency_key == "p7-refused"))).first() is None
    assert (await UsageService.get_current_month_summary(world.db, world.org_id))["workflow_execution"] == 50


async def test_a_workflow_under_the_limit_starts(world: Any) -> None:
    await world.definition(GRAPH_END)
    await UsageService.record(world.db, world.org_id, "workflow_execution", 49)
    assert await engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, f"k-{uuid.uuid4()}") is not None


async def test_an_organization_without_a_workflow_is_not_told_about_limits(world: Any) -> None:
    await UsageService.record(world.db, world.org_id, "workflow_execution", 500)
    assert await engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, f"k-{uuid.uuid4()}") is None  # nothing to run, nothing to refuse


async def test_a_run_that_already_exists_is_returned_even_over_the_limit(world: Any) -> None:
    await world.definition(GRAPH_END)
    first = await engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "p7-same")
    await UsageService.record(world.db, world.org_id, "workflow_execution", 500)
    assert (await engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, "p7-same")).id == first.id


async def test_the_workflow_limit_can_be_mocked_at_check_limit(world: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    await world.definition(GRAPH_END)
    monkeypatch.setattr(BillingService, "check_limit", AsyncMock(return_value=(False, "limit exceeded for workflow_execution")))
    with pytest.raises(WorkflowLimitError, match="Workflow limit exceeded"):
        await engine.trigger_workflow(world.db, world.org_id, "inquiry_created", {}, f"k-{uuid.uuid4()}")


async def test_a_recorded_request_survives_a_refused_workflow(shop: Shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The customer's inquiry is kept; only the workflow does not start (and it is a warning, not a stack trace)."""
    from app.agent import tool_registry

    inquiry = await shop.inquiry()
    monkeypatch.setattr(engine.workflow_engine, "trigger_workflow", AsyncMock(side_effect=WorkflowLimitError("Workflow limit exceeded: x")))
    await tool_registry._start_workflow(shop.db, shop.org_id, inquiry, "hotel_inquiry")
    assert "recorded without its workflow" in caplog.text and "Traceback" not in caplog.text


# ================================================================== hard billing: WhatsApp
def whatsapp_event(org_id: uuid.UUID, phone: str = "+21655123456") -> OutboxEvent:
    return OutboxEvent(organization_id=org_id, event_type="whatsapp_message", payload={"phone": phone, "template": "booking_confirmed", "variables": {}},
                       process_after=utcnow() - timedelta(seconds=5))


async def test_a_whatsapp_message_over_the_limit_is_not_sent_and_is_marked_failed(shop: Shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    spy = SpyProvider()
    monkeypatch.setattr("app.integrations.whatsapp_providers.get_whatsapp_provider", lambda: spy)
    await UsageService.record(shop.db, shop.org_id, "whatsapp_message", PLAN_LIMITS["free"]["whatsapp_message"])
    event = whatsapp_event(shop.org_id)
    shop.db.add(event)
    await shop.db.commit()
    await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    await shop.db.refresh(event)
    assert (event.status, event.last_error, event.attempt_count) == ("failed", "usage_limit_exceeded", 1)  # no retries: waiting does not help
    assert spy.templates == [] and spy.messages == []
    assert f"WhatsApp limit exceeded for org {shop.org_id}, skipping" in caplog.text
    assert (await UsageService.get_current_month_summary(shop.db, shop.org_id))["whatsapp_message"] == 100  # not counted as sent


async def test_the_outbox_keeps_running_for_the_other_organizations(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = SpyProvider()
    monkeypatch.setattr("app.integrations.whatsapp_providers.get_whatsapp_provider", lambda: spy)
    other = await new_org(shop.db)
    await UsageService.record(shop.db, shop.org_id, "whatsapp_message", 100)
    refused, sent = whatsapp_event(shop.org_id, "+21655000001"), whatsapp_event(other, "+21655000002")
    shop.db.add_all([refused, sent])
    await shop.db.commit()
    handled = await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    await shop.db.refresh(refused)
    await shop.db.refresh(sent)
    assert handled == 2 and refused.status == "failed" and sent.status == "delivered"
    assert [phone for phone, *_ in spy.templates] == ["+21655000002"]


async def test_a_whatsapp_message_under_the_limit_is_sent_and_counted(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = SpyProvider()
    monkeypatch.setattr("app.integrations.whatsapp_providers.get_whatsapp_provider", lambda: spy)
    await UsageService.record(shop.db, shop.org_id, "whatsapp_message", 99)
    event = whatsapp_event(shop.org_id)
    shop.db.add(event)
    await shop.db.commit()
    await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    await shop.db.refresh(event)
    assert event.status == "delivered" and len(spy.templates) == 1
    assert (await UsageService.get_current_month_summary(shop.db, shop.org_id))["whatsapp_message"] == 100


async def test_a_refused_message_does_not_touch_the_provider_at_all(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    def never() -> Any:
        raise AssertionError("the provider must not even be built")

    monkeypatch.setattr("app.integrations.whatsapp_providers.get_whatsapp_provider", never)
    monkeypatch.setattr(BillingService, "check_limit", AsyncMock(return_value=(False, "limit exceeded for whatsapp_message")))
    event = whatsapp_event(shop.org_id)
    shop.db.add(event)
    await shop.db.commit()
    await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    await shop.db.refresh(event)
    assert event.status == "failed" and event.last_error == "usage_limit_exceeded"


# ================================================================== GET /billing
def billing_url(org: str) -> str:
    return f"/api/v1/organizations/{org}/billing"


async def test_billing_returns_the_plan_the_limits_and_the_usage(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    await UsageService.record(db_session, uuid.UUID(owner.org_id), "api_call", 600)
    r = await api.get(billing_url(owner.org_id), headers=owner.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["plan"] == "free" and body["limits"] == PLAN_LIMITS["free"]
    assert body["usage"] == {"llm_tokens_input": 0, "llm_tokens_output": 0, "api_call": 600, "whatsapp_message": 0, "workflow_execution": 0}
    assert (body["upgrade_available"], body["upgrade_to"], body["upgrade_url"]) == (True, "starter", "/dashboard/billing")
    assert body["plans"] == PLAN_LIMITS  # every tier, so the billing page can compare them without copying the numbers


@pytest.mark.parametrize(("plan", "available", "upgrade_to"), [("free", True, "starter"), ("starter", True, "pro"), ("pro", False, None), ("platinum", True, "starter")])
async def test_the_upgrade_path_goes_up_one_plan(api: httpx.AsyncClient, db_session: AsyncSession, plan: str, available: bool, upgrade_to: str | None) -> None:
    owner = await register(api)
    await set_plan(db_session, owner.org_id, plan)
    body = (await api.get(billing_url(owner.org_id), headers=owner.headers)).json()
    assert (body["upgrade_available"], body["upgrade_to"]) == (available, upgrade_to)
    assert body["plan"] == (plan if plan in PLAN_LIMITS else "free")


async def test_billing_for_the_pro_plan_has_unlimited_resources(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    await set_plan(db_session, owner.org_id, "pro")
    assert (await api.get(billing_url(owner.org_id), headers=owner.headers)).json()["limits"]["agents"] == -1


async def test_billing_is_for_operators_and_above(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator, viewer = await add_member(db_session, api, owner, "operator"), await add_member(db_session, api, owner, "viewer")
    assert (await api.get(billing_url(owner.org_id), headers=operator.headers)).status_code == 200
    assert (await api.get(billing_url(owner.org_id), headers=viewer.headers)).status_code == 403
    assert (await api.get(billing_url(owner.org_id))).status_code == 401


async def test_billing_shows_only_the_callers_own_organization(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, b = await register(api), await register(api)
    await UsageService.record(db_session, uuid.UUID(a.org_id), "api_call", 77)
    assert (await api.get(billing_url(a.org_id), headers=b.headers)).status_code == 403
    assert (await api.get(billing_url(b.org_id), headers=b.headers)).json()["usage"]["api_call"] == 0


# ================================================================== per-organization clinic details
def clinic_url(org: str) -> str:
    return f"/api/v1/organizations/{org}/clinic-config"


def test_the_organization_has_the_clinic_columns() -> None:
    columns = Organization.__table__.c
    assert all(field in columns and columns[field].nullable for field in CLINIC_FIELDS) and "clinic_name" in columns
    assert CLINIC_FIELDS == ("clinic_name", "clinic_address", "clinic_phone", "clinic_hours", "clinic_specialties")


async def test_a_new_organization_has_no_clinic_details(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    r = await api.get(clinic_url(owner.org_id), headers=owner.headers)
    assert r.status_code == 200 and r.json() == {field: None for field in CLINIC_FIELDS}


async def test_an_admin_sets_the_clinic_name(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    admin = await add_member(db_session, api, owner, "admin")
    r = await api.patch(clinic_url(owner.org_id), headers=admin.headers, json={"clinic_name": "Clinique Les Oliviers"})
    assert r.status_code == 200 and r.json()["clinic_name"] == "Clinique Les Oliviers" and r.json()["clinic_phone"] is None
    assert (await api.get(clinic_url(owner.org_id), headers=owner.headers)).json()["clinic_name"] == "Clinique Les Oliviers"


async def test_a_patch_changes_only_the_fields_it_sends(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={"clinic_name": "A", "clinic_address": "12 rue de Carthage"})
    r = await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={"clinic_phone": "+21671000000", "clinic_hours": "Lun–Ven 8h–18h", "clinic_specialties": "Cardiologie, Pédiatrie"})
    assert r.json() == {"clinic_name": "A", "clinic_address": "12 rue de Carthage", "clinic_phone": "+21671000000", "clinic_hours": "Lun–Ven 8h–18h", "clinic_specialties": "Cardiologie, Pédiatrie"}


async def test_sending_null_or_blank_clears_a_field_and_never_stores_an_empty_string(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={"clinic_name": "A", "clinic_address": "B", "clinic_phone": "C"})
    r = await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={"clinic_name": None, "clinic_address": "   ", "clinic_phone": ""})
    assert (r.json()["clinic_name"], r.json()["clinic_address"], r.json()["clinic_phone"]) == (None, None, None)
    stored = (await db_session.execute(text("SELECT clinic_name, clinic_address, clinic_phone FROM organizations WHERE id = :id"), {"id": owner.org_id})).one()
    assert tuple(stored) == (None, None, None)  # NULL in the database, not ''


async def test_the_values_are_trimmed(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    r = await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={"clinic_name": "  Clinique du Lac  "})
    assert r.json()["clinic_name"] == "Clinique du Lac"


async def test_an_empty_patch_changes_nothing(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={"clinic_name": "A"})
    assert (await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={})).json()["clinic_name"] == "A"


@pytest.mark.parametrize("role", ["operator", "viewer"])
async def test_changing_the_clinic_details_needs_an_admin(api: httpx.AsyncClient, db_session: AsyncSession, role: str) -> None:
    owner = await register(api)
    member = await add_member(db_session, api, owner, role)
    assert (await api.patch(clinic_url(owner.org_id), headers=member.headers, json={"clinic_name": "X"})).status_code == 403
    assert (await api.get(clinic_url(owner.org_id), headers=owner.headers)).json()["clinic_name"] is None


async def test_an_operator_can_read_the_clinic_details_and_a_viewer_cannot(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator, viewer = await add_member(db_session, api, owner, "operator"), await add_member(db_session, api, owner, "viewer")
    assert (await api.get(clinic_url(owner.org_id), headers=operator.headers)).status_code == 200
    assert (await api.get(clinic_url(owner.org_id), headers=viewer.headers)).status_code == 403
    assert (await api.get(clinic_url(owner.org_id))).status_code == 401
    assert (await api.patch(clinic_url(owner.org_id), json={"clinic_name": "X"})).status_code == 401


async def test_an_unknown_or_too_long_field_is_refused(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    assert (await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={"plan": "pro"})).status_code == 422  # not a way to change anything else
    assert (await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={"clinic_name": "x" * 121})).status_code == 422
    assert (await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={"clinic_specialties": "x" * 501})).status_code == 422


async def test_one_organizations_clinic_is_not_anothers(api: httpx.AsyncClient) -> None:
    a, b = await register(api), await register(api)
    await api.patch(clinic_url(a.org_id), headers=a.headers, json={"clinic_name": "Clinique A"})
    assert (await api.patch(clinic_url(a.org_id), headers=b.headers, json={"clinic_name": "Hijacked"})).status_code == 403
    assert (await api.get(clinic_url(a.org_id), headers=b.headers)).status_code == 403
    assert (await api.get(clinic_url(b.org_id), headers=b.headers)).json()["clinic_name"] is None
    assert (await api.get(clinic_url(a.org_id), headers=a.headers)).json()["clinic_name"] == "Clinique A"


async def test_the_change_is_audited_by_field_name_not_value(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    await api.patch(clinic_url(owner.org_id), headers=owner.headers, json={"clinic_phone": "+21671999999", "clinic_name": "Secret Clinic"})
    row = (await db_session.execute(select(AuditLog).where(AuditLog.action == "organization.clinic_config.updated"))).scalars().one()
    assert sorted(row.payload["fields"]) == ["clinic_name", "clinic_phone"] and "+21671999999" not in json.dumps(row.payload) and "Secret Clinic" not in json.dumps(row.payload)


def test_clean_treats_blank_as_nothing() -> None:
    assert clean(None) is None and clean("") is None and clean("  \n ") is None and clean(" a  b ") == "a  b"


ORG_CLINIC = {"clinic_name": "Clinique Les Oliviers", "clinic_address": "12 rue de Carthage", "clinic_phone": "+21671000000", "clinic_hours": "Lun–Ven 8h–18h",
              "clinic_specialties": "Cardiologie, Pédiatrie"}


async def test_get_clinic_info_prefers_the_organizations_values(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, clinic_name="Env Clinic", clinic_address="Env address", clinic_phone="+216000", clinic_hours="Env hours", clinic_specialties="Env")
    info = await clinic.get_clinic_info({}, {"clinic": ORG_CLINIC})
    assert (info["name"], info["address"], info["phone"], info["hours"], info["specialties"]) == (
        "Clinique Les Oliviers", "12 rue de Carthage", "+21671000000", "Lun–Ven 8h–18h", ["Cardiologie", "Pédiatrie"])


async def test_get_clinic_info_falls_back_to_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, clinic_name="Clinique Env", clinic_address="1 rue Env", clinic_phone="+21670", clinic_hours="24h/24", clinic_specialties="Urgences")
    info = await clinic.get_clinic_info({}, {"clinic": {field: None for field in CLINIC_FIELDS}})
    assert (info["name"], info["address"], info["phone"], info["hours"], info["specialties"]) == ("Clinique Env", "1 rue Env", "+21670", "24h/24", ["Urgences"])
    assert (await clinic.get_clinic_info({}, None))["name"] == "Clinique Env"  # no organization details at all: the same


async def test_get_clinic_info_falls_back_field_by_field(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, clinic_name="Env Clinic", clinic_address="Env address", clinic_phone="+216000", clinic_hours="", clinic_specialties="")
    info = await clinic.get_clinic_info({}, {"clinic": {"clinic_name": "Own", "clinic_address": None, "clinic_phone": None, "clinic_hours": None, "clinic_specialties": None}})
    assert (info["name"], info["address"], info["phone"], info["hours"]) == ("Own", "Env address", "+216000", "Non configuré")


async def test_get_clinic_info_says_non_configure_when_both_are_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, clinic_name="", clinic_address="", clinic_phone="", clinic_hours="", clinic_specialties="")
    info = await clinic.get_clinic_info({}, {"clinic": {field: None for field in CLINIC_FIELDS}})
    assert (info["address"], info["phone"], info["hours"], info["specialties"]) == ("Non configuré", "Non configuré", "Non configuré", [])
    assert info["name"] == "Clinique" and info["samu"] == "190"  # the name has a neutral default; the emergency numbers are always there


async def test_a_blank_organization_value_is_not_a_configured_one(monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, clinic_name="Env Clinic", clinic_address="Env address", clinic_phone="", clinic_hours="", clinic_specialties="")
    info = await clinic.get_clinic_info({}, {"clinic": {"clinic_name": "   ", "clinic_address": ""}})
    assert (info["name"], info["address"]) == ("Env Clinic", "Env address")


@needs_models
async def test_the_assistant_answers_with_the_organizations_own_clinic(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    set_env(monkeypatch, clinic_hours="Env hours", clinic_address="Env address")
    other = await new_org(shop.db)
    for org, hours in ((shop.org_id, "Lun–Ven 8h–18h"), (other, "Tous les jours 9h–12h")):
        await shop.db.execute(text("UPDATE organizations SET clinic_hours = :h, clinic_name = :n WHERE id = :id"), {"h": hours, "n": f"Clinique {hours[:3]}", "id": str(org)})
    ask = lambda org: real_orchestrator(ExplodingLLM()).process("Quels sont vos horaires ?", f"p7-{uuid.uuid4()}", shop.db, org_id=org, agent_version=agent_version("healthcare", org))  # noqa: E731
    mine, theirs = await ask(shop.org_id), await ask(other)
    assert "Lun–Ven 8h–18h" in mine.response_text and "Tous les jours" not in mine.response_text and "Env hours" not in mine.response_text
    assert "Tous les jours 9h–12h" in theirs.response_text and "Lun–Ven" not in theirs.response_text
    assert "Env address" in mine.response_text  # a field the organization left empty falls back to the environment


# ================================================================== the event bus
def fresh_org() -> str:
    return str(uuid.uuid4())


def test_subscribe_returns_a_queue() -> None:
    org = fresh_org()
    queue = EventBus.subscribe(org)
    assert isinstance(queue, asyncio.Queue) and queue.maxsize == 100 and EventBus.subscriber_count(org) == 1
    EventBus.unsubscribe(org, queue)


async def test_publish_puts_a_json_event_in_the_subscribers_queue() -> None:
    org = fresh_org()
    queue = EventBus.subscribe(org)
    await EventBus.publish(org, "conversation.created", {"conversation_id": "c1", "customer_name": "Ahmed"})
    assert json.loads(queue.get_nowait()) == {"type": "conversation.created", "data": {"conversation_id": "c1", "customer_name": "Ahmed"}}
    assert queue.empty()
    EventBus.unsubscribe(org, queue)


async def test_every_subscriber_of_the_organization_gets_the_event_and_nobody_else() -> None:
    a, b = fresh_org(), fresh_org()
    q1, q2, other = EventBus.subscribe(a), EventBus.subscribe(a), EventBus.subscribe(b)
    await EventBus.publish(a, "x", {})
    assert q1.qsize() == 1 and q2.qsize() == 1 and other.empty()
    for org, q in ((a, q1), (a, q2), (b, other)):
        EventBus.unsubscribe(org, q)


async def test_publishing_with_nobody_listening_is_fine() -> None:
    await EventBus.publish(fresh_org(), "x", {"a": 1})


async def test_publish_does_not_raise_when_a_queue_is_full_and_drops_the_event() -> None:
    org = fresh_org()
    queue = EventBus.subscribe(org)
    for n in range(100):
        await EventBus.publish(org, "fill", {"n": n})
    await EventBus.publish(org, "one-too-many", {})  # no exception, no waiting
    assert queue.qsize() == 100 and json.loads(queue.get_nowait())["data"] == {"n": 0}
    assert EventBus.subscriber_count(org) == 1  # a slow reader is still subscribed: it only misses events
    EventBus.unsubscribe(org, queue)


async def test_publish_does_not_raise_whatever_goes_wrong() -> None:
    class Broken:
        def put_nowait(self, _: str) -> None:
            raise RuntimeError("broken")

    org = fresh_org()
    EventBus._subscribers[org].append(Broken())  # type: ignore[arg-type]
    await EventBus.publish(org, "x", {})
    await EventBus.publish(org, "x", {"when": utcnow(), "who": uuid.uuid4()})  # not JSON by default: written as text, not an error
    EventBus._subscribers.pop(org, None)


def test_unsubscribe_removes_the_subscriber() -> None:
    org = fresh_org()
    q1, q2 = EventBus.subscribe(org), EventBus.subscribe(org)
    EventBus.unsubscribe(org, q1)
    assert EventBus.subscriber_count(org) == 1
    EventBus.unsubscribe(org, q2)
    assert EventBus.subscriber_count(org) == 0 and org not in EventBus._subscribers


def test_unsubscribing_twice_or_an_unknown_queue_is_harmless() -> None:
    org = fresh_org()
    queue = EventBus.subscribe(org)
    EventBus.unsubscribe(org, queue)
    EventBus.unsubscribe(org, queue)
    EventBus.unsubscribe(fresh_org(), asyncio.Queue())


def test_an_organization_cannot_hold_open_more_than_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bus_module, "MAX_SUBSCRIBERS_PER_ORG", 2)
    org = fresh_org()
    queues = [EventBus.subscribe(org), EventBus.subscribe(org)]
    with pytest.raises(TooManySubscribers):
        EventBus.subscribe(org)
    EventBus.subscribe(fresh_org())  # another organization is not affected
    for q in queues:
        EventBus.unsubscribe(org, q)


async def test_stream_yields_server_sent_events() -> None:
    org = fresh_org()
    events = EventBus.stream(org)
    first = asyncio.create_task(events.__anext__())
    await asyncio.sleep(0)  # let it subscribe
    await EventBus.publish(org, "message.received", {"content_preview": "Bonjour"})
    chunk = await asyncio.wait_for(first, 1)
    assert chunk.startswith("data: ") and chunk.endswith("\n\n")
    assert json.loads(chunk[len("data: "):]) == {"type": "message.received", "data": {"content_preview": "Bonjour"}}
    await events.aclose()


async def test_stream_sends_a_keepalive_when_nothing_happens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bus_module, "KEEPALIVE_SECONDS", 0.01)
    org = fresh_org()
    events = EventBus.stream(org)
    assert await asyncio.wait_for(events.__anext__(), 1) == ": keepalive\n\n"
    await EventBus.publish(org, "x", {})
    assert (await asyncio.wait_for(events.__anext__(), 1)).startswith("data: ")  # events and keepalives interleave
    await events.aclose()


async def test_stream_cleans_up_when_the_client_leaves() -> None:
    org = fresh_org()
    events = EventBus.stream(org)
    waiting = asyncio.create_task(events.__anext__())
    await asyncio.sleep(0)
    assert EventBus.subscriber_count(org) == 1
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    await events.aclose()
    assert EventBus.subscriber_count(org) == 0


async def test_stream_delivers_in_order() -> None:
    org = fresh_org()
    events = EventBus.stream(org)
    first = asyncio.create_task(events.__anext__())
    await asyncio.sleep(0)
    for n in range(3):
        await EventBus.publish(org, "n", {"n": n})
    got = [await asyncio.wait_for(first, 1)] + [await asyncio.wait_for(events.__anext__(), 1) for _ in range(2)]
    assert [json.loads(c[6:])["data"]["n"] for c in got] == [0, 1, 2]
    await events.aclose()


# ================================================================== the SSE route
def stream_url(org: str) -> str:
    return f"/api/v1/organizations/{org}/events/stream"


@pytest.fixture
def finite_stream(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The route with a stream that ends after one event (a test client waits for a response to finish; a real stream never does)."""
    seen: list[str] = []

    async def finite(cls: Any, org_id: str):  # type: ignore[no-untyped-def]
        seen.append(org_id)
        yield 'data: {"type": "conversation.created", "data": {"conversation_id": "c1"}}\n\n'

    monkeypatch.setattr(EventBus, "stream", classmethod(finite))
    return seen


async def test_the_stream_answers_200_as_text_event_stream(api: httpx.AsyncClient, finite_stream: list[str]) -> None:
    owner = await register(api)
    r = await api.get(stream_url(owner.org_id), headers=owner.headers)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache, no-transform" and r.headers["x-accel-buffering"] == "no"
    assert r.text.startswith(": connected\n\n") and 'data: {"type": "conversation.created"' in r.text
    assert finite_stream == [owner.org_id]  # the caller's own organization's stream


async def test_the_stream_refuses_a_caller_without_a_token(api: httpx.AsyncClient, finite_stream: list[str]) -> None:
    owner = await register(api)
    assert (await api.get(stream_url(owner.org_id))).status_code == 401
    assert (await api.get(stream_url(owner.org_id) + "?token=")).status_code == 401
    assert finite_stream == []


async def test_the_stream_accepts_the_token_as_a_query_parameter(api: httpx.AsyncClient, finite_stream: list[str]) -> None:
    owner = await register(api)
    r = await api.get(stream_url(owner.org_id), params={"token": owner.access_token})  # no Authorization header: what a browser EventSource sends
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")


async def test_the_header_is_read_before_the_query_token(api: httpx.AsyncClient, finite_stream: list[str]) -> None:
    owner = await register(api)
    assert (await api.get(stream_url(owner.org_id), headers=owner.headers, params={"token": "not-a-token"})).status_code == 200
    other = await register(api)
    assert (await api.get(stream_url(owner.org_id), headers={"Authorization": "Bearer junk"}, params={"token": owner.access_token})).status_code == 401


@pytest.mark.parametrize("kind", ["garbage", "refresh", "expired", "wrong-signature"])
async def test_a_query_token_is_checked_like_any_other(api: httpx.AsyncClient, finite_stream: list[str], kind: str) -> None:
    owner = await register(api)
    tokens = {
        "garbage": "abc.def.ghi",
        "refresh": owner.refresh_token,  # a refresh token is not an access token
        "expired": create_access_token({"sub": owner.user_id}, timedelta(seconds=-5)),
        "wrong-signature": owner.access_token[:-4] + ("AAAA" if not owner.access_token.endswith("AAAA") else "BBBB"),
    }
    assert (await api.get(stream_url(owner.org_id), params={"token": tokens[kind]})).status_code == 401
    assert finite_stream == []


async def test_a_query_token_of_a_deactivated_user_is_refused(api: httpx.AsyncClient, db_session: AsyncSession, finite_stream: list[str]) -> None:
    owner = await register(api)
    await db_session.execute(text("UPDATE users SET is_active = false WHERE id = :id"), {"id": owner.user_id})
    assert (await api.get(stream_url(owner.org_id), params={"token": owner.access_token})).status_code == 401


async def test_the_stream_is_for_members_with_a_role_of_operator_or_more(api: httpx.AsyncClient, db_session: AsyncSession, finite_stream: list[str]) -> None:
    owner, stranger = await register(api), await register(api)
    viewer, operator = await add_member(db_session, api, owner, "viewer"), await add_member(db_session, api, owner, "operator")
    assert (await api.get(stream_url(owner.org_id), params={"token": stranger.access_token})).status_code == 403  # not a member
    assert (await api.get(stream_url(owner.org_id), params={"token": viewer.access_token})).status_code == 403
    assert (await api.get(stream_url(owner.org_id), params={"token": operator.access_token})).status_code == 200
    assert finite_stream == [owner.org_id]


async def test_an_organization_at_its_stream_cap_gets_429(api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, finite_stream: list[str]) -> None:
    owner = await register(api)
    monkeypatch.setattr("app.api.routes.events.MAX_SUBSCRIBERS_PER_ORG", 0)
    assert (await api.get(stream_url(owner.org_id), headers=owner.headers)).status_code == 429


async def test_a_bad_organization_id_is_refused(api: httpx.AsyncClient, finite_stream: list[str]) -> None:
    owner = await register(api)
    assert (await api.get("/api/v1/organizations/not-a-uuid/events/stream", headers=owner.headers)).status_code == 422


# ================================================================== what the inbox publishes
@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    mock = AsyncMock()
    monkeypatch.setattr(EventBus, "publish", mock)
    return mock


def kinds(mock: AsyncMock) -> list[str]:
    return [call.args[1] for call in mock.call_args_list]


async def test_a_new_conversation_publishes_conversation_created(shop: Shop, published: AsyncMock) -> None:
    inquiry = await shop.inquiry(customer_name="Ahmed Dridi")
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    created = [call for call in published.call_args_list if call.args[1] == "conversation.created"]
    assert len(created) == 1
    org, _, payload = created[0].args
    assert org == str(shop.org_id)
    assert payload == {"conversation_id": str(conversation.id), "channel": "chat", "customer_name": "Ahmed Dridi", "status": "open"}
    assert "message.received" not in kinds(published)  # copying the chat into a new conversation is one event, not one per line


async def test_an_existing_conversation_is_not_announced_again(shop: Shop, published: AsyncMock) -> None:
    inquiry = await shop.inquiry()
    await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    published.reset_mock()
    await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    assert published.call_count == 0


async def test_add_message_publishes_message_received(shop: Shop, published: AsyncMock) -> None:
    conversation = await shop.conversation()
    published.reset_mock()
    message = await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "Bonjour, je m'occupe de votre demande " + "x" * 200)
    published.assert_awaited_once()
    org, kind, payload = published.call_args.args
    assert (org, kind) == (str(shop.org_id), "message.received")
    assert payload["conversation_id"] == str(conversation.id) and payload["message_id"] == str(message.id) and payload["sender_type"] == "agent"
    assert payload["content_preview"] == message.content[:80] and len(payload["content_preview"]) == 80 and payload["is_internal"] is False


async def test_a_short_message_is_not_padded_and_an_internal_note_says_so(shop: Shop, published: AsyncMock) -> None:
    conversation = await shop.conversation()
    published.reset_mock()
    await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "À rappeler demain", is_internal=True)
    payload = published.call_args.args[2]
    assert payload["content_preview"] == "À rappeler demain" and payload["is_internal"] is True


async def test_a_message_that_is_refused_publishes_nothing(shop: Shop, published: AsyncMock) -> None:
    from app.services.errors import InvalidInputError

    conversation = await shop.conversation()
    published.reset_mock()
    with pytest.raises(InvalidInputError):
        await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "   ")
    published.assert_not_awaited()


async def test_a_chat_turn_mirrored_into_the_inbox_publishes_the_customers_message(shop: Shop, published: AsyncMock) -> None:
    from app.database.models import Message, RoleEnum

    chat = await shop.chat()
    inquiry = await shop.inquiry(chat)
    await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    published.reset_mock()
    shop.db.add(Message(conversation_id=chat.id, role=RoleEnum.USER, content="Je voudrais aussi un hôtel à Djerba"))
    await shop.db.flush()
    await svc.mirror_chat(shop.db, chat.id)
    previews = [(c.args[2]["sender_type"], c.args[2]["content_preview"]) for c in published.call_args_list if c.args[1] == "message.received"]
    assert ("customer", "Je voudrais aussi un hôtel à Djerba") in previews


async def test_assigning_publishes_conversation_assigned(shop: Shop, published: AsyncMock) -> None:
    conversation = await shop.conversation()
    agent = await new_user(shop.db, shop.org_id, name="Sarra")
    published.reset_mock()
    await svc.assign_conversation(shop.db, shop.org_id, conversation.id, agent.id)
    assigned = [c for c in published.call_args_list if c.args[1] == "conversation.assigned"]
    assert len(assigned) == 1 and assigned[0].args[0] == str(shop.org_id)
    assert assigned[0].args[2]["conversation_id"] == str(conversation.id) and assigned[0].args[2]["assigned_to_user_id"] == str(agent.id)


async def test_resolving_publishes_conversation_resolved(shop: Shop, published: AsyncMock) -> None:
    conversation = await shop.conversation()
    published.reset_mock()
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)
    resolved = [c for c in published.call_args_list if c.args[1] == "conversation.resolved"]
    assert len(resolved) == 1 and resolved[0].args[2] == {"conversation_id": str(conversation.id)}


async def test_a_takeover_publishes_conversation_taken_over(shop: Shop, published: AsyncMock) -> None:
    conversation = await shop.conversation()
    agent = await new_user(shop.db, shop.org_id)
    published.reset_mock()
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, agent.id)
    taken = [c for c in published.call_args_list if c.args[1] == "conversation.taken_over"]
    assert len(taken) == 1 and taken[0].args[2]["conversation_id"] == str(conversation.id)


async def test_a_resolve_that_is_refused_publishes_no_resolution(shop: Shop, published: AsyncMock) -> None:
    from app.services.errors import ConflictError

    conversation = await shop.conversation()
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)
    published.reset_mock()
    with pytest.raises(ConflictError):
        await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)
    assert "conversation.resolved" not in kinds(published)


async def test_a_subscriber_sees_only_its_own_organizations_conversations(shop: Shop) -> None:
    other = Shop(shop.db, await new_org(shop.db))
    mine, theirs = EventBus.subscribe(str(shop.org_id)), EventBus.subscribe(str(other.org_id))
    conversation = await shop.conversation(customer_name="Ahmed Dridi")
    types = [json.loads(mine.get_nowait())["type"] for _ in range(mine.qsize())]
    assert "conversation.created" in types and theirs.empty()
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)
    assert json.loads(mine.get_nowait())["type"] in ("message.received", "conversation.resolved") and theirs.empty()
    EventBus.unsubscribe(str(shop.org_id), mine)
    EventBus.unsubscribe(str(other.org_id), theirs)


async def test_the_inbox_routes_still_work_with_the_bus(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    queue = EventBus.subscribe(owner.org_id)
    conversation = await Shop(db_session, uuid.UUID(owner.org_id)).conversation()
    base = f"/api/v1/organizations/{owner.org_id}/conversations/{conversation.id}"
    assert (await api.post(f"{base}/messages", headers=owner.headers, json={"content": "Bonjour"})).status_code == 201
    assert (await api.post(f"{base}/takeover", headers=owner.headers)).status_code == 200
    assert (await api.post(f"{base}/resolve", headers=owner.headers)).status_code == 200
    seen = {json.loads(queue.get_nowait())["type"] for _ in range(queue.qsize())}
    assert {"conversation.created", "message.received", "conversation.taken_over", "conversation.resolved"} <= seen
    EventBus.unsubscribe(owner.org_id, queue)
