"""Tasks of an organization, for operators and above. Under /organizations/{org_id}: a user of another organization gets 403, and a task id
of another organization is a 404."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.agents import http_error
from app.core.dependencies import require_role
from app.database.models import Membership, Task, User
from app.database.session import get_db
from app.schemas.inbox import TaskCreate, TaskOut, TaskPage, TaskUpdate
from app.services import audit_service, task_service
from app.services.errors import ConflictError, InvalidInputError, NotFoundError
from app.services.task_service import TaskFilters

router = APIRouter(prefix="/organizations/{org_id}/tasks", tags=["tasks"])

operator_up = require_role("operator", "admin", "owner")
SERVICE_ERRORS = (NotFoundError, ConflictError, InvalidInputError)


async def _outs(db: AsyncSession, tasks: list[Task]) -> list[TaskOut]:
    ids = {t.assigned_to_user_id for t in tasks if t.assigned_to_user_id}
    names = {u.id: (u.full_name or u.email) for u in (await db.execute(select(User).where(User.id.in_(ids)))).scalars().all()} if ids else {}
    return [
        TaskOut(
            id=t.id, conversation_id=t.conversation_id, inquiry_id=t.inquiry_id, created_by_user_id=t.created_by_user_id, assigned_to_user_id=t.assigned_to_user_id,
            assigned_to_user_name=names.get(t.assigned_to_user_id) if t.assigned_to_user_id else None, source=t.source, title=t.title, description=t.description,
            status=t.status.value, priority=t.priority.value, due_at=t.due_at, completed_at=t.completed_at, created_at=t.created_at, updated_at=t.updated_at,
        )
        for t in tasks
    ]


@router.get("", response_model=TaskPage)
async def list_tasks(
    state: str | None = Query(default=None, alias="status", description="open | in_progress | done | cancelled"),
    assigned_to_user_id: uuid.UUID | None = None,
    conversation_id: uuid.UUID | None = None,
    due_before: datetime | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    member: Membership = Depends(operator_up),
    db: AsyncSession = Depends(get_db),
) -> TaskPage:
    filters = TaskFilters(status=state, assigned_to_user_id=assigned_to_user_id, conversation_id=conversation_id, due_before=due_before, page=page, page_size=page_size)
    try:
        result = await task_service.list_tasks(db, member.organization_id, filters)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    return TaskPage(items=await _outs(db, result.items), total=result.total, page=result.page, page_size=result.page_size)


@router.post("", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
async def create_task(body: TaskCreate, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> TaskOut:
    try:
        task = await task_service.create_task(db, member.organization_id, member.user_id, body)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    return (await _outs(db, [task]))[0]


@router.patch("/{task_id}", response_model=TaskOut)
async def update_task(task_id: uuid.UUID, body: TaskUpdate, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> TaskOut:
    try:
        task = await task_service.update_task(db, member.organization_id, task_id, body)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    return (await _outs(db, [task]))[0]


@router.post("/{task_id}/complete", response_model=TaskOut)
async def complete_task(task_id: uuid.UUID, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> TaskOut:
    try:
        task = await task_service.complete_task(db, member.organization_id, task_id, member.user_id)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    await audit_service.record(
        db, "task.completed", organization_id=member.organization_id, user_id=member.user_id, resource_type="task", resource_id=task.id
    )
    return (await _outs(db, [task]))[0]
