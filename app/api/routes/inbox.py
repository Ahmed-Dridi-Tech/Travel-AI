"""The inbox: conversations, their messages and assignment, the people they can be assigned to, and the customer timeline. All under
/organizations/{org_id}: the caller must be an active member of that organization (403 otherwise) and at least an operator (a viewer
reads nothing here). An id of another organization is a 404."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.agents import http_error
from app.core.dependencies import require_role
from app.database.models import InboxConversation, InboxMessage, Inquiry, Membership, SenderTypeEnum, Team, User
from app.database.session import get_db
from app.schemas.inbox import (
    Assignee,
    AssignRequest,
    ConversationDetail,
    ConversationOut,
    ConversationPage,
    MessageCreate,
    MessageOut,
    MessagePreview,
    PriorityUpdate,
    TagsUpdate,
    TimelineEntry,
)
from app.schemas.workflows import InquirySummary
from app.services import audit_service, conversation_service
from app.services.conversation_service import ConversationFilters
from app.services.errors import ConflictError, InvalidInputError, NotFoundError
from app.services.sla_service import SLAService

router = APIRouter(prefix="/organizations/{org_id}", tags=["inbox"])

operator_up = require_role("operator", "admin", "owner")
SERVICE_ERRORS = (NotFoundError, ConflictError, InvalidInputError)


def _inquiry_summary(inquiry: Inquiry | None) -> InquirySummary | None:
    if inquiry is None:
        return None
    return InquirySummary(
        id=inquiry.id, inquiry_type=inquiry.inquiry_type.value, status=inquiry.status.value, destination=inquiry.destination,
        departure_date=inquiry.departure_date, return_date=inquiry.return_date, travelers=inquiry.travelers, customer_name=inquiry.customer_name,
        customer_phone=inquiry.customer_phone, callback_time=inquiry.callback_time, agent_summary=inquiry.agent_summary,
        agent_recommendation=inquiry.agent_recommendation, raw_message=inquiry.raw_message, created_at=inquiry.created_at,
    )


async def _names(db: AsyncSession, user_ids: set[uuid.UUID], team_ids: set[uuid.UUID]) -> tuple[dict[uuid.UUID, str], dict[uuid.UUID, str]]:
    users: dict[uuid.UUID, str] = {}
    teams: dict[uuid.UUID, str] = {}
    if user_ids:
        users = {u.id: (u.full_name or u.email) for u in (await db.execute(select(User).where(User.id.in_(user_ids)))).scalars().all()}
    if team_ids:
        teams = {t.id: t.name for t in (await db.execute(select(Team).where(Team.id.in_(team_ids)))).scalars().all()}
    return users, teams


def _out(c: InboxConversation, users: dict[uuid.UUID, str], teams: dict[uuid.UUID, str], preview: InboxMessage | None = None) -> ConversationOut:
    return ConversationOut(
        id=c.id, channel=c.channel.value, status=c.status.value, priority=c.priority.value, inquiry_id=c.inquiry_id,
        assigned_to_user_id=c.assigned_to_user_id, assigned_to_user_name=users.get(c.assigned_to_user_id) if c.assigned_to_user_id else None,
        assigned_to_team_id=c.assigned_to_team_id, assigned_to_team_name=teams.get(c.assigned_to_team_id) if c.assigned_to_team_id else None,
        subject=c.subject, customer_name=c.customer_name, customer_phone=c.customer_phone, customer_email=c.customer_email,
        first_message_at=c.first_message_at, last_message_at=c.last_message_at, resolved_at=c.resolved_at, sla_due_at=c.sla_due_at, ai_paused=c.ai_paused, tags=list(c.tags or []),
        created_at=c.created_at,
        last_message=MessagePreview(sender_type=preview.sender_type.value, content=preview.content[:200], is_internal=preview.is_internal) if preview else None,
    )


async def _outs(db: AsyncSession, conversations: list[InboxConversation]) -> list[ConversationOut]:
    users, teams = await _names(
        db, {c.assigned_to_user_id for c in conversations if c.assigned_to_user_id}, {c.assigned_to_team_id for c in conversations if c.assigned_to_team_id}
    )
    previews = await conversation_service.previews(db, [c.id for c in conversations])
    return [_out(c, users, teams, previews.get(c.id)) for c in conversations]


async def _message_outs(db: AsyncSession, messages: list[InboxMessage]) -> list[MessageOut]:
    users, _ = await _names(db, {m.sender_user_id for m in messages if m.sender_user_id}, set())
    out = []
    for message in messages:
        item = MessageOut.model_validate(message)
        item.sender_name = users.get(message.sender_user_id) if message.sender_user_id else None
        out.append(item)
    return out


async def _audit(db: AsyncSession, action: str, member: Membership, conversation_id: uuid.UUID, **payload: Any) -> None:
    await audit_service.record(
        db, action, organization_id=member.organization_id, user_id=member.user_id, resource_type="inbox_conversation", resource_id=conversation_id, payload=payload
    )


# ------------------------------------------------------------------ conversations
@router.get("/conversations", response_model=ConversationPage)
async def list_conversations(
    state: str | None = Query(default="open", alias="status", description="open (default) | assigned | pending | resolved | closed | all"),
    priority: str | None = None,
    assigned_to_user_id: uuid.UUID | None = None,
    assigned_to_team_id: uuid.UUID | None = None,
    channel: str | None = None,
    search: str | None = Query(default=None, max_length=100, description="customer name, phone, e-mail or subject"),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    member: Membership = Depends(operator_up),
    db: AsyncSession = Depends(get_db),
) -> ConversationPage:
    """The organization's conversations, the most recently active first. Only the open ones unless `status` says otherwise."""
    filters = ConversationFilters(
        status=state, priority=priority, assigned_to_user_id=assigned_to_user_id, assigned_to_team_id=assigned_to_team_id, channel=channel,
        search=search, page=page, page_size=page_size,
    )
    try:
        result = await conversation_service.list_conversations(db, member.organization_id, filters)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    return ConversationPage(items=await _outs(db, result.items), total=result.total, page=result.page, page_size=result.page_size)


@router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
async def get_conversation(conversation_id: uuid.UUID, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> ConversationDetail:
    """One conversation with its whole thread (internal notes and system events included: this is the agents' view)."""
    try:
        conversation = await conversation_service.get_conversation(db, member.organization_id, conversation_id)
        messages = await conversation_service.list_messages(db, member.organization_id, conversation_id)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    (head,) = await _outs(db, [conversation])
    inquiry = await db.get(Inquiry, conversation.inquiry_id) if conversation.inquiry_id else None
    if inquiry is not None and inquiry.org_id != member.organization_id:
        inquiry = None
    return ConversationDetail(**head.model_dump(), messages=await _message_outs(db, messages), inquiry=_inquiry_summary(inquiry))


@router.post("/conversations/{conversation_id}/assign", response_model=ConversationOut)
async def assign(conversation_id: uuid.UUID, body: AssignRequest, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> ConversationOut:
    try:
        conversation = await conversation_service.assign_conversation(
            db, member.organization_id, conversation_id, body.user_id, body.team_id, assigned_by=member.user_id
        )
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    await _audit(db, "inbox.conversation.assigned", member, conversation.id, user_id=str(body.user_id) if body.user_id else None, team_id=str(body.team_id) if body.team_id else None)
    return (await _outs(db, [conversation]))[0]


@router.post("/conversations/{conversation_id}/messages", response_model=MessageOut, status_code=status.HTTP_201_CREATED)
async def post_message(conversation_id: uuid.UUID, body: MessageCreate, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> MessageOut:
    """An agent writes in the thread (the sender is always the signed-in agent), or leaves an internal note for the others."""
    try:
        message = await conversation_service.add_message(
            db, member.organization_id, conversation_id, SenderTypeEnum.AGENT, body.content, sender_user_id=member.user_id, is_internal=body.is_internal
        )
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    return (await _message_outs(db, [message]))[0]


@router.post("/conversations/{conversation_id}/resolve", response_model=ConversationOut)
async def resolve(conversation_id: uuid.UUID, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> ConversationOut:
    try:
        conversation = await conversation_service.resolve_conversation(db, member.organization_id, conversation_id, member.user_id)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    await _audit(db, "inbox.conversation.resolved", member, conversation.id)
    return (await _outs(db, [conversation]))[0]


@router.post("/conversations/{conversation_id}/takeover", response_model=ConversationOut)
async def takeover(conversation_id: uuid.UUID, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> ConversationOut:
    """The signed-in agent takes the case: it is theirs and its inquiry is marked handled."""
    try:
        conversation = await conversation_service.human_takeover(db, member.organization_id, conversation_id, member.user_id)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    await _audit(db, "inbox.conversation.takeover", member, conversation.id)
    return (await _outs(db, [conversation]))[0]


@router.post("/conversations/{conversation_id}/resume-ai", response_model=ConversationOut)
async def resume_ai(conversation_id: uuid.UUID, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> ConversationOut:
    """Gives the conversation back to the assistant (after a takeover paused it)."""
    try:
        conversation = await conversation_service.resume_ai(db, member.organization_id, conversation_id, member.user_id)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    await _audit(db, "inbox.conversation.ai_resumed", member, conversation.id)
    return (await _outs(db, [conversation]))[0]


@router.patch("/conversations/{conversation_id}/priority", response_model=ConversationOut)
async def set_priority(conversation_id: uuid.UUID, body: PriorityUpdate, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> ConversationOut:
    try:
        conversation = await conversation_service.set_priority(db, member.organization_id, conversation_id, body.priority)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    return (await _outs(db, [conversation]))[0]


@router.patch("/conversations/{conversation_id}/tags", response_model=ConversationOut)
async def set_tags(conversation_id: uuid.UUID, body: TagsUpdate, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> ConversationOut:
    try:
        conversation = await conversation_service.set_tags(db, member.organization_id, conversation_id, body.tags)
    except SERVICE_ERRORS as exc:
        raise http_error(exc) from exc
    return (await _outs(db, [conversation]))[0]


# ------------------------------------------------------------------ who can be assigned
@router.get("/assignees", response_model=list[Assignee])
async def assignees(member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> list[Assignee]:
    """The organization's active users (id, name, e-mail, role): what the assign and task pickers list."""
    rows = (
        await db.execute(
            select(User, Membership.role).join(Membership, Membership.user_id == User.id)
            .where(Membership.organization_id == member.organization_id, Membership.is_active.is_(True), User.is_active.is_(True))
            .order_by(User.full_name, User.email)
        )
    ).all()
    return [Assignee(id=u.id, full_name=u.full_name, email=u.email, role=role) for u, role in rows]


# ------------------------------------------------------------------ the customer
@router.get("/customers/{key}/timeline", response_model=list[TimelineEntry])
async def customer_timeline(key: str, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db)) -> list[TimelineEntry]:
    """Everything one customer (a phone number or an e-mail address) has asked this organization, the latest first. Unknown: an empty list."""
    if len(key) > 254:
        raise HTTPException(422, "The customer key is too long")
    entries = await conversation_service.customer_timeline(db, member.organization_id, key)
    outs = await _outs(db, [c for c, _, _ in entries])
    return [TimelineEntry(conversation=out, inquiry=_inquiry_summary(inquiry), message_count=count) for out, (_, inquiry, count) in zip(outs, entries)]


@router.get("/sla/overdue")
async def overdue_conversations(
    limit: int = Query(50, ge=1, le=200), member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """The conversations whose SLA has passed and that nobody has resolved, the longest overdue first (`conversations`, at most `limit`),
    and how many there are in all (`count`). The deadline comes from the priority: urgent 1 h, high 2 h, normal 8 h, low 24 h."""
    count = await SLAService.get_overdue_count(db, member.organization_id)
    rows = await SLAService.get_overdue_conversations(db, member.organization_id, limit)
    return {"count": count, "conversations": [item.model_dump(mode="json") for item in await _outs(db, rows)]}
