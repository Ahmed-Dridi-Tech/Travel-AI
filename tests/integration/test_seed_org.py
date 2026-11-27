"""The seed scripts take an organization: demo data lands in that organization only, and is reset from it only."""

import importlib.util
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import ToolRegistry
from app.core.constants import DEMO_ORG_ID
from app.core.security import verify_password
from app.database.models import Conversation, Membership, Organization, User
from app.integrations.llm.mock import MockLLMProvider
from app.nlp.intent_classifier import PROJECT_ROOT
from app.nlp.mock_pipeline import MockNLPPipeline


def load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, PROJECT_ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


@pytest.fixture(scope="module")
def orchestrator() -> AgentOrchestrator:
    return AgentOrchestrator(
        nlp=MockNLPPipeline(), tool_registry=ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None),
        llm=MockLLMProvider(), require_contact=False,
    )


async def new_org(db: AsyncSession) -> uuid.UUID:
    org = Organization(name=f"Seed {secrets.token_hex(3)}", slug=f"seed-{secrets.token_hex(5)}")
    db.add(org)
    await db.flush()
    return org.id


async def demo_count(db: AsyncSession, org_id: uuid.UUID) -> int:
    stmt = select(func.count()).select_from(Conversation).where(Conversation.org_id == org_id, Conversation.session_id.like("demo-%"))
    return int((await db.execute(stmt)).scalar_one())


async def test_seeding_another_organization_leaves_the_demo_organization_alone(db_session: AsyncSession, orchestrator: AgentOrchestrator) -> None:
    seed = load("seed_demo_data")
    org = await new_org(db_session)
    before = await demo_count(db_session, DEMO_ORG_ID)
    await seed.seed_demo(db_session, orchestrator, datetime.now(timezone.utc), org_id=org)
    assert await demo_count(db_session, org) == 5
    assert await demo_count(db_session, DEMO_ORG_ID) == before  # the demo organization's rows were not touched
    assert await seed.count_demo(db_session, org) == (5, 2)


async def test_reset_only_removes_the_given_organizations_demo_data(db_session: AsyncSession, orchestrator: AgentOrchestrator) -> None:
    seed = load("seed_demo_data")
    first, second = await new_org(db_session), await new_org(db_session)
    await seed.seed_demo(db_session, orchestrator, org_id=first)
    await seed.seed_demo(db_session, orchestrator, org_id=second)
    assert await seed.reset_demo(db_session, first) == 5
    assert await demo_count(db_session, first) == 0 and await demo_count(db_session, second) == 5


async def test_seeding_twice_does_not_double_one_organizations_data(db_session: AsyncSession, orchestrator: AgentOrchestrator) -> None:
    seed = load("seed_demo_data")
    org = await new_org(db_session)
    await seed.seed_demo(db_session, orchestrator, org_id=org)
    await seed.seed_demo(db_session, orchestrator, org_id=org)
    assert await seed.count_demo(db_session, org) == (5, 2)


async def test_create_demo_user_is_idempotent(db_session: AsyncSession) -> None:
    script = load("create_demo_user")
    email, password = f"demo-{secrets.token_hex(4)}@example.test", "Pw1!" + secrets.token_urlsafe(10)
    org = await new_org(db_session)
    assert await script.create_demo_user(db_session, email, password, org) == "created"
    assert await script.create_demo_user(db_session, email, password, org) == "exists"
    user = (await db_session.execute(select(User).where(User.email == email))).scalar_one()
    members = (await db_session.execute(select(Membership).where(Membership.user_id == user.id))).scalars().all()
    assert [(m.organization_id, m.role) for m in members] == [(org, "owner")]
    assert user.hashed_password != password and verify_password(password, user.hashed_password) and user.is_verified


async def test_create_demo_user_links_an_existing_user_to_another_organization(db_session: AsyncSession) -> None:
    script = load("create_demo_user")
    email, password = f"demo-{secrets.token_hex(4)}@example.test", "Pw1!" + secrets.token_urlsafe(10)
    first, second = await new_org(db_session), await new_org(db_session)
    await script.create_demo_user(db_session, email, password, first)
    assert await script.create_demo_user(db_session, email.upper(), password, second) == "linked"
    count = (await db_session.execute(select(func.count()).select_from(User).where(User.email == email))).scalar_one()
    assert count == 1  # not a second account


async def test_create_demo_user_needs_an_existing_organization(db_session: AsyncSession) -> None:
    script = load("create_demo_user")
    with pytest.raises(LookupError):
        await script.create_demo_user(db_session, f"x-{secrets.token_hex(4)}@example.test", "Pw1!" + secrets.token_urlsafe(10), uuid.uuid4())


def test_the_default_demo_account_is_a_valid_login() -> None:
    from app.schemas.auth import RegisterRequest

    script = load("create_demo_user")
    RegisterRequest(email=script.DEMO_EMAIL, password=script.DEMO_PASSWORD, org_name="Demo Agency")  # passes the same validation as sign-up
