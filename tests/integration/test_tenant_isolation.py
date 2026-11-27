"""Two organizations on one database must never see, change or hear about each other's data.

Every test registers fresh organizations with random names and credentials; the demo organization is the third tenant."""

import secrets
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.constants import DEMO_ORG_ID
from app.database.models import ApiKey, AuditLog, Conversation, Destination, Inquiry, InquiryStatusEnum, InquiryTypeEnum, Membership, Organization
from app.database.repositories import conversation_repo, destination_repo, inquiry_repo
from app.database.session import get_db
from app.nlp.intent_classifier import PROJECT_ROOT
from tests.auth_helpers import Account, random_org_name, register

_MODELS = PROJECT_ROOT / "data" / "models"
pytestmark = pytest.mark.skipif(
    not (_MODELS / "intent_classifier.pkl").exists() or not (_MODELS / "lid.176.bin").exists(),
    reason="run scripts/download_models.py and scripts/train_intent.py first",
)


@pytest.fixture(scope="module")
def nlp_pipeline() -> Any:
    from app.nlp.pipeline import get_nlp_pipeline

    return get_nlp_pipeline()


@dataclass
class World:
    client: httpx.AsyncClient
    db: AsyncSession
    orchestrator: Any
    a: Account
    b: Account
    key_a: str
    key_b: str


async def new_key(client: httpx.AsyncClient, account: Account, name: str = "widget") -> str:
    r = await client.post(f"/api/v1/organizations/{account.org_id}/api-keys", headers=account.headers, json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()["key"]


@pytest_asyncio.fixture
async def world(db_session: AsyncSession, nlp_pipeline: Any) -> AsyncIterator[World]:
    from app.agent.orchestrator import AgentOrchestrator
    from app.agent.tool_registry import ToolRegistry
    from app.api.routes import auth as auth_routes
    from app.api.routes.chat import get_orchestrator
    from app.integrations.llm.mock import MockLLMProvider
    from app.main import create_app

    auth_routes.login_limiter.reset()
    auth_routes.register_limiter.reset()
    app = create_app()

    async def override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    orchestrator = AgentOrchestrator(
        nlp=nlp_pipeline, tool_registry=ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None), llm=MockLLMProvider(),
    )
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_orchestrator] = lambda: orchestrator
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        a, b = await register(client), await register(client)
        yield World(client, db_session, orchestrator, a, b, await new_key(client, a), await new_key(client, b))
    auth_routes.login_limiter.reset()


def key_header(key: str) -> dict[str, str]:
    return {"X-API-Key": key}


async def chat(w: World, headers: dict[str, str], session: str, message: str = "météo Djerba", **body: Any) -> httpx.Response:
    return await w.client.post("/api/v1/chat", headers=headers, json={"session_id": session, "message": message, **body})


async def add_inquiry(db: AsyncSession, org_id: str | uuid.UUID, status: InquiryStatusEnum = InquiryStatusEnum.PENDING_APPROVAL) -> Inquiry:
    org = uuid.UUID(str(org_id))
    conversation = Conversation(org_id=org, session_id=f"iso-{secrets.token_hex(6)}", language="fr")
    db.add(conversation)
    await db.flush()
    return await inquiry_repo.create(
        db, org_id=org, conversation_id=conversation.id, inquiry_type=InquiryTypeEnum.HOTEL, destination="Sousse", language="fr",
        raw_message="un hôtel à Sousse", status=status, customer_phone="+21655123456",
    )


# ------------------------------------------------------------------ conversations
async def test_org_a_conversation_is_invisible_to_org_b(world: World) -> None:
    session = f"s-{secrets.token_hex(6)}"
    assert (await chat(world, key_header(world.key_a), session)).status_code == 200
    a_history = (await world.client.get(f"/api/v1/chat/{session}/history", headers=key_header(world.key_a))).json()
    b_history = (await world.client.get(f"/api/v1/chat/{session}/history", headers=key_header(world.key_b))).json()
    assert len(a_history["messages"]) == 2 and b_history["messages"] == []  # the same session id, but B sees nothing of A's
    assert (await world.client.get(f"/api/v1/chat/{session}/history", headers=world.b.headers)).json()["messages"] == []
    assert (await world.client.get(f"/api/v1/chat/{session}/history")).json()["messages"] == []  # nor does the demo organization


async def test_the_same_session_id_in_two_organizations_is_two_conversations(world: World) -> None:
    session = f"s-{secrets.token_hex(6)}"
    await chat(world, key_header(world.key_a), session, "météo Djerba")
    await chat(world, key_header(world.key_b), session, "météo Tozeur")
    rows = (await world.db.execute(select(Conversation).where(Conversation.session_id == session))).scalars().all()
    assert {str(r.org_id) for r in rows} == {world.a.org_id, world.b.org_id} and len(rows) == 2
    for key, expected in ((world.key_a, "Djerba"), (world.key_b, "Tozeur")):
        history = (await world.client.get(f"/api/v1/chat/{session}/history", headers=key_header(key))).json()["messages"]
        assert expected in history[0]["content"] and all(expected in m["content"] or m["role"] == "assistant" for m in history)


async def test_chat_with_an_api_key_stores_the_conversation_in_that_organization(world: World) -> None:
    session = f"s-{secrets.token_hex(6)}"
    r = await chat(world, key_header(world.key_a), session)
    assert r.status_code == 200 and r.json()["session_id"] == session
    conversation = (await world.db.execute(select(Conversation).where(Conversation.session_id == session))).scalar_one()
    assert str(conversation.org_id) == world.a.org_id


async def test_chat_with_a_jwt_uses_the_users_organization(world: World) -> None:
    session = f"s-{secrets.token_hex(6)}"
    assert (await chat(world, world.a.headers, session)).status_code == 200  # one membership: no org needed
    assert (await chat(world, world.a.headers, session + "b", org_id=world.a.org_id)).status_code == 200  # or named in the body
    rows = (await world.db.execute(select(Conversation.org_id).where(Conversation.session_id.in_([session, session + "b"])))).scalars().all()
    assert {str(o) for o in rows} == {world.a.org_id}


async def test_chat_without_credentials_is_the_demo_organization(world: World) -> None:
    session = f"s-{secrets.token_hex(6)}"
    assert (await chat(world, {}, session)).status_code == 200
    conversation = (await world.db.execute(select(Conversation).where(Conversation.session_id == session))).scalar_one()
    assert conversation.org_id == DEMO_ORG_ID
    assert (await world.client.get(f"/api/v1/chat/{session}/history", headers=key_header(world.key_a))).json()["messages"] == []


async def test_a_user_cannot_chat_into_an_organization_they_do_not_belong_to(world: World) -> None:
    r = await chat(world, world.b.headers, f"s-{secrets.token_hex(6)}", org_id=world.a.org_id)
    assert r.status_code == 403
    assert (await chat(world, {**world.b.headers, "X-Org-Id": world.a.org_id}, f"s-{secrets.token_hex(6)}")).status_code == 403


async def test_agent_memory_is_per_organization(world: World) -> None:
    session = f"s-{secrets.token_hex(6)}"
    await chat(world, key_header(world.key_a), session, "météo Djerba")
    context_a = world.orchestrator.contexts.get(session, uuid.UUID(world.a.org_id))
    context_b = world.orchestrator.contexts.get(session, uuid.UUID(world.b.org_id))
    assert context_a is not context_b and context_a.turn_count == 1 and context_b.turn_count == 0
    assert context_a.last_destinations and not context_b.last_destinations


# ------------------------------------------------------------------ inquiries
async def test_org_b_does_not_list_org_a_inquiries(world: World) -> None:
    inquiry = await add_inquiry(world.db, world.a.org_id)
    a_list = (await world.client.get("/api/v1/inquiries", headers=world.a.headers)).json()
    b_list = (await world.client.get("/api/v1/inquiries", headers=world.b.headers)).json()
    assert [i["id"] for i in a_list] == [str(inquiry.id)] and b_list == []
    assert (await world.client.get("/api/v1/inquiries", headers=key_header(world.key_b))).json() == []
    assert (await world.client.get("/api/v1/inquiries/pending-count", headers=world.a.headers)).json() == {"pending_approvals": 1}
    assert (await world.client.get("/api/v1/inquiries/pending-count", headers=world.b.headers)).json() == {"pending_approvals": 0}


async def test_org_b_cannot_decide_org_a_inquiry(world: World) -> None:
    inquiry = await add_inquiry(world.db, world.a.org_id)
    for action in ("approve", "reject"):
        for headers in (world.b.headers, key_header(world.key_b)):
            r = await world.client.patch(f"/api/v1/inquiries/{inquiry.id}/{action}", headers=headers, json={})
            assert r.status_code == 404, (action, r.text)  # another organization's inquiry does not exist for you
    assert (await world.client.patch(f"/api/v1/inquiries/{inquiry.id}/status", headers=world.b.headers, json={"status": "closed"})).status_code == 404
    await world.db.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.PENDING_APPROVAL and inquiry.approved_by is None


async def test_claiming_org_a_with_org_b_credentials_is_403(world: World) -> None:
    inquiry = await add_inquiry(world.db, world.a.org_id)
    forged = {**world.b.headers, "X-Org-Id": world.a.org_id}
    for method, path in (("PATCH", f"/api/v1/inquiries/{inquiry.id}/approve"), ("PATCH", f"/api/v1/inquiries/{inquiry.id}/reject"),
                         ("GET", "/api/v1/inquiries"), ("GET", "/api/v1/analytics")):
        r = await world.client.request(method, path, headers=forged, json={} if method == "PATCH" else None)
        assert r.status_code == 403, (path, r.text)
    await world.db.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.PENDING_APPROVAL


async def test_org_a_can_decide_its_own_inquiry_and_the_decider_is_the_signed_in_user(world: World) -> None:
    inquiry = await add_inquiry(world.db, world.a.org_id)
    r = await world.client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", headers=world.a.headers, json={"approved_by": "Somebody Else"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert r.json()["approved_by"] == "Test User"  # the user's own name, not what the body claimed
    audit = (await world.db.execute(select(AuditLog).where(AuditLog.action == "inquiry.approved", AuditLog.resource_id == str(inquiry.id)))).scalar_one()
    assert str(audit.organization_id) == world.a.org_id and str(audit.user_id) == world.a.user_id
    again = await world.client.patch(f"/api/v1/inquiries/{inquiry.id}/approve", headers=world.a.headers, json={})
    assert again.status_code == 409


async def test_an_api_key_may_name_its_decider(world: World) -> None:
    inquiry = await add_inquiry(world.db, world.a.org_id)
    r = await world.client.patch(f"/api/v1/inquiries/{inquiry.id}/reject", headers=key_header(world.key_a), json={"approved_by": "Front desk"})
    assert r.status_code == 200 and r.json()["approved_by"] == "Front desk"


# ------------------------------------------------------------------ analytics
async def test_analytics_of_org_b_does_not_count_org_a(world: World) -> None:
    for i in range(3):
        await chat(world, key_header(world.key_a), f"s-{secrets.token_hex(6)}")
    await add_inquiry(world.db, world.a.org_id)
    a = (await world.client.get("/api/v1/analytics", headers=world.a.headers)).json()
    b = (await world.client.get("/api/v1/analytics", headers=world.b.headers)).json()
    assert a["summary"]["total_conversations"] >= 3 and a["summary"]["total_messages"] >= 6 and a["pending_approvals"] == 1
    assert b["summary"]["total_conversations"] == 0 and b["summary"]["total_messages"] == 0 and b["pending_approvals"] == 0
    assert b["recent_inquiries"] == [] and b["recent_conversations"] == [] and b["intent_distribution"] == [] and b["language_distribution"] == []
    assert all(day["count"] == 0 for day in b["conversations_by_day"])


async def test_analytics_by_api_key_is_scoped_too(world: World) -> None:
    await chat(world, key_header(world.key_a), f"s-{secrets.token_hex(6)}")
    a = (await world.client.get("/api/v1/analytics", headers=key_header(world.key_a))).json()
    b = (await world.client.get("/api/v1/analytics", headers=key_header(world.key_b))).json()
    assert a["summary"]["total_conversations"] == 1 and b["summary"]["total_conversations"] == 0


# ------------------------------------------------------------------ catalogue
async def test_destinations_are_per_organization_with_a_shared_base(world: World) -> None:
    slug = f"private-{secrets.token_hex(4)}"
    world.db.add(Destination(org_id=uuid.UUID(world.a.org_id), slug=slug, name_fr="Privée", name_ar="خاص", name_en="Private", region="x"))
    await world.db.flush()
    a_org, b_org = uuid.UUID(world.a.org_id), uuid.UUID(world.b.org_id)
    assert await destination_repo.get_by_slug(world.db, slug, a_org) is not None
    assert await destination_repo.get_by_slug(world.db, slug, b_org) is None
    assert slug not in {d.slug for d in await destination_repo.get_all_active(world.db, b_org)}
    shared = (await world.db.execute(select(func.count()).select_from(Destination).where(Destination.org_id == DEMO_ORG_ID))).scalar_one()
    assert shared > 0 and len(await destination_repo.get_all_active(world.db, b_org)) >= shared  # B still has the curated base


async def test_repositories_filter_by_organization(world: World) -> None:
    inquiry = await add_inquiry(world.db, world.a.org_id)
    a_org, b_org = uuid.UUID(world.a.org_id), uuid.UUID(world.b.org_id)
    assert await inquiry_repo.get_in_org(world.db, inquiry.id, a_org) is not None
    assert await inquiry_repo.get_in_org(world.db, inquiry.id, b_org) is None
    assert await inquiry_repo.get_for_update(world.db, inquiry.id, org_id=b_org) is None
    assert list(await inquiry_repo.list_filtered(world.db, None, 50, org_id=b_org)) == []
    conversation = await conversation_repo.get_by_session_id(world.db, (await world.db.get(Conversation, inquiry.conversation_id)).session_id, a_org)
    assert conversation is not None
    assert await conversation_repo.get_by_session_id(world.db, conversation.session_id, b_org) is None
    assert await conversation_repo.get_with_messages(world.db, conversation.id, b_org) is None


# ------------------------------------------------------------------ API keys, roles and organization state
async def test_a_revoked_expired_or_invented_key_is_401(world: World) -> None:
    revoked = await new_key(world.client, world.a, "old")
    listed = (await world.client.get(f"/api/v1/organizations/{world.a.org_id}/api-keys", headers=world.a.headers)).json()
    old_id = next(k["id"] for k in listed if k["name"] == "old")
    assert (await world.client.get("/api/v1/inquiries", headers=key_header(revoked))).status_code == 200
    await world.client.delete(f"/api/v1/organizations/{world.a.org_id}/api-keys/{old_id}", headers=world.a.headers)
    assert (await world.client.get("/api/v1/inquiries", headers=key_header(revoked))).status_code == 401
    assert (await chat(world, key_header(revoked), "s-x")).status_code == 401  # a bad key never falls back to the demo organization

    expiring = await new_key(world.client, world.a, "short")
    row = (await world.db.execute(select(ApiKey).where(ApiKey.name == "short"))).scalar_one()
    from datetime import datetime, timedelta, timezone

    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    await world.db.flush()
    assert (await world.client.get("/api/v1/inquiries", headers=key_header(expiring))).status_code == 401
    assert (await world.client.get("/api/v1/inquiries", headers=key_header("rihla_live_" + secrets.token_hex(16)))).status_code == 401
    assert (await world.client.get("/api/v1/inquiries", headers=key_header(secrets.token_urlsafe(20)))).status_code == 401


async def test_viewers_cannot_read_customer_data_but_operators_can(world: World) -> None:
    for role, expected in (("viewer", 403), ("operator", 200), ("admin", 200)):
        member = await register(world.client)
        world.db.add(Membership(organization_id=uuid.UUID(world.a.org_id), user_id=uuid.UUID(member.user_id), role=role))
        await world.db.flush()
        headers = {**member.headers, "X-Org-Id": world.a.org_id}
        assert (await world.client.get("/api/v1/inquiries", headers=headers)).status_code == expected, role
        assert (await world.client.get("/api/v1/analytics", headers=headers)).status_code == expected, role


async def test_a_user_with_two_organizations_must_say_which(world: World) -> None:
    second = (await world.client.post("/api/v1/organizations", headers=world.a.headers, json={"name": random_org_name()})).json()["organization"]["id"]
    assert (await world.client.get("/api/v1/inquiries", headers=world.a.headers)).status_code == 400
    assert (await world.client.get("/api/v1/inquiries", headers={**world.a.headers, "X-Org-Id": second})).status_code == 200
    assert (await world.client.get("/api/v1/inquiries", headers={**world.a.headers, "X-Org-Id": "not-a-uuid"})).status_code == 400


async def test_a_suspended_organization_is_closed_to_members_and_keys(world: World) -> None:
    (await world.db.get(Organization, uuid.UUID(world.a.org_id))).status = "suspended"
    await world.db.flush()
    assert (await world.client.get("/api/v1/inquiries", headers={**world.a.headers, "X-Org-Id": world.a.org_id})).status_code == 403
    assert (await world.client.get("/api/v1/inquiries", headers=key_header(world.key_a))).status_code == 401
    assert (await world.client.get("/api/v1/inquiries", headers=world.b.headers)).status_code == 200  # others are untouched


async def test_a_token_for_another_user_does_not_grant_this_users_organization(world: World) -> None:
    forged = jwt.encode({"sub": world.b.user_id, "type": "access", "iat": 1, "exp": 4102444800}, secrets.token_urlsafe(48), algorithm="HS256")
    assert (await world.client.get("/api/v1/inquiries", headers={"Authorization": f"Bearer {forged}"})).status_code == 401


# ------------------------------------------------------------------ the transition from the shared key and the open demo
async def test_the_legacy_shared_key_still_works_and_maps_to_the_demo_organization(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    legacy = secrets.token_urlsafe(24)
    monkeypatch.setenv("ANALYTICS_API_KEY", legacy)
    get_settings.cache_clear()
    demo_inquiry = await add_inquiry(world.db, DEMO_ORG_ID)
    ok = await world.client.get("/api/v1/inquiries?limit=100", headers=key_header(legacy))
    assert ok.status_code == 200 and str(demo_inquiry.id) in {i["id"] for i in ok.json()}
    assert (await world.client.get("/api/v1/inquiries")).status_code == 401  # a configured key closes the open demo
    assert (await world.client.get("/api/v1/inquiries", headers=key_header(secrets.token_urlsafe(24)))).status_code == 401
    assert (await world.client.get("/api/v1/analytics", headers=key_header(legacy))).status_code == 200
    assert (await world.client.get("/api/v1/inquiries", headers=world.a.headers)).json() == []  # real organizations are unaffected


async def test_production_closes_the_agency_endpoints_without_credentials(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    get_settings.cache_clear()
    assert (await world.client.get("/api/v1/analytics")).status_code == 401
    assert (await world.client.get("/api/v1/inquiries")).status_code == 401
    assert (await world.client.get("/api/v1/analytics", headers=world.a.headers)).status_code == 200


async def test_unauthenticated_chat_can_be_switched_off(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    assert (await chat(world, {}, "s-open")).status_code == 200
    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_CHAT", "false")
    get_settings.cache_clear()
    assert (await chat(world, {}, "s-closed")).status_code == 401
    assert (await world.client.get("/api/v1/chat/s-closed/history")).status_code == 401
    assert (await chat(world, key_header(world.key_a), "s-closed")).status_code == 200  # credentials still work


# ------------------------------------------------------------------ voice rooms
async def test_voice_rooms_belong_to_an_organization(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.routes import voice

    voice.token_limiter.reset()
    monkeypatch.setenv("LIVEKIT_URL", "wss://voice.example.test")
    monkeypatch.setenv("LIVEKIT_API_KEY", "key" + secrets.token_hex(6))
    monkeypatch.setenv("LIVEKIT_API_SECRET", secrets.token_hex(24))
    get_settings.cache_clear()
    session = f"s-{secrets.token_hex(6)}"
    demo = (await world.client.get("/api/v1/voice/token", params={"session_id": session})).json()
    mine = (await world.client.get("/api/v1/voice/token", params={"session_id": session}, headers=key_header(world.key_a))).json()
    assert demo["room"] == session  # unchanged for the public demo
    assert mine["room"] == f"{world.a.org_id}__{session}" and mine["room"] != demo["room"]
    claims = jwt.decode(mine["token"], options={"verify_signature": False})
    assert claims["video"]["room"] == mine["room"]
    for hostile in (f"{world.a.org_id}__{session}", "a__b"):  # nobody can name a room of another organization
        assert (await world.client.get("/api/v1/voice/token", params={"session_id": hostile})).status_code == 422
    voice.token_limiter.reset()


def test_the_voice_worker_reads_the_organization_from_the_room() -> None:
    from app.voice_agent import livekit_agent as la

    org = str(uuid.uuid4())
    assert la.split_room(f"{org}__abc-1") == (org, "abc-1") and la.chat_session_id(f"{org}__abc-1") == "abc-1"
    assert la.split_room("playground-AbC123") == (None, "playground-AbC123")
    assert la.split_room("not-a-uuid__abc") == (None, "not-a-uuid__abc")  # only a real organization id counts
