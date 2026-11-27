"""Tasks: work for a person of the agency, optionally about a conversation or an inquiry. Created by people (the tasks board) or by a
workflow (a `create_task` step, delivered through the outbox). Every function takes the organization and only sees its rows; nothing
here commits."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import (
    InboxConversation,
    Inquiry,
    Membership,
    Task,
    TaskPriorityEnum,
    TaskStatusEnum,
    WorkflowExecution,
)
from app.database.models.base import utcnow
from app.schemas.inbox import TaskCreate, TaskUpdate
from app.services.errors import ConflictError, InvalidInputError, NotFoundError
from app.services.pagination import Page, clamp

MAX_TITLE = 200
DEFAULT_WORKFLOW_TITLE = "Tâche automatique"


@dataclass
class TaskFilters:
    status: str | None = None
    assigned_to_user_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    due_before: datetime | None = None
    page: int = 1
    page_size: int = 100


async def _check_assignee(db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> None:
    member = (
        await db.execute(select(Membership.id).where(Membership.organization_id == org_id, Membership.user_id == user_id, Membership.is_active.is_(True)))
    ).first()
    if member is None:
        raise InvalidInputError("That user is not a member of this organization")


async def _check_links(db: AsyncSession, org_id: uuid.UUID, conversation_id: uuid.UUID | None, inquiry_id: uuid.UUID | None) -> None:
    if conversation_id is not None:
        found = (await db.execute(select(InboxConversation.id).where(InboxConversation.id == conversation_id, InboxConversation.organization_id == org_id))).first()
        if found is None:
            raise InvalidInputError("Unknown conversation")
    if inquiry_id is not None:
        found = (await db.execute(select(Inquiry.id).where(Inquiry.id == inquiry_id, Inquiry.org_id == org_id))).first()
        if found is None:
            raise InvalidInputError("Unknown inquiry")


async def get_task(db: AsyncSession, org_id: uuid.UUID, task_id: uuid.UUID, *, for_update: bool = False) -> Task:
    stmt = select(Task).where(Task.id == task_id, Task.organization_id == org_id)
    if for_update:
        stmt = stmt.with_for_update()
    task = (await db.execute(stmt)).scalar_one_or_none()
    if task is None:
        raise NotFoundError("Task not found")
    return task


async def create_task(db: AsyncSession, org_id: uuid.UUID, created_by_user_id: uuid.UUID | None, data: TaskCreate) -> Task:
    """A task made by a person. Its assignee must belong to the organization, and its conversation and inquiry too."""
    if data.assigned_to_user_id is not None:
        await _check_assignee(db, org_id, data.assigned_to_user_id)
    await _check_links(db, org_id, data.conversation_id, data.inquiry_id)
    task = Task(
        organization_id=org_id, created_by_user_id=created_by_user_id, assigned_to_user_id=data.assigned_to_user_id, conversation_id=data.conversation_id,
        inquiry_id=data.inquiry_id, title=data.title, description=data.description, priority=TaskPriorityEnum(data.priority), due_at=data.due_at, source="user",
    )
    db.add(task)
    await db.flush()
    return task


async def list_tasks(db: AsyncSession, org_id: uuid.UUID, filters: TaskFilters | None = None) -> Page[Task]:
    """Tasks, the ones due soonest first (those with no due date after them), then the newest."""
    filters = filters or TaskFilters()
    page, page_size = clamp(filters.page, filters.page_size)
    conditions: list[Any] = [Task.organization_id == org_id]
    if filters.status:
        try:
            conditions.append(Task.status == TaskStatusEnum(filters.status))
        except ValueError:
            raise InvalidInputError(f"status must be one of {', '.join(m.value for m in TaskStatusEnum)}") from None
    if filters.assigned_to_user_id:
        conditions.append(Task.assigned_to_user_id == filters.assigned_to_user_id)
    if filters.conversation_id:
        conditions.append(Task.conversation_id == filters.conversation_id)
    if filters.due_before:
        conditions.append(Task.due_at.is_not(None))
        conditions.append(Task.due_at < filters.due_before)
    total = (await db.execute(select(func.count()).select_from(Task).where(*conditions))).scalar_one()
    rows = (
        await db.execute(
            select(Task).where(*conditions).order_by(Task.due_at.asc().nulls_last(), Task.created_at.desc()).limit(page_size).offset((page - 1) * page_size)
        )
    ).scalars().all()
    return Page(list(rows), total, page, page_size)


async def update_task(db: AsyncSession, org_id: uuid.UUID, task_id: uuid.UUID, data: TaskUpdate) -> Task:
    """Changes only the fields that were sent. Moving a task to `done` stamps `completed_at`; moving it back clears it."""
    task = await get_task(db, org_id, task_id, for_update=True)
    changes = data.model_dump(exclude_unset=True)
    if "assigned_to_user_id" in changes and changes["assigned_to_user_id"] is not None:
        await _check_assignee(db, org_id, changes["assigned_to_user_id"])
    if "conversation_id" in changes or "inquiry_id" in changes:
        await _check_links(db, org_id, changes.get("conversation_id"), changes.get("inquiry_id"))
    for field in ("title", "description", "assigned_to_user_id", "due_at", "conversation_id", "inquiry_id"):
        if field in changes:
            setattr(task, field, changes[field])
    if changes.get("priority") is not None:
        task.priority = TaskPriorityEnum(changes["priority"])
    if changes.get("status") is not None:
        new = TaskStatusEnum(changes["status"])
        if new == TaskStatusEnum.DONE and task.status != TaskStatusEnum.DONE:
            task.completed_at = utcnow()
        elif new != TaskStatusEnum.DONE:
            task.completed_at = None
        task.status = new
    return task


async def complete_task(db: AsyncSession, org_id: uuid.UUID, task_id: uuid.UUID, completed_by_user_id: uuid.UUID | None = None) -> Task:
    """Marks the task done (and stamps when). A task already done or cancelled cannot be completed."""
    task = await get_task(db, org_id, task_id, for_update=True)
    if task.status in (TaskStatusEnum.DONE, TaskStatusEnum.CANCELLED):
        raise ConflictError(f"This task is already {task.status.value}")
    task.status, task.completed_at = TaskStatusEnum.DONE, utcnow()
    return task


async def create_task_from_workflow(db: AsyncSession, org_id: uuid.UUID | None, payload: dict[str, Any]) -> Task:
    """The `task_created` outbox event a workflow's `create_task` step wrote: makes the task. `params` may carry `title`, `description`,
    `priority` (low | normal | high), `due_in_hours`, `assigned_to_user_id` and `conversation_id`; when the workflow runs for an
    inquiry that has an inbox conversation, the task is tied to both. A ValueError (bad payload) makes the event fail and retry."""
    if org_id is None:
        raise ValueError("a task event needs an organization")
    params = payload.get("params") or {}
    if not isinstance(params, dict):
        raise ValueError("task params must be an object")
    title = " ".join(str(params.get("title") or DEFAULT_WORKFLOW_TITLE).split())[:MAX_TITLE]
    priority = str(params.get("priority") or "normal")
    if priority not in {m.value for m in TaskPriorityEnum}:
        raise ValueError(f"unknown task priority {priority!r}")
    execution_id = _uuid(payload.get("execution_id"))
    execution = await db.get(WorkflowExecution, execution_id) if execution_id else None
    if execution is not None and execution.organization_id != org_id:
        execution = None
    inquiry = await db.get(Inquiry, execution.inquiry_id) if execution is not None and execution.inquiry_id else None
    if inquiry is not None and inquiry.org_id != org_id:
        inquiry = None
    conversation_id = _uuid(params.get("conversation_id")) or (inquiry.inbox_conversation_id if inquiry is not None else None)
    assignee = _uuid(params.get("assigned_to_user_id"))
    if assignee is not None:
        try:
            await _check_assignee(db, org_id, assignee)
        except InvalidInputError:
            assignee = None  # a workflow that names someone who has left still makes the task, unassigned
    hours = params.get("due_in_hours")
    task = Task(
        organization_id=org_id, conversation_id=conversation_id, inquiry_id=inquiry.id if inquiry is not None else None, assigned_to_user_id=assignee,
        workflow_execution_id=execution.id if execution is not None else None, source="workflow", title=title,
        description=str(params["description"])[:5000] if params.get("description") else None, priority=TaskPriorityEnum(priority),
        due_at=utcnow() + timedelta(hours=float(hours)) if isinstance(hours, (int, float)) and hours > 0 else None,
    )
    db.add(task)
    await db.flush()
    return task


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None
