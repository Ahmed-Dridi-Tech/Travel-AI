"""Teams: named groups of an organization's users, a conversation can be assigned to. Every function takes the organization and only sees
its rows; nothing here commits."""

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Membership, Team, TeamMember, User
from app.schemas.inbox import TeamCreate, TeamUpdate
from app.services.errors import ConflictError, InvalidInputError, NotFoundError


async def get_team(db: AsyncSession, org_id: uuid.UUID, team_id: uuid.UUID) -> Team:
    team = (await db.execute(select(Team).where(Team.id == team_id, Team.organization_id == org_id))).scalar_one_or_none()
    if team is None:
        raise NotFoundError("Team not found")
    return team


async def _name_taken(db: AsyncSession, org_id: uuid.UUID, name: str, except_id: uuid.UUID | None = None) -> bool:
    stmt = select(Team.id).where(Team.organization_id == org_id, Team.name == name)
    if except_id is not None:
        stmt = stmt.where(Team.id != except_id)
    return (await db.execute(stmt)).first() is not None


async def create_team(db: AsyncSession, org_id: uuid.UUID, data: TeamCreate) -> Team:
    if await _name_taken(db, org_id, data.name):
        raise ConflictError("A team with this name already exists")
    team = Team(organization_id=org_id, name=data.name, description=data.description, color=data.color)
    db.add(team)
    await db.flush()
    return team


async def update_team(db: AsyncSession, org_id: uuid.UUID, team_id: uuid.UUID, data: TeamUpdate) -> Team:
    team = await get_team(db, org_id, team_id)
    changes = data.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] != team.name and await _name_taken(db, org_id, changes["name"], team.id):
        raise ConflictError("A team with this name already exists")
    for field in ("name", "color", "is_active"):
        if changes.get(field) is not None:
            setattr(team, field, changes[field])
    if "description" in changes:  # the one field that may be emptied
        team.description = changes["description"]
    return team


async def list_teams(db: AsyncSession, org_id: uuid.UUID, *, include_inactive: bool = False) -> list[tuple[Team, list[User]]]:
    """The organization's teams with their members (users), by name."""
    stmt = select(Team).where(Team.organization_id == org_id).order_by(Team.name)
    if not include_inactive:
        stmt = stmt.where(Team.is_active.is_(True))
    teams = list((await db.execute(stmt)).scalars().all())
    if not teams:
        return []
    rows = (
        await db.execute(
            select(TeamMember.team_id, User).join(User, User.id == TeamMember.user_id).where(TeamMember.team_id.in_([t.id for t in teams])).order_by(User.full_name, User.email)
        )
    ).all()
    members: dict[uuid.UUID, list[User]] = {t.id: [] for t in teams}
    for team_id, user in rows:
        members[team_id].append(user)
    return [(t, members[t.id]) for t in teams]


async def add_member(db: AsyncSession, org_id: uuid.UUID, team_id: uuid.UUID, user_id: uuid.UUID) -> TeamMember:
    """Adds an active member of the organization to the team (ConflictError when they are already in it)."""
    team = await get_team(db, org_id, team_id)
    member = (
        await db.execute(select(Membership.id).where(Membership.organization_id == org_id, Membership.user_id == user_id, Membership.is_active.is_(True)))
    ).first()
    if member is None:
        raise InvalidInputError("That user is not a member of this organization")
    row = TeamMember(team_id=team.id, user_id=user_id)
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        raise ConflictError("That user is already in this team") from None
    return row


async def remove_member(db: AsyncSession, org_id: uuid.UUID, team_id: uuid.UUID, user_id: uuid.UUID) -> None:
    team = await get_team(db, org_id, team_id)
    row = (await db.execute(select(TeamMember).where(TeamMember.team_id == team.id, TeamMember.user_id == user_id))).scalar_one_or_none()
    if row is None:
        raise NotFoundError("That user is not in this team")
    await db.delete(row)
    await db.flush()
