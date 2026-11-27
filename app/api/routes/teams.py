"""Teams of an organization. Reading needs an operator or above; creating, changing and managing members needs an admin or owner.
Under /organizations/{org_id}: a user of another organization gets 403, and a team id of another organization is a 404."""

import uuid

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.agents import http_error
from app.core.dependencies import require_role
from app.database.models import Membership, Team, User
from app.database.session import get_db
from app.schemas.inbox import TeamCreate, TeamMemberAdd, TeamOut, TeamUpdate, UserBrief
from app.services import audit_service, team_service
from app.services.errors import ConflictError, InvalidInputError, NotFoundError

router = APIRouter(prefix="/organizations/{org_id}/teams", tags=["teams"])

operator_up = require_role("operator", "admin", "owner")
admin_up = require_role("admin", "owner")
SERVICE_ERRORS = (NotFoundError, ConflictError, InvalidInputError)


def _out(team: Team, members: list[User]) -> TeamOut:
    return TeamOut(
        id=team.id, name=team.name, description=team.description, color=team.color, is_active=team.is_active,
        members=[UserBrief.model_validate(u) for u in members], created_at=team.created_at,
    )


async def _team_out(db: AsyncSession, org_id: uuid.UUID, team_id: uuid.UUID) -> TeamOut:
    for team, members in await team_service.list_teams(db, org_id, include_inactive=True):
        if team.id == team_id:
            return _out(team, members)
    raise NotFoundError("Team not found")


@router.get("", response_model=list[TeamOut])
async def list_teams(include_inactive: bool = False, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> list[TeamOut]:
    return [_out(t, m) for t, m in await team_service.list_teams(db, member.organization_id, include_inactive=include_inactive)]


@router.post("", response_model=TeamOut, status_code=status.HTTP_201_CREATED)
async def create_team(body: TeamCreate, member: Membership = Depends(admin_up), db: AsyncSession = Depends(get_db)) -> TeamOut:
    try:
        team = await team_service.create_team(db, member.organization_id, body)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    await audit_service.record(
        db, "team.created", organization_id=member.organization_id, user_id=member.user_id, resource_type="team", resource_id=team.id, payload={"name": team.name}
    )
    return _out(team, [])


@router.patch("/{team_id}", response_model=TeamOut)
async def update_team(team_id: uuid.UUID, body: TeamUpdate, member: Membership = Depends(admin_up), db: AsyncSession = Depends(get_db)) -> TeamOut:
    try:
        await team_service.update_team(db, member.organization_id, team_id, body)
        return await _team_out(db, member.organization_id, team_id)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc


@router.post("/{team_id}/members", response_model=TeamOut, status_code=status.HTTP_201_CREATED)
async def add_member(team_id: uuid.UUID, body: TeamMemberAdd, member: Membership = Depends(admin_up), db: AsyncSession = Depends(get_db)) -> TeamOut:
    try:
        await team_service.add_member(db, member.organization_id, team_id, body.user_id)
        return await _team_out(db, member.organization_id, team_id)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc


@router.delete("/{team_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(team_id: uuid.UUID, user_id: uuid.UUID, member: Membership = Depends(admin_up), db: AsyncSession = Depends(get_db)) -> Response:
    try:
        await team_service.remove_member(db, member.organization_id, team_id, user_id)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
