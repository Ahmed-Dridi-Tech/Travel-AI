"""The inbox: conversations a person of the agency works on. An inbox conversation is a case (it starts from an inquiry), not the AI chat
thread: the chat's messages are mirrored into it, next to what only the agency sees (internal notes, system events).

Every function takes the organization and only sees that organization's rows: an id of another organization is NotFoundError.
Nothing here commits: the caller's transaction does."""

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.phone import normalize_phone
from app.database.models import (
    ChannelEnum,
    ContentTypeEnum,
    Conversation,
    ConversationPriorityEnum,
    ConversationStatusEnum,
    InboxConversation,
    InboxMessage,
    Inquiry,
    InquiryStatusEnum,
    InquiryTypeEnum,
    Membership,
    Message,
    RoleEnum,
    SenderTypeEnum,
    Team,
    User,
    WorkflowExecution,
)
from app.database.models.base import utcnow
from app.services import inquiry_rules
from app.services.event_bus import EventBus
from app.services.errors import ConflictError, InvalidInputError, NotFoundError
from app.services.pagination import Page, clamp, like_pattern
from app.services.sla_service import SLAService

MAX_MESSAGE_CHARS = 10_000
PREVIEW_CHARS = 80  # how much of a message an event carries
MAX_TAGS = 20
MAX_TAG_CHARS = 40
INQUIRY_LABELS = {
    InquiryTypeEnum.FLIGHT: "Vol", InquiryTypeEnum.HOTEL: "Hôtel", InquiryTypeEnum.PACKAGE: "Voyage organisé", InquiryTypeEnum.OTHER: "Demande",
    InquiryTypeEnum.APPOINTMENT: "Rendez-vous",
}
AI_PAUSED_EVENT = "Un agent humain a pris en charge cette conversation. L'assistant IA est mis en pause."
AI_RESUMED_EVENT = "L'assistant IA a repris."
CLOSED_STATUSES = (ConversationStatusEnum.RESOLVED, ConversationStatusEnum.CLOSED)


@dataclass
class ConversationFilters:
    """`status`: one status, or None / "all" for every status. The default is the open conversations, the ones nobody has taken yet."""

    status: str | None = "open"
    priority: str | None = None
    assigned_to_user_id: uuid.UUID | None = None
    assigned_to_team_id: uuid.UUID | None = None
    channel: str | None = None
    search: str | None = None  # customer name, phone, e-mail or subject
    page: int = 1
    page_size: int = 25


def _enum(enum_cls: type, value: Any, what: str) -> Any:
    try:
        return enum_cls(value)
    except ValueError:
        raise InvalidInputError(f"{what} must be one of {', '.join(m.value for m in enum_cls)}") from None


def customer_visible(messages: list[InboxMessage]) -> list[InboxMessage]:
    """What a customer may ever be shown: not the agents' internal notes, not the system events. (No customer-facing route reads the inbox
    yet; this is the single place such a route must go through.)"""
    return [m for m in messages if not m.is_internal and m.sender_type != SenderTypeEnum.SYSTEM]


async def _user_name(db: AsyncSession, user_id: uuid.UUID | None) -> str:
    user = await db.get(User, user_id) if user_id else None
    return (user.full_name or user.email) if user else "someone"


async def get_conversation(db: AsyncSession, org_id: uuid.UUID, conversation_id: uuid.UUID, *, for_update: bool = False) -> InboxConversation:
    stmt = select(InboxConversation).where(InboxConversation.id == conversation_id, InboxConversation.organization_id == org_id)
    if for_update:
        stmt = stmt.with_for_update()
    conversation = (await db.execute(stmt)).scalar_one_or_none()
    if conversation is None:
        raise NotFoundError("Conversation not found")
    return conversation


async def list_messages(db: AsyncSession, org_id: uuid.UUID, conversation_id: uuid.UUID, *, customer_facing: bool = False) -> list[InboxMessage]:
    """The thread, oldest first. `customer_facing` leaves out internal notes and system events."""
    await get_conversation(db, org_id, conversation_id)
    rows = (
        await db.execute(
            select(InboxMessage).where(InboxMessage.conversation_id == conversation_id, InboxMessage.organization_id == org_id).order_by(InboxMessage.created_at)
        )
    ).scalars().all()
    return customer_visible(list(rows)) if customer_facing else list(rows)


# ------------------------------------------------------------------ messages
async def add_message(
    db: AsyncSession, org_id: uuid.UUID, conversation_id: uuid.UUID, sender_type: SenderTypeEnum | str, content: str,
    sender_user_id: uuid.UUID | None = None, is_internal: bool = False, *, content_type: ContentTypeEnum = ContentTypeEnum.TEXT,
    extra: dict[str, Any] | None = None, created_at: Any = None, source_message_id: uuid.UUID | None = None, notify: bool = True,
) -> InboxMessage:
    """Adds a line to the thread and moves the conversation's `last_message_at` (and `first_message_at` for the first one).
    Only an agent (or the system) writes internal notes. Dashboards watching the organization are told (`message.received`) unless `notify`
    is false (the first copy of a chat into a new conversation: `conversation.created` says it)."""
    sender = _enum(SenderTypeEnum, sender_type, "sender_type")
    content = (content or "").strip()
    if not content:
        raise InvalidInputError("A message cannot be empty")
    if len(content) > MAX_MESSAGE_CHARS:
        raise InvalidInputError(f"A message is at most {MAX_MESSAGE_CHARS} characters")
    if is_internal and sender not in (SenderTypeEnum.AGENT, SenderTypeEnum.SYSTEM):
        raise InvalidInputError("Only an agent can write an internal note")
    conversation = await get_conversation(db, org_id, conversation_id)
    message = InboxMessage(
        conversation_id=conversation.id, organization_id=org_id, sender_type=sender, sender_user_id=sender_user_id, content=content,
        content_type=content_type, is_internal=is_internal, extra=extra or {}, source_message_id=source_message_id,
    )
    if created_at is not None:
        message.created_at = created_at
    db.add(message)
    await db.flush()
    when = message.created_at or utcnow()
    if conversation.first_message_at is None or when < conversation.first_message_at:
        conversation.first_message_at = when
    if conversation.last_message_at is None or when > conversation.last_message_at:
        conversation.last_message_at = when
    if notify:
        await EventBus.publish(
            str(org_id), "message.received",
            {
                "conversation_id": str(conversation.id), "message_id": str(message.id), "sender_type": sender.value, "is_internal": is_internal,
                "content_preview": content[:PREVIEW_CHARS],
            },
        )
    return message


async def _event(db: AsyncSession, conversation: InboxConversation, text: str, *, notify: bool = True, **extra: Any) -> InboxMessage:
    """A system line in the thread ("Assigned to Sarra"): what happened, for the agents. `extra["event"]` names it."""
    return await add_message(
        db, conversation.organization_id, conversation.id, SenderTypeEnum.SYSTEM, text, content_type=ContentTypeEnum.EVENT, extra=extra, notify=notify
    )


# ------------------------------------------------------------------ creating a conversation from an inquiry, mirroring the chat
async def get_or_create_conversation(
    db: AsyncSession, org_id: uuid.UUID, inquiry_id: uuid.UUID, channel: ChannelEnum | str = ChannelEnum.CHAT
) -> InboxConversation:
    """The inbox conversation of an inquiry: the one it already has, or a new one (customer details from the inquiry, the chat so far
    copied into its thread) that the inquiry is then linked to."""
    inquiry = (await db.execute(select(Inquiry).where(Inquiry.id == inquiry_id, Inquiry.org_id == org_id).with_for_update())).scalar_one_or_none()
    if inquiry is None:
        raise NotFoundError("Inquiry not found")
    if inquiry.inbox_conversation_id is not None:
        existing = (
            await db.execute(
                select(InboxConversation).where(InboxConversation.id == inquiry.inbox_conversation_id, InboxConversation.organization_id == org_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing
    destination = inquiry.destination or "destination à préciser"
    conversation = InboxConversation(
        organization_id=org_id, channel=_enum(ChannelEnum, channel, "channel"), inquiry_id=inquiry.id, chat_conversation_id=inquiry.conversation_id,
        subject=f"{INQUIRY_LABELS.get(inquiry.inquiry_type, 'Demande')} · {destination}"[:200], customer_name=inquiry.customer_name,
        customer_phone=inquiry.customer_phone,
    )
    await SLAService.set_sla(db, conversation)  # the clock starts with the conversation
    db.add(conversation)
    await db.flush()
    inquiry.inbox_conversation_id = conversation.id
    await sync_chat_messages(db, conversation, notify=False)
    await _event(db, conversation, f"Inquiry recorded (reference {str(inquiry.id)[:8].upper()})", event="created", inquiry_id=str(inquiry.id), notify=False)
    await EventBus.publish(
        str(org_id), "conversation.created",
        {"conversation_id": str(conversation.id), "channel": conversation.channel.value, "customer_name": conversation.customer_name, "status": conversation.status.value},
    )
    return conversation


async def sync_chat_messages(db: AsyncSession, conversation: InboxConversation, *, notify: bool = True) -> int:
    """Copies the chat messages the thread does not have yet (the customer's as `customer`, the assistant's as `ai`), in their original
    order and with their original times. Safe to repeat: a message already copied is skipped. Returns how many were added."""
    if conversation.chat_conversation_id is None:
        return 0
    copied = select(InboxMessage.source_message_id).where(InboxMessage.conversation_id == conversation.id, InboxMessage.source_message_id.is_not(None))
    new = (
        await db.execute(
            select(Message).where(Message.conversation_id == conversation.chat_conversation_id, Message.id.not_in(copied)).order_by(Message.created_at)
        )
    ).scalars().all()
    for chat_message in new:
        await add_message(
            db, conversation.organization_id, conversation.id, SenderTypeEnum.CUSTOMER if chat_message.role == RoleEnum.USER else SenderTypeEnum.AI,
            chat_message.content, created_at=chat_message.created_at, source_message_id=chat_message.id, notify=notify,
        )
    if any(m.role == RoleEnum.USER for m in new) and conversation.status in (*CLOSED_STATUSES, ConversationStatusEnum.PENDING):
        # the customer wrote again: the case is back (with whoever had it, else in the open list)
        conversation.status = ConversationStatusEnum.ASSIGNED if conversation.assigned_to_user_id else ConversationStatusEnum.OPEN
        conversation.resolved_at = None
        await _event(db, conversation, "The customer wrote again: conversation reopened", event="reopened")
    return len(new)


async def mirror_chat(db: AsyncSession, chat_conversation_id: uuid.UUID) -> int:
    """After a chat turn: brings every inbox conversation that mirrors this chat up to date. Does nothing for a chat without one."""
    rows = (await db.execute(select(InboxConversation).where(InboxConversation.chat_conversation_id == chat_conversation_id))).scalars().all()
    return sum([await sync_chat_messages(db, c) for c in rows])


# ------------------------------------------------------------------ listing
async def list_conversations(db: AsyncSession, org_id: uuid.UUID, filters: ConversationFilters | None = None) -> Page[InboxConversation]:
    """The organization's conversations, the most recently active first (those without a message last)."""
    filters = filters or ConversationFilters()
    page, page_size = clamp(filters.page, filters.page_size)
    conditions: list[Any] = [InboxConversation.organization_id == org_id]
    if filters.status and filters.status != "all":
        conditions.append(InboxConversation.status == _enum(ConversationStatusEnum, filters.status, "status"))
    if filters.priority:
        conditions.append(InboxConversation.priority == _enum(ConversationPriorityEnum, filters.priority, "priority"))
    if filters.channel:
        conditions.append(InboxConversation.channel == _enum(ChannelEnum, filters.channel, "channel"))
    if filters.assigned_to_user_id:
        conditions.append(InboxConversation.assigned_to_user_id == filters.assigned_to_user_id)
    if filters.assigned_to_team_id:
        conditions.append(InboxConversation.assigned_to_team_id == filters.assigned_to_team_id)
    if filters.search and filters.search.strip():
        pattern = like_pattern(filters.search.strip())
        conditions.append(or_(*[col.ilike(pattern, escape="\\") for col in (
            InboxConversation.customer_name, InboxConversation.customer_phone, InboxConversation.customer_email, InboxConversation.subject)]))
    total = (await db.execute(select(func.count()).select_from(InboxConversation).where(*conditions))).scalar_one()
    rows = (
        await db.execute(
            select(InboxConversation).where(*conditions)
            .order_by(InboxConversation.last_message_at.desc().nulls_last(), InboxConversation.created_at.desc())
            .limit(page_size).offset((page - 1) * page_size)
        )
    ).scalars().all()
    return Page(list(rows), total, page, page_size)


async def previews(db: AsyncSession, conversation_ids: list[uuid.UUID]) -> dict[uuid.UUID, InboxMessage]:
    """The last real message (not a system event) of each conversation, for the list."""
    if not conversation_ids:
        return {}
    rows = (
        await db.execute(
            select(InboxMessage).where(InboxMessage.conversation_id.in_(conversation_ids), InboxMessage.sender_type != SenderTypeEnum.SYSTEM)
            .distinct(InboxMessage.conversation_id).order_by(InboxMessage.conversation_id, InboxMessage.created_at.desc())
        )
    ).scalars().all()
    return {m.conversation_id: m for m in rows}


# ------------------------------------------------------------------ what an agent does
async def _check_assignee(db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID) -> None:
    member = (
        await db.execute(select(Membership.id).where(Membership.organization_id == org_id, Membership.user_id == user_id, Membership.is_active.is_(True)))
    ).first()
    if member is None:
        raise InvalidInputError("That user is not a member of this organization")


async def assign_conversation(
    db: AsyncSession, org_id: uuid.UUID, conversation_id: uuid.UUID, user_id: uuid.UUID | None = None, team_id: uuid.UUID | None = None,
    *, assigned_by: uuid.UUID | None = None,
) -> InboxConversation:
    """Gives the conversation to a user and/or a team (each is set only when given) and writes who got it into the thread."""
    if user_id is None and team_id is None:
        raise InvalidInputError("Give a user or a team to assign the conversation to")
    conversation = await get_conversation(db, org_id, conversation_id, for_update=True)
    if conversation.status in CLOSED_STATUSES:
        raise ConflictError(f"This conversation is {conversation.status.value}")
    names: list[str] = []
    if user_id is not None:
        await _check_assignee(db, org_id, user_id)
        conversation.assigned_to_user_id = user_id
        names.append(await _user_name(db, user_id))
    if team_id is not None:
        team = (await db.execute(select(Team).where(Team.id == team_id, Team.organization_id == org_id, Team.is_active.is_(True)))).scalar_one_or_none()
        if team is None:
            raise InvalidInputError("Unknown team")
        conversation.assigned_to_team_id = team_id
        names.append(f"team {team.name}")
    conversation.status = ConversationStatusEnum.ASSIGNED
    await _event(db, conversation, f"Assigned to {' and '.join(names)}", event="assigned", user_id=str(user_id) if user_id else None,
                 team_id=str(team_id) if team_id else None, by=str(assigned_by) if assigned_by else None)
    await EventBus.publish(
        str(org_id), "conversation.assigned",
        {"conversation_id": str(conversation.id), "assigned_to_user_id": str(user_id) if user_id else None, "assigned_to_team_id": str(team_id) if team_id else None},
    )
    return conversation


async def resolve_conversation(db: AsyncSession, org_id: uuid.UUID, conversation_id: uuid.UUID, resolved_by_user_id: uuid.UUID | None) -> InboxConversation:
    conversation = await get_conversation(db, org_id, conversation_id, for_update=True)
    if conversation.status in CLOSED_STATUSES:
        raise ConflictError(f"This conversation is already {conversation.status.value}")
    conversation.status, conversation.resolved_at = ConversationStatusEnum.RESOLVED, utcnow()
    conversation.ai_paused = False  # the case is closed: if the customer writes again, the assistant answers (and the case reopens)
    await _event(db, conversation, f"Resolved by {await _user_name(db, resolved_by_user_id)}", event="resolved", by=str(resolved_by_user_id) if resolved_by_user_id else None)
    await EventBus.publish(str(org_id), "conversation.resolved", {"conversation_id": str(conversation.id)})
    return conversation


async def human_takeover(db: AsyncSession, org_id: uuid.UUID, conversation_id: uuid.UUID, agent_user_id: uuid.UUID) -> InboxConversation:
    """A person takes the case: it is theirs, and its inquiry is marked `handled` (a person is dealing with it directly). If that
    inquiry's workflow was waiting for an approval, the workflow is cancelled: nobody is going to approve something a person is handling."""
    conversation = await get_conversation(db, org_id, conversation_id, for_update=True)
    if conversation.status in CLOSED_STATUSES:
        raise ConflictError(f"This conversation is {conversation.status.value}")
    await _check_assignee(db, org_id, agent_user_id)
    conversation.assigned_to_user_id, conversation.status = agent_user_id, ConversationStatusEnum.ASSIGNED
    inquiry = await db.get(Inquiry, conversation.inquiry_id) if conversation.inquiry_id else None
    if inquiry is not None and inquiry.org_id == org_id and inquiry.status not in (InquiryStatusEnum.HANDLED, InquiryStatusEnum.CLOSED):
        inquiry_rules.check_transition(inquiry.status, InquiryStatusEnum.HANDLED)
        inquiry.status = InquiryStatusEnum.HANDLED
        execution = await db.get(WorkflowExecution, inquiry.workflow_execution_id) if inquiry.workflow_execution_id else None
        if execution is not None and execution.organization_id == org_id and execution.status == "waiting_human":
            execution.status, execution.error_message, execution.completed_at, execution.next_retry_at = "cancelled", "Taken over by a human agent", utcnow(), None
    await _event(
        db, conversation, f"Human agent {await _user_name(db, agent_user_id)} has taken over this conversation.", event="takeover", user_id=str(agent_user_id)
    )
    if not conversation.ai_paused:
        conversation.ai_paused = True  # the customer is told a person has the case, and the assistant answers nothing until it is resumed
        await _event(db, conversation, AI_PAUSED_EVENT, event="ai_paused")
    await EventBus.publish(str(org_id), "conversation.taken_over", {"conversation_id": str(conversation.id), "assigned_to_user_id": str(agent_user_id)})
    return conversation


async def resume_ai(db: AsyncSession, org_id: uuid.UUID, conversation_id: uuid.UUID, resumed_by: uuid.UUID | None = None) -> InboxConversation:
    """Gives the conversation back to the assistant. Resuming a conversation that is not paused changes (and writes) nothing."""
    conversation = await get_conversation(db, org_id, conversation_id, for_update=True)
    if conversation.ai_paused:
        conversation.ai_paused = False
        await _event(db, conversation, AI_RESUMED_EVENT, event="ai_resumed", by=str(resumed_by) if resumed_by else None)
    return conversation


async def is_ai_paused(db: AsyncSession, org_id: uuid.UUID, session_id: str) -> bool:
    """Has a person taken over the conversation of this chat session? One indexed lookup (the chat's own conversation, then the inbox
    conversations that mirror it); False for a session that has no inbox conversation."""
    found = (
        await db.execute(
            select(InboxConversation.id)
            .join(Conversation, Conversation.id == InboxConversation.chat_conversation_id)
            .where(
                Conversation.session_id == session_id, Conversation.org_id == org_id,
                InboxConversation.organization_id == org_id, InboxConversation.ai_paused.is_(True),
            )
            .limit(1)
        )
    ).first()
    return found is not None


async def set_priority(db: AsyncSession, org_id: uuid.UUID, conversation_id: uuid.UUID, priority: ConversationPriorityEnum | str) -> InboxConversation:
    conversation = await get_conversation(db, org_id, conversation_id, for_update=True)
    conversation.priority = _enum(ConversationPriorityEnum, priority, "priority")
    await SLAService.set_sla(db, conversation)  # a new priority is a new deadline, counted from now
    return conversation


async def set_tags(db: AsyncSession, org_id: uuid.UUID, conversation_id: uuid.UUID, tags: list[str]) -> InboxConversation:
    """Replaces the tags: trimmed, empty ones dropped, duplicates removed (case-insensitively), at most MAX_TAGS of MAX_TAG_CHARS."""
    clean: list[str] = []
    for tag in tags:
        tag = " ".join(str(tag).split())
        if not tag:
            continue
        if len(tag) > MAX_TAG_CHARS:
            raise InvalidInputError(f"A tag is at most {MAX_TAG_CHARS} characters")
        if tag.lower() not in [t.lower() for t in clean]:
            clean.append(tag)
    if len(clean) > MAX_TAGS:
        raise InvalidInputError(f"A conversation has at most {MAX_TAGS} tags")
    conversation = await get_conversation(db, org_id, conversation_id, for_update=True)
    conversation.tags = clean
    return conversation


# ------------------------------------------------------------------ the customer
async def customer_timeline(db: AsyncSession, org_id: uuid.UUID, key: str) -> list[tuple[InboxConversation, Inquiry | None, int]]:
    """Every conversation of one customer, found by phone number or e-mail address: (conversation, its inquiry, number of messages),
    the most recently active first. An unknown customer is an empty list."""
    key = (key or "").strip()
    if not key:
        return []
    phone = normalize_phone(key) if "@" not in key else None
    match = [InboxConversation.customer_email.ilike(key, escape="\\")] if "@" in key else [InboxConversation.customer_phone == (phone or key)]
    rows = (
        await db.execute(
            select(InboxConversation).where(InboxConversation.organization_id == org_id, or_(*match))
            .order_by(InboxConversation.last_message_at.desc().nulls_last(), InboxConversation.created_at.desc())
        )
    ).scalars().all()
    if not rows:
        return []
    counts = dict(
        (await db.execute(
            select(InboxMessage.conversation_id, func.count()).where(InboxMessage.conversation_id.in_([c.id for c in rows]), InboxMessage.sender_type != SenderTypeEnum.SYSTEM)
            .group_by(InboxMessage.conversation_id)
        )).all()
    )
    inquiries = {
        i.id: i
        for i in (await db.execute(select(Inquiry).where(Inquiry.id.in_([c.inquiry_id for c in rows if c.inquiry_id]), Inquiry.org_id == org_id))).scalars().all()
    }
    return [(c, inquiries.get(c.inquiry_id) if c.inquiry_id else None, int(counts.get(c.id, 0))) for c in rows]
