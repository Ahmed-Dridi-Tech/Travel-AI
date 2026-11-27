"""Agents, versions, publishing, the active version, configuration validation and the formal tool catalogue."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tool_registry import HEALTHCARE_TOOLS, INTENT_TO_TOOL, SIDE_EFFECTS, TOOL_FOR_INTENT, TOOL_REGISTRY, ToolDefinition, ToolRegistry, get_enabled_tools
from app.core.constants import DEMO_ORG_ID
from app.database.models import AuditLog, KnowledgeBase
from app.nlp.entity_extractor import EntityResult
from app.services.agent_service import AgentService
from app.services.errors import ConflictError, InvalidInputError, NotFoundError
from tests.knowledge_helpers import new_org

service = AgentService()
PROMPT = "You are Dawa, the assistant of a medical clinic. Answer only from the information you are given."


async def draft(db: AsyncSession, org: uuid.UUID, agent_id: uuid.UUID, **kw):  # type: ignore[no-untyped-def]
    return await service.create_draft_version(db, agent_id, org, kw.pop("instructions", PROMPT), kw.pop("greeting", "Bonjour"), **kw)


# ------------------------------------------------------------------ agents
async def test_create_agent(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    agent = await service.create_agent(db_session, org, "  Dawa  ", "medical", description="Clinic assistant")
    assert (agent.name, agent.industry, agent.status, agent.organization_id, agent.description) == ("Dawa", "medical", "draft", org, "Clinic assistant")
    assert [a.id for a in await service.list_agents(db_session, org)] == [agent.id]


async def test_create_agent_validates_name_and_industry(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    with pytest.raises(InvalidInputError):
        await service.create_agent(db_session, org, "   ")
    with pytest.raises(InvalidInputError):
        await service.create_agent(db_session, org, "Bank bot", "banking")


async def test_agents_are_listed_per_organization(db_session: AsyncSession) -> None:
    a, b = await new_org(db_session), await new_org(db_session)
    agent = await service.create_agent(db_session, a, "Dawa", "medical")
    assert await service.list_agents(db_session, b) == []
    with pytest.raises(NotFoundError):
        await service.get_agent(db_session, agent.id, b)


# ------------------------------------------------------------------ versions
async def test_each_draft_is_a_new_numbered_unpublished_version(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    agent = await service.create_agent(db_session, org, "Dawa", "medical")
    versions = [await draft(db_session, org, agent.id, instructions=f"{PROMPT} v{i}") for i in range(3)]
    assert [v.version_number for v in versions] == [1, 2, 3] and all(v.published_at is None and not v.is_published for v in versions)
    assert [v.version_number for v in await service.list_versions(db_session, agent.id, org)] == [3, 2, 1]
    assert (await service.get_agent(db_session, agent.id, org)).status == "draft"  # drafts do not activate the agent


async def test_a_draft_stores_its_configuration(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    agent = await service.create_agent(db_session, org, "Dawa", "medical")
    kb = KnowledgeBase(organization_id=org, name="FAQ")
    db_session.add(kb)
    await db_session.flush()
    version = await draft(
        db_session, org, agent.id, greeting="  Bonjour !  ", language_config={"primary": "fr", "supported": ["fr", "ar", "fr"]},
        tool_config={"enabled_tools": ["weather", "faq", "weather"]}, memory_config={"turns": 3, "rescue": False}, knowledge_base_ids=[kb.id],
    )
    assert version.greeting == "Bonjour !" and version.language_config == {"primary": "fr", "supported": ["fr", "ar"]}
    assert version.tool_config == {"enabled_tools": ["weather", "faq"]} and version.memory_config == {"turns": 3, "rescue": False}
    assert version.knowledge_base_ids == [str(kb.id)] and version.organization_id == org and version.agent_id == agent.id


@pytest.mark.parametrize(
    "bad",
    [
        {"instructions": "   "}, {"instructions": "x" * 20_001}, {"greeting": "g" * 501},
        {"tool_config": {"enabled_tools": ["weather", "teleport"]}}, {"tool_config": {"enabled_tools": "weather"}},
        {"language_config": {"primary": "de"}}, {"language_config": {"supported": ["fr", "klingon"]}},
        {"memory_config": {"turns": 99}}, {"memory_config": {"turns": "5"}}, {"memory_config": {"rescue": "yes"}},
    ],
)
async def test_invalid_configuration_is_refused(db_session: AsyncSession, bad: dict) -> None:  # type: ignore[type-arg]
    org = await new_org(db_session)
    agent = await service.create_agent(db_session, org, "Dawa", "medical")
    with pytest.raises(InvalidInputError):
        await draft(db_session, org, agent.id, **bad)
    assert await service.list_versions(db_session, agent.id, org) == []  # nothing half-saved


async def test_a_version_cannot_use_another_organizations_knowledge_base(db_session: AsyncSession) -> None:
    a, b = await new_org(db_session), await new_org(db_session)
    foreign = KnowledgeBase(organization_id=b, name="Secret")
    db_session.add(foreign)
    await db_session.flush()
    agent = await service.create_agent(db_session, a, "Dawa", "medical")
    with pytest.raises(InvalidInputError):
        await draft(db_session, a, agent.id, knowledge_base_ids=[foreign.id])
    with pytest.raises(InvalidInputError):
        await draft(db_session, a, agent.id, knowledge_base_ids=[uuid.uuid4()])


async def test_drafting_for_another_organizations_agent_is_not_found(db_session: AsyncSession) -> None:
    a, b = await new_org(db_session), await new_org(db_session)
    agent = await service.create_agent(db_session, a, "Dawa", "medical")
    with pytest.raises(NotFoundError):
        await draft(db_session, b, agent.id)


# ------------------------------------------------------------------ publishing
async def test_publish_locks_the_version_and_activates_the_agent(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    agent = await service.create_agent(db_session, org, "Dawa", "medical")
    version = await draft(db_session, org, agent.id)
    published = await service.publish_version(db_session, version.id, org, published_by=None)
    assert published.published_at is not None and published.is_published
    assert (await service.get_agent(db_session, agent.id, org)).status == "active"


async def test_publishing_writes_an_audit_entry(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    agent = await service.create_agent(db_session, org, "Dawa", "medical")
    version = await draft(db_session, org, agent.id)
    await service.publish_version(db_session, version.id, org)
    entry = (await db_session.execute(select(AuditLog).where(AuditLog.action == "agent.version.published", AuditLog.organization_id == org))).scalar_one()
    assert entry.resource_id == str(version.id) and entry.payload == {"agent_id": str(agent.id), "version_number": 1}


async def test_a_published_version_cannot_be_published_again(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    agent = await service.create_agent(db_session, org, "Dawa", "medical")
    version = await draft(db_session, org, agent.id)
    first = await service.publish_version(db_session, version.id, org)
    stamp = first.published_at
    with pytest.raises(ConflictError):
        await service.publish_version(db_session, version.id, org)
    await db_session.refresh(version)
    assert version.published_at == stamp  # not even the date moved


async def test_another_organization_cannot_publish_a_version(db_session: AsyncSession) -> None:
    a, b = await new_org(db_session), await new_org(db_session)
    agent = await service.create_agent(db_session, a, "Dawa", "medical")
    version = await draft(db_session, a, agent.id)
    with pytest.raises(NotFoundError):  # the API answers 403/404 depending on how the caller got here; the service never confirms the id
        await service.publish_version(db_session, version.id, b)
    await db_session.refresh(version)
    assert version.published_at is None
    with pytest.raises(NotFoundError):
        await service.publish_version(db_session, version.id, a, agent_id=uuid.uuid4())  # the version is not that agent's


async def test_drafting_after_publishing_leaves_the_published_version_untouched(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    agent = await service.create_agent(db_session, org, "Dawa", "medical")
    v1 = await service.publish_version(db_session, (await draft(db_session, org, agent.id, instructions="first " + PROMPT)).id, org)
    v2 = await draft(db_session, org, agent.id, instructions="second " + PROMPT)
    await db_session.refresh(v1)
    assert v1.instructions.startswith("first") and v1.published_at is not None and v2.version_number == 2 and v2.published_at is None


# ------------------------------------------------------------------ the active version
async def test_active_version_is_the_latest_published_one(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    agent = await service.create_agent(db_session, org, "Dawa", "medical")
    v1, v2, v3 = [await draft(db_session, org, agent.id) for _ in range(3)]
    await service.publish_version(db_session, v1.id, org)
    await service.publish_version(db_session, v2.id, org)
    assert (await service.get_active_version(db_session, agent.id, org)).id == v2.id  # v3 is only a draft
    await service.publish_version(db_session, v3.id, org)
    assert (await service.get_active_version(db_session, agent.id, org)).id == v3.id


async def test_no_active_version_without_a_published_one(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    agent = await service.create_agent(db_session, org, "Dawa", "medical")
    assert await service.get_active_version(db_session, agent.id, org) is None
    await draft(db_session, org, agent.id)
    assert await service.get_active_version(db_session, agent.id, org) is None
    assert await service.get_org_active_agent(db_session, org) is None


async def test_the_organizations_active_agent_is_its_most_recently_published_one(db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    first = await service.create_agent(db_session, org, "Dawa", "medical")
    second = await service.create_agent(db_session, org, "Aqar", "realestate")
    a = await service.publish_version(db_session, (await draft(db_session, org, first.id)).id, org)
    assert (await service.get_org_active_agent(db_session, org)).id == a.id
    b = await service.publish_version(db_session, (await draft(db_session, org, second.id)).id, org)
    active = await service.get_org_active_agent(db_session, org)
    assert active.id == b.id and active.agent.name == "Aqar"


async def test_the_active_agent_never_comes_from_another_organization(db_session: AsyncSession) -> None:
    a, b = await new_org(db_session), await new_org(db_session)
    agent = await service.create_agent(db_session, a, "Dawa", "medical")
    await service.publish_version(db_session, (await draft(db_session, a, agent.id)).id, a)
    assert await service.get_org_active_agent(db_session, b) is None
    assert await service.get_active_version(db_session, agent.id, b) is None


async def test_the_demo_organization_has_its_seeded_default_agent(db_session: AsyncSession) -> None:
    from app.agent.prompts import INDUSTRIES, SYSTEM_PROMPT

    version = await service.get_org_active_agent(db_session, DEMO_ORG_ID)
    assert version is not None and version.agent.name == "Rihla" and version.agent.industry == "travel"
    assert version.instructions == SYSTEM_PROMPT and version.greeting == INDUSTRIES["travel"].greeting
    assert set(version.tool_config["enabled_tools"]) == set(TOOL_REGISTRY) - HEALTHCARE_TOOLS and version.memory_config == {"turns": 5, "rescue": True}  # the travel agent has no clinic tools


# ------------------------------------------------------------------ the tool catalogue
@pytest.mark.parametrize("name", sorted(TOOL_REGISTRY))
def test_every_tool_declares_everything(name: str) -> None:
    tool = TOOL_REGISTRY[name]
    assert isinstance(tool, ToolDefinition) and tool.name == name and len(tool.description) > 10
    assert isinstance(tool.intent_triggers, tuple) and isinstance(tool.input_schema, dict) and tool.input_schema
    assert tool.side_effect in SIDE_EFFECTS and isinstance(tool.requires_auth, bool) and tool.timeout_seconds > 0


def test_every_routed_intent_has_a_tool_and_every_tool_a_route() -> None:
    routed = {intent for intent, handler in INTENT_TO_TOOL.items() if handler is not None}
    assert routed == set(TOOL_FOR_INTENT)  # no intent runs a tool that is not in the catalogue
    assert all(TOOL_REGISTRY[name].intent_triggers or name == "create_inquiry" for name in TOOL_REGISTRY)  # only create_inquiry is not intent-driven


def test_side_effects_are_declared_honestly() -> None:
    assert TOOL_REGISTRY["create_inquiry"].side_effect == "write" and TOOL_REGISTRY["flight_inquiry"].side_effect == "write"
    assert TOOL_REGISTRY["faq"].side_effect == "none" and TOOL_REGISTRY["destination_info"].side_effect == "read"
    assert {TOOL_REGISTRY[n].side_effect for n in ("weather", "exchange_rate", "hotel_search")} == {"external"}


def test_get_enabled_tools_filters_and_defaults_to_all() -> None:
    assert set(get_enabled_tools({"enabled_tools": ["weather", "faq"]})) == {"weather", "faq"}
    for empty in ({}, None, {"enabled_tools": []}):
        assert set(get_enabled_tools(empty)) == set(TOOL_REGISTRY)  # backward compatible: nothing configured = everything
    assert set(get_enabled_tools({"enabled_tools": ["weather", "unknown"]})) == {"weather"}


async def test_a_disabled_tool_does_not_run(db_session: AsyncSession) -> None:
    registry = ToolRegistry(weather_provider=lambda: pytest.fail("the weather service must not be called"), exchange_provider=lambda: None)
    entities = EntityResult(destinations=["djerba"])
    result = await registry.execute("weather", entities, str(uuid.uuid4()), db_session, enabled_tools=frozenset({"faq"}))
    assert result.success is False and result.error == "tool_disabled:weather"
    result = await registry.execute("smalltalk", entities, str(uuid.uuid4()), db_session, enabled_tools=frozenset())
    assert result.success is True  # no tool involved: nothing to disable


async def test_recording_an_inquiry_needs_the_create_inquiry_tool(db_session: AsyncSession) -> None:
    from app.database.models import Conversation
    from app.nlp.entity_extractor import DateEntity

    conversation = Conversation(org_id=DEMO_ORG_ID, session_id=f"tools-{uuid.uuid4()}", language="fr")
    db_session.add(conversation)
    await db_session.flush()
    entities = EntityResult(
        destinations=["paris"], origin="tunis", flight_destination="paris", travelers=1,
        dates=[DateEntity(raw="le 20 décembre", normalized="2099-12-20", type="absolute")],
    )
    registry = ToolRegistry(flight_provider=lambda: None, hotel_provider=lambda: None)
    refused = await registry.execute("flight_inquiry", entities, str(conversation.id), db_session, enabled_tools=frozenset({"flight_inquiry"}))
    assert refused.success is False and refused.error == "tool_disabled:create_inquiry"
    allowed = await registry.execute("flight_inquiry", entities, str(conversation.id), db_session, enabled_tools=frozenset({"flight_inquiry", "create_inquiry"}))
    assert allowed.success and allowed.data["status"] == "recorded"
