"""Agents and their versions, and the tool catalogue. All under /organizations/{org_id}: the caller must be an active member of that
organization (403 otherwise). Reading is open to every role; creating agents and drafts needs operator or above; publishing needs
admin or owner. An id that belongs to another organization is a 404."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.tool_registry import TOOL_REGISTRY, get_enabled_tools
from app.core.dependencies import get_current_org_member, require_role
from app.database.models import Agent, AgentVersion, Membership
from app.database.session import get_db
from app.schemas.agents import AgentCreate, AgentOut, ToolOut, VersionCreate, VersionOut
from app.services import audit_service
from app.services.agent_service import agent_service
from app.services.errors import ConflictError, InvalidInputError, NotFoundError

router = APIRouter(prefix="/organizations/{org_id}", tags=["agents"])

operator_up = require_role("operator", "admin", "owner")
admin_up = require_role("admin", "owner")


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def http_error(exc: Exception) -> HTTPException:
    """The HTTP form of a service error (shared with the knowledge routes)."""
    if isinstance(exc, NotFoundError):
        return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))
    if isinstance(exc, ConflictError):
        return HTTPException(status.HTTP_409_CONFLICT, str(exc))
    if isinstance(exc, InvalidInputError):
        return HTTPException(422, str(exc))
    raise exc


def version_out(version: AgentVersion) -> VersionOut:
    """The version as the API shows it, with the tools it can really use: its own, plus its industry pack's (every tool when none is set)."""
    out = VersionOut.model_validate(version)
    out.effective_tools = sorted(get_enabled_tools(version.effective_tool_config))
    return out


async def _agent_out(db: AsyncSession, agent: Agent) -> AgentOut:
    stats = await _stats(db, agent.organization_id, agent.id)
    count, active = stats.get(agent.id, (0, None))
    return AgentOut.model_validate(agent).model_copy(update={"version_count": count, "active_version": active})


async def _stats(db: AsyncSession, org_id: uuid.UUID, agent_id: uuid.UUID | None = None) -> dict[uuid.UUID, tuple[int, int | None]]:
    """agent id -> (number of versions, number of the latest published one)."""
    published = func.max(AgentVersion.version_number).filter(AgentVersion.published_at.is_not(None))
    stmt = select(AgentVersion.agent_id, func.count(), published).where(AgentVersion.organization_id == org_id).group_by(AgentVersion.agent_id)
    if agent_id is not None:
        stmt = stmt.where(AgentVersion.agent_id == agent_id)
    return {row[0]: (int(row[1]), row[2]) for row in (await db.execute(stmt)).all()}


@router.get("/tools", response_model=list[ToolOut])
async def list_tools(member: Membership = Depends(get_current_org_member)) -> list[ToolOut]:
    """What an agent version can enable: name, schema, side effect, timeout."""
    return [
        ToolOut(
            name=t.name, description=t.description, intent_triggers=list(t.intent_triggers), input_schema=t.input_schema,
            side_effect=t.side_effect, requires_auth=t.requires_auth, timeout_seconds=t.timeout_seconds,
        )
        for t in TOOL_REGISTRY.values()
    ]


@router.post("/agents", response_model=AgentOut, status_code=status.HTTP_201_CREATED)
async def create_agent(
    body: AgentCreate, request: Request, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db),
) -> AgentOut:
    try:
        agent = await agent_service.create_agent(db, member.organization_id, body.name, body.industry, member.user_id, body.description)
    except (InvalidInputError, NotFoundError) as exc:
        raise http_error(exc) from exc
    await audit_service.record(
        db, "agent.created", organization_id=member.organization_id, user_id=member.user_id, resource_type="agent", resource_id=agent.id,
        payload={"name": agent.name}, ip_address=_ip(request),
    )
    return await _agent_out(db, agent)


@router.get("/agents", response_model=list[AgentOut])
async def list_agents(member: Membership = Depends(get_current_org_member), db: AsyncSession = Depends(get_db)) -> list[AgentOut]:
    agents = await agent_service.list_agents(db, member.organization_id)
    stats = await _stats(db, member.organization_id)
    return [
        AgentOut.model_validate(a).model_copy(update={"version_count": stats.get(a.id, (0, None))[0], "active_version": stats.get(a.id, (0, None))[1]})
        for a in agents
    ]


@router.post("/agents/{agent_id}/versions", response_model=VersionOut, status_code=status.HTTP_201_CREATED)
async def create_version(
    agent_id: uuid.UUID, body: VersionCreate, request: Request, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db),
) -> VersionOut:
    """A new draft version (the next number). Nothing changes for customers until a version is published."""
    try:
        version = await agent_service.create_draft_version(
            db, agent_id, member.organization_id, body.instructions, body.greeting, body.language_config, body.tool_config,
            body.knowledge_base_ids, member.user_id, body.memory_config, body.industry_pack,
        )
    except (InvalidInputError, NotFoundError) as exc:
        raise http_error(exc) from exc
    await audit_service.record(
        db, "agent.version.created", organization_id=member.organization_id, user_id=member.user_id, resource_type="agent_version",
        resource_id=version.id, payload={"agent_id": str(agent_id), "version_number": version.version_number}, ip_address=_ip(request),
    )
    return version_out(version)


@router.get("/agents/{agent_id}/versions", response_model=list[VersionOut])
async def list_versions(agent_id: uuid.UUID, member: Membership = Depends(get_current_org_member), db: AsyncSession = Depends(get_db)) -> list[VersionOut]:
    try:
        return [version_out(v) for v in await agent_service.list_versions(db, agent_id, member.organization_id)]
    except NotFoundError as exc:
        raise http_error(exc) from exc


@router.get("/agents/{agent_id}/versions/active", response_model=VersionOut)
async def active_version(agent_id: uuid.UUID, member: Membership = Depends(get_current_org_member), db: AsyncSession = Depends(get_db)) -> VersionOut:
    try:
        await agent_service.get_agent(db, agent_id, member.organization_id)
    except NotFoundError as exc:
        raise http_error(exc) from exc
    version = await agent_service.get_active_version(db, agent_id, member.organization_id)
    if version is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This agent has no published version")
    return version_out(version)


@router.post("/agents/{agent_id}/versions/{version_id}/publish", response_model=VersionOut)
async def publish_version(
    agent_id: uuid.UUID, version_id: uuid.UUID, member: Membership = Depends(admin_up), db: AsyncSession = Depends(get_db),
) -> VersionOut:
    """Makes the version live and locks it. Already published: 409."""
    try:
        version = await agent_service.publish_version(db, version_id, member.organization_id, member.user_id, agent_id=agent_id)
    except (NotFoundError, ConflictError) as exc:
        raise http_error(exc) from exc
    return version_out(version)
