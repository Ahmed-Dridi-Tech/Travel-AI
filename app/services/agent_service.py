"""Agents and their versions. An agent is a name and a history of versions; what it does (instructions, greeting, languages,
tools, memory, knowledge) lives in its versions. Editing = creating a new draft version; publishing makes it the live one and
locks it for good (there is no method that changes a published version).

Every method takes the organization and only sees that organization's rows: an id from another organization is NotFoundError."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tool_registry import TOOL_REGISTRY
from app.core.constants import INDUSTRIES
from app.database.models import Agent, AgentVersion, KnowledgeBase
from app.database.models.base import utcnow
from app.industry_packs.registry import get_pack, list_packs
from app.services import audit_service
from app.services.errors import ConflictError, InvalidInputError, NotFoundError

MAX_INSTRUCTIONS = 20_000
MAX_GREETING = 500
PRIMARY_LANGUAGES = ("fr", "en", "ar")
SUPPORTED_LANGUAGES = ("fr", "en", "ar", "tun_ar", "tun_lat")
MAX_MEMORY_TURNS = 20


def validate_language_config(config: dict[str, Any] | None) -> dict[str, Any]:
    config = dict(config or {})
    primary = config.get("primary")
    if primary is not None and primary not in PRIMARY_LANGUAGES:
        raise InvalidInputError(f"primary language must be one of {', '.join(PRIMARY_LANGUAGES)}")
    supported = config.get("supported")
    if supported is not None:
        if not isinstance(supported, list) or any(s not in SUPPORTED_LANGUAGES for s in supported):
            raise InvalidInputError(f"supported languages must be a list of {', '.join(SUPPORTED_LANGUAGES)}")
        config["supported"] = list(dict.fromkeys(supported))
    return config


def validate_tool_config(config: dict[str, Any] | None) -> dict[str, Any]:
    config = dict(config or {})
    enabled = config.get("enabled_tools")
    if enabled is not None:
        if not isinstance(enabled, list) or any(not isinstance(t, str) for t in enabled):
            raise InvalidInputError("enabled_tools must be a list of tool names")
        unknown = sorted(set(enabled) - set(TOOL_REGISTRY))
        if unknown:
            raise InvalidInputError(f"unknown tools: {', '.join(unknown)}")
        config["enabled_tools"] = list(dict.fromkeys(enabled))
    return config


def validate_memory_config(config: dict[str, Any] | None) -> dict[str, Any]:
    config = dict(config or {})
    turns = config.get("turns")
    if turns is not None and (isinstance(turns, bool) or not isinstance(turns, int) or not 0 <= turns <= MAX_MEMORY_TURNS):
        raise InvalidInputError(f"memory turns must be a whole number from 0 to {MAX_MEMORY_TURNS}")
    if "rescue" in config and not isinstance(config["rescue"], bool):
        raise InvalidInputError("memory rescue must be true or false")
    return config


class AgentService:
    # ------------------------------------------------------------------ agents
    async def create_agent(
        self, db: AsyncSession, org_id: uuid.UUID, name: str, industry: str = "travel", created_by: uuid.UUID | None = None,
        description: str | None = None,
    ) -> Agent:
        name = name.strip()
        if not name:
            raise InvalidInputError("An agent needs a name")
        if industry not in INDUSTRIES:
            raise InvalidInputError(f"industry must be one of {', '.join(INDUSTRIES)}")
        agent = Agent(organization_id=org_id, name=name[:100], industry=industry, description=(description or "").strip() or None, created_by=created_by)
        db.add(agent)
        await db.flush()
        await db.refresh(agent)
        return agent

    async def get_agent(self, db: AsyncSession, agent_id: uuid.UUID, org_id: uuid.UUID, *, for_update: bool = False) -> Agent:
        stmt = select(Agent).where(Agent.id == agent_id, Agent.organization_id == org_id)
        if for_update:
            stmt = stmt.with_for_update()
        agent = (await db.execute(stmt)).scalar_one_or_none()
        if agent is None:
            raise NotFoundError("Agent not found")
        return agent

    async def list_agents(self, db: AsyncSession, org_id: uuid.UUID) -> list[Agent]:
        stmt = select(Agent).where(Agent.organization_id == org_id, Agent.status != "archived").order_by(Agent.created_at)
        return list((await db.execute(stmt)).scalars().all())

    # ------------------------------------------------------------------ versions
    async def create_draft_version(
        self,
        db: AsyncSession,
        agent_id: uuid.UUID,
        org_id: uuid.UUID,
        instructions: str,
        greeting: str | None = None,
        language_config: dict[str, Any] | None = None,
        tool_config: dict[str, Any] | None = None,
        knowledge_base_ids: list[uuid.UUID] | None = None,
        created_by: uuid.UUID | None = None,
        memory_config: dict[str, Any] | None = None,
        industry_pack: str | None = None,
    ) -> AgentVersion:
        """Always a new version, numbered one above the highest (published or not), unpublished."""
        instructions = instructions.strip()
        if not instructions:
            raise InvalidInputError("Instructions cannot be empty")
        if len(instructions) > MAX_INSTRUCTIONS:
            raise InvalidInputError(f"Instructions are limited to {MAX_INSTRUCTIONS} characters")
        greeting = (greeting or "").strip() or None
        if greeting and len(greeting) > MAX_GREETING:
            raise InvalidInputError(f"The greeting is limited to {MAX_GREETING} characters")
        language_config = validate_language_config(language_config)
        tool_config = validate_tool_config(tool_config)
        memory_config = validate_memory_config(memory_config)
        industry_pack = (industry_pack or "").strip() or None
        if industry_pack is not None and get_pack(industry_pack) is None:
            raise InvalidInputError(f"unknown industry pack {industry_pack!r}: use one of {', '.join(p.name for p in list_packs())}")
        kb_ids = list(dict.fromkeys(knowledge_base_ids or []))
        if kb_ids:  # a version may only use the organization's own knowledge bases
            own = set(
                (await db.execute(select(KnowledgeBase.id).where(KnowledgeBase.organization_id == org_id, KnowledgeBase.id.in_(kb_ids)))).scalars()
            )
            if own != set(kb_ids):
                raise InvalidInputError("Unknown knowledge base")
        agent = await self.get_agent(db, agent_id, org_id, for_update=True)  # the lock keeps two drafts from taking the same number
        latest = (
            await db.execute(select(AgentVersion.version_number).where(AgentVersion.agent_id == agent.id).order_by(AgentVersion.version_number.desc()).limit(1))
        ).scalar()
        version = AgentVersion(
            agent_id=agent.id, organization_id=org_id, version_number=(latest or 0) + 1, instructions=instructions, greeting=greeting,
            language_config=language_config, tool_config=tool_config, memory_config=memory_config, industry_pack=industry_pack,
            knowledge_base_ids=[str(i) for i in kb_ids], published_at=None,
        )
        db.add(version)
        await db.flush()
        await db.refresh(version)
        return version

    async def get_version(self, db: AsyncSession, version_id: uuid.UUID, org_id: uuid.UUID, agent_id: uuid.UUID | None = None) -> AgentVersion:
        stmt = select(AgentVersion).where(AgentVersion.id == version_id, AgentVersion.organization_id == org_id)
        if agent_id is not None:
            stmt = stmt.where(AgentVersion.agent_id == agent_id)
        version = (await db.execute(stmt)).scalar_one_or_none()
        if version is None:
            raise NotFoundError("Agent version not found")
        return version

    async def publish_version(
        self, db: AsyncSession, version_id: uuid.UUID, org_id: uuid.UUID, published_by: uuid.UUID | None = None,
        agent_id: uuid.UUID | None = None,
    ) -> AgentVersion:
        """Locks the version (published_at = now), makes its agent active and writes an audit entry. Publishing a version that is
        already published is a ConflictError: a published version never changes, not even its date."""
        version = await self.get_version(db, version_id, org_id, agent_id)
        if version.published_at is not None:
            raise ConflictError("This version is already published")
        version.published_at = utcnow()
        version.published_by = published_by
        version.agent.status = "active"
        await db.flush()
        await audit_service.record(
            db, "agent.version.published", organization_id=org_id, user_id=published_by, resource_type="agent_version", resource_id=version.id,
            payload={"agent_id": str(version.agent_id), "version_number": version.version_number},
        )
        await db.refresh(version)
        return version

    async def get_active_version(self, db: AsyncSession, agent_id: uuid.UUID, org_id: uuid.UUID) -> AgentVersion | None:
        """The latest published version of the agent (highest number), or None while it has only drafts."""
        stmt = (
            select(AgentVersion)
            .where(AgentVersion.agent_id == agent_id, AgentVersion.organization_id == org_id, AgentVersion.published_at.is_not(None))
            .order_by(AgentVersion.version_number.desc())
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def get_org_active_agent(self, db: AsyncSession, org_id: uuid.UUID) -> AgentVersion | None:
        """The live configuration of the organization: the most recently published version among its active agents. None when
        the organization has not published anything (the built-in defaults apply)."""
        stmt = (
            select(AgentVersion)
            .join(Agent, Agent.id == AgentVersion.agent_id)
            .where(AgentVersion.organization_id == org_id, Agent.organization_id == org_id, Agent.status == "active", AgentVersion.published_at.is_not(None))
            .order_by(AgentVersion.published_at.desc(), AgentVersion.version_number.desc())
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()

    async def list_versions(self, db: AsyncSession, agent_id: uuid.UUID, org_id: uuid.UUID) -> list[AgentVersion]:
        await self.get_agent(db, agent_id, org_id)
        stmt = select(AgentVersion).where(AgentVersion.agent_id == agent_id, AgentVersion.organization_id == org_id).order_by(AgentVersion.version_number.desc())
        return list((await db.execute(stmt)).scalars().all())


agent_service = AgentService()
