"""Phase 4: the human operations inbox: conversations (created from inquiries, mirroring the chat), assignment and takeover, internal notes,
teams, tasks (also those a workflow creates through the outbox) and the customer timeline.

Everything runs on the real test database in rolled-back transactions. The inbox conversation is a different thing from the AI chat
`Conversation`; these tests also check that the two stay separate (an internal note never reaches the chat history)."""

import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import AgentOrchestrator
from app.agent.tool_registry import ToolRegistry, _open_inbox_conversation
from app.database.models import (
    ChannelEnum,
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
    OutboxEvent,
    RoleEnum,
    SenderTypeEnum,
    Task,
    TaskStatusEnum,
    Team,
    TeamMember,
    User,
    WorkflowExecution,
)
from app.database.models.base import utcnow
from app.database.repositories import inquiry_repo
from app.integrations.llm.mock import MockLLMProvider
from app.nlp.entity_extractor import EntityResult
from app.schemas.inbox import ConversationDetail, MessageOut, TaskCreate, TaskOut, TaskUpdate, TeamOut, TeamCreate
from app.services import conversation_service as svc
from app.services import task_service, team_service
from app.services import workflow_engine as engine
from app.services.conversation_service import ConversationFilters
from app.services.errors import ConflictError, InvalidInputError, NotFoundError
from app.services.task_service import TaskFilters
from app.workers.outbox_processor import OutboxProcessor
from tests.auth_helpers import Account, api, register  # noqa: F401  (fixture)
from tests.knowledge_helpers import new_org
from tests.test_phase3 import GRAPH_STUBS, GRAPH_VIP, factory_for
from tests.unit.test_hotel_flow import needs_models

workflow_engine = engine.workflow_engine


# ------------------------------------------------------------------ helpers
async def new_user(db: AsyncSession, org_id: uuid.UUID, role: str = "operator", name: str | None = None, *, active: bool = True) -> User:
    user = User(email=f"u-{uuid.uuid4().hex[:10]}@example.test", hashed_password="not-a-real-hash", full_name=name)
    db.add(user)
    await db.flush()
    db.add(Membership(organization_id=org_id, user_id=user.id, role=role, is_active=active))
    await db.flush()
    return user


@dataclass
class Shop:
    """An organization with a chat thread, ready to get inquiries."""

    db: AsyncSession
    org_id: uuid.UUID

    async def chat(self, *turns: tuple[RoleEnum, str]) -> Conversation:
        chat = Conversation(session_id=f"p4-{uuid.uuid4()}", language="fr", org_id=self.org_id)
        self.db.add(chat)
        await self.db.flush()
        for role, text in turns:
            self.db.add(Message(conversation_id=chat.id, role=role, content=text))
            await self.db.flush()
        return chat

    async def inquiry(self, chat: Conversation | None = None, **values: Any) -> Inquiry:
        chat = chat or await self.chat()
        defaults: dict[str, Any] = dict(
            org_id=self.org_id, conversation_id=chat.id, inquiry_type=InquiryTypeEnum.HOTEL, destination="Sousse", language="fr", raw_message="un hôtel à Sousse",
            status=InquiryStatusEnum.PENDING_APPROVAL, customer_phone="+21655123456", customer_name="Ahmed Dridi", callback_time="demain matin", travelers=2,
        )
        return await inquiry_repo.create(self.db, **{**defaults, **values})

    async def conversation(self, **inquiry_values: Any) -> InboxConversation:
        return await svc.get_or_create_conversation(self.db, self.org_id, (await self.inquiry(**inquiry_values)).id)


@pytest.fixture
async def shop(db_session: AsyncSession) -> Shop:
    return Shop(db_session, await new_org(db_session))


async def thread(db: AsyncSession, conversation: InboxConversation) -> list[InboxMessage]:
    rows = await db.execute(select(InboxMessage).where(InboxMessage.conversation_id == conversation.id).order_by(InboxMessage.created_at))
    return list(rows.scalars().all())


def texts(messages: list[InboxMessage]) -> list[str]:
    return [m.content for m in messages]


# ================================================================== get_or_create_conversation
async def test_the_first_call_creates_the_conversation_from_the_inquiry(shop: Shop) -> None:
    inquiry = await shop.inquiry()
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    assert conversation.organization_id == shop.org_id and conversation.inquiry_id == inquiry.id
    assert (conversation.channel, conversation.status, conversation.priority) == (ChannelEnum.CHAT, ConversationStatusEnum.OPEN, ConversationPriorityEnum.NORMAL)
    assert (conversation.customer_name, conversation.customer_phone, conversation.subject) == ("Ahmed Dridi", "+21655123456", "Hôtel · Sousse")
    assert conversation.assigned_to_user_id is None and conversation.assigned_to_team_id is None and conversation.tags == []


async def test_the_second_call_returns_the_same_conversation(shop: Shop) -> None:
    inquiry = await shop.inquiry()
    first = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    second = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    assert second.id == first.id
    count = (await shop.db.execute(select(func.count()).select_from(InboxConversation).where(InboxConversation.organization_id == shop.org_id))).scalar_one()
    assert count == 1


async def test_the_inquiry_is_linked_to_its_conversation(shop: Shop) -> None:
    inquiry = await shop.inquiry()
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    await shop.db.refresh(inquiry)
    assert inquiry.inbox_conversation_id == conversation.id
    assert inquiry.conversation_id != conversation.id  # the AI chat thread is untouched, a different thing


async def test_a_flight_gets_its_own_subject(shop: Shop) -> None:
    conversation = await shop.conversation(inquiry_type=InquiryTypeEnum.FLIGHT, destination="Tunis → Paris")
    assert conversation.subject == "Vol · Tunis → Paris"


async def test_the_chat_so_far_is_copied_into_the_thread_in_order(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "Bonjour, un hôtel à Sousse"), (RoleEnum.ASSISTANT, "Pour quelles dates ?"), (RoleEnum.USER, "du 1 au 10 décembre"))
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry(chat)).id)
    messages = await thread(shop.db, conversation)
    assert [(m.sender_type, m.content) for m in messages if m.sender_type != SenderTypeEnum.SYSTEM] == [
        (SenderTypeEnum.CUSTOMER, "Bonjour, un hôtel à Sousse"), (SenderTypeEnum.AI, "Pour quelles dates ?"), (SenderTypeEnum.CUSTOMER, "du 1 au 10 décembre"),
    ]
    assert all(m.source_message_id is not None for m in messages if m.sender_type != SenderTypeEnum.SYSTEM)
    assert conversation.first_message_at is not None and conversation.last_message_at >= conversation.first_message_at


async def test_creating_the_conversation_writes_a_system_event_with_the_reference(shop: Shop) -> None:
    inquiry = await shop.inquiry()
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    events = [m for m in await thread(shop.db, conversation) if m.sender_type == SenderTypeEnum.SYSTEM]
    assert len(events) == 1 and str(inquiry.id)[:8].upper() in events[0].content and events[0].extra["event"] == "created"


async def test_an_inquiry_of_another_organization_is_not_found(shop: Shop) -> None:
    other = Shop(shop.db, await new_org(shop.db))
    foreign = await other.inquiry()
    with pytest.raises(NotFoundError):
        await svc.get_or_create_conversation(shop.db, shop.org_id, foreign.id)
    with pytest.raises(NotFoundError):
        await svc.get_or_create_conversation(shop.db, shop.org_id, uuid.uuid4())


async def test_an_unknown_channel_is_refused(shop: Shop) -> None:
    with pytest.raises(InvalidInputError):
        await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry()).id, "carrier-pigeon")


async def test_two_inquiries_of_one_chat_get_two_conversations_that_both_mirror_it(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "un vol et un hôtel"))
    a = await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry(chat)).id)
    b = await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry(chat, inquiry_type=InquiryTypeEnum.FLIGHT, destination="Tunis → Paris")).id)
    assert a.id != b.id
    shop.db.add(Message(conversation_id=chat.id, role=RoleEnum.USER, content="merci"))
    await shop.db.flush()
    assert await svc.mirror_chat(shop.db, chat.id) == 2  # once into each
    for conversation in (a, b):
        assert "merci" in texts(await thread(shop.db, conversation))


# ================================================================== mirroring the chat
async def test_a_new_chat_turn_is_added_once(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "bonjour"))
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry(chat)).id)
    shop.db.add(Message(conversation_id=chat.id, role=RoleEnum.ASSISTANT, content="Votre demande est enregistrée"))
    await shop.db.flush()
    assert await svc.mirror_chat(shop.db, chat.id) == 1
    assert await svc.mirror_chat(shop.db, chat.id) == 0  # nothing new: nothing added
    assert texts([m for m in await thread(shop.db, conversation) if m.sender_type == SenderTypeEnum.AI]) == ["Votre demande est enregistrée"]


async def test_a_chat_without_an_inbox_conversation_mirrors_nothing(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "bonjour"))
    assert await svc.mirror_chat(shop.db, chat.id) == 0


async def test_a_resolved_conversation_reopens_when_the_customer_writes_again(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "bonjour"))
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry(chat)).id)
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)
    shop.db.add(Message(conversation_id=chat.id, role=RoleEnum.USER, content="une autre question"))
    await shop.db.flush()
    await svc.mirror_chat(shop.db, chat.id)
    assert conversation.status == ConversationStatusEnum.OPEN and conversation.resolved_at is None


async def test_a_reopened_conversation_goes_back_to_whoever_had_it(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "bonjour"))
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry(chat)).id)
    agent = await new_user(shop.db, shop.org_id)
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, agent.id)
    conversation.status = ConversationStatusEnum.PENDING
    shop.db.add(Message(conversation_id=chat.id, role=RoleEnum.USER, content="me revoici"))
    await shop.db.flush()
    await svc.mirror_chat(shop.db, chat.id)
    assert conversation.status == ConversationStatusEnum.ASSIGNED and conversation.assigned_to_user_id == agent.id


async def test_an_assistant_reply_alone_does_not_reopen_a_resolved_conversation(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "bonjour"))
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry(chat)).id)
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)
    shop.db.add(Message(conversation_id=chat.id, role=RoleEnum.ASSISTANT, content="de rien"))
    await shop.db.flush()
    await svc.mirror_chat(shop.db, chat.id)
    assert conversation.status == ConversationStatusEnum.RESOLVED


# ================================================================== messages
async def test_adding_a_message_moves_last_message_at(shop: Shop) -> None:
    conversation = await shop.conversation()
    before = conversation.last_message_at
    message = await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "Bonjour, je m'occupe de votre demande")
    assert conversation.last_message_at == message.created_at and conversation.last_message_at > before
    assert conversation.first_message_at <= before


async def test_the_first_message_sets_both_timestamps(shop: Shop) -> None:
    conversation = await shop.conversation()
    conversation.first_message_at = conversation.last_message_at = None
    message = await svc.add_message(shop.db, shop.org_id, conversation.id, "agent", "Allô")
    assert conversation.first_message_at == conversation.last_message_at == message.created_at


@pytest.mark.parametrize("content", ["", "   ", "\n\t"])
async def test_an_empty_message_is_refused(shop: Shop, content: str) -> None:
    with pytest.raises(InvalidInputError):
        await svc.add_message(shop.db, shop.org_id, (await shop.conversation()).id, SenderTypeEnum.AGENT, content)


async def test_a_message_has_a_size_limit(shop: Shop) -> None:
    conversation = await shop.conversation()
    await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "x" * svc.MAX_MESSAGE_CHARS)
    with pytest.raises(InvalidInputError):
        await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "x" * (svc.MAX_MESSAGE_CHARS + 1))


async def test_an_unknown_sender_is_refused(shop: Shop) -> None:
    with pytest.raises(InvalidInputError):
        await svc.add_message(shop.db, shop.org_id, (await shop.conversation()).id, "robot", "bonjour")


async def test_only_an_agent_writes_internal_notes(shop: Shop) -> None:
    conversation = await shop.conversation()
    note = await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "Client difficile, appeler avant 17h", is_internal=True)
    assert note.is_internal is True
    for sender in (SenderTypeEnum.CUSTOMER, SenderTypeEnum.AI):
        with pytest.raises(InvalidInputError):
            await svc.add_message(shop.db, shop.org_id, conversation.id, sender, "secret", is_internal=True)


async def test_a_message_of_another_organizations_conversation_is_not_found(shop: Shop) -> None:
    other = Shop(shop.db, await new_org(shop.db))
    foreign = await other.conversation()
    with pytest.raises(NotFoundError):
        await svc.add_message(shop.db, shop.org_id, foreign.id, SenderTypeEnum.AGENT, "intrusion")


async def test_internal_notes_and_events_never_pass_the_customer_filter(shop: Shop) -> None:
    conversation = await shop.conversation()
    await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.CUSTOMER, "Bonjour")
    await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "Réponse visible")
    await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "NOTE: ne pas dire", is_internal=True)
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)  # a system event
    everything = await svc.list_messages(shop.db, shop.org_id, conversation.id)
    visible = await svc.list_messages(shop.db, shop.org_id, conversation.id, customer_facing=True)
    assert "NOTE: ne pas dire" in texts(everything) and any(m.sender_type == SenderTypeEnum.SYSTEM for m in everything)
    assert texts(visible) == ["Bonjour", "Réponse visible"]
    assert svc.customer_visible(everything) == visible


async def test_an_internal_note_never_reaches_the_ai_chat_history(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "bonjour"))
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry(chat)).id)
    await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "NOTE INTERNE", is_internal=True)
    await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "Message à l'agent")
    chat_texts = (await shop.db.execute(select(Message.content).where(Message.conversation_id == chat.id))).scalars().all()
    assert list(chat_texts) == ["bonjour"]  # the chat store, which the assistant and the customer's history read, is not touched


# ================================================================== assignment
async def test_assigning_a_user_and_a_team_sets_both_and_says_so(shop: Shop) -> None:
    conversation = await shop.conversation()
    agent = await new_user(shop.db, shop.org_id, name="Sarra Ben Salah")
    team = Team(organization_id=shop.org_id, name="Réservations")
    shop.db.add(team)
    await shop.db.flush()
    await svc.assign_conversation(shop.db, shop.org_id, conversation.id, agent.id, team.id)
    assert (conversation.assigned_to_user_id, conversation.assigned_to_team_id, conversation.status) == (agent.id, team.id, ConversationStatusEnum.ASSIGNED)
    last = (await thread(shop.db, conversation))[-1]
    assert last.sender_type == SenderTypeEnum.SYSTEM and "Sarra Ben Salah" in last.content and "Réservations" in last.content and last.content.startswith("Assigned to")


async def test_assigning_only_a_user_or_only_a_team(shop: Shop) -> None:
    agent = await new_user(shop.db, shop.org_id, name="Karim")
    team = Team(organization_id=shop.org_id, name="Vols")
    shop.db.add(team)
    await shop.db.flush()
    one, two = await shop.conversation(), await shop.conversation()
    await svc.assign_conversation(shop.db, shop.org_id, one.id, user_id=agent.id)
    await svc.assign_conversation(shop.db, shop.org_id, two.id, team_id=team.id)
    assert (one.assigned_to_user_id, one.assigned_to_team_id) == (agent.id, None) and (two.assigned_to_user_id, two.assigned_to_team_id) == (None, team.id)


async def test_assigning_nobody_is_refused(shop: Shop) -> None:
    with pytest.raises(InvalidInputError):
        await svc.assign_conversation(shop.db, shop.org_id, (await shop.conversation()).id)


async def test_assigning_a_stranger_or_a_foreign_or_inactive_team_is_refused(shop: Shop) -> None:
    conversation = await shop.conversation()
    other_org = await new_org(shop.db)
    stranger = await new_user(shop.db, other_org)
    ex_member = await new_user(shop.db, shop.org_id, active=False)
    foreign_team = Team(organization_id=other_org, name="Autre")
    inactive_team = Team(organization_id=shop.org_id, name="Fermée", is_active=False)
    shop.db.add_all([foreign_team, inactive_team])
    await shop.db.flush()
    for kwargs in ({"user_id": stranger.id}, {"user_id": ex_member.id}, {"team_id": foreign_team.id}, {"team_id": inactive_team.id}, {"team_id": uuid.uuid4()}):
        with pytest.raises(InvalidInputError):
            await svc.assign_conversation(shop.db, shop.org_id, conversation.id, **kwargs)
    assert conversation.assigned_to_user_id is None and conversation.status == ConversationStatusEnum.OPEN


async def test_a_resolved_conversation_cannot_be_assigned(shop: Shop) -> None:
    conversation = await shop.conversation()
    agent = await new_user(shop.db, shop.org_id)
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, agent.id)
    with pytest.raises(ConflictError):
        await svc.assign_conversation(shop.db, shop.org_id, conversation.id, agent.id)


async def test_assigning_another_organizations_conversation_is_not_found(shop: Shop) -> None:
    other = Shop(shop.db, await new_org(shop.db))
    foreign = await other.conversation()
    agent = await new_user(shop.db, shop.org_id)
    with pytest.raises(NotFoundError):
        await svc.assign_conversation(shop.db, shop.org_id, foreign.id, agent.id)


# ================================================================== resolve and takeover
async def test_resolving_sets_the_time_and_writes_who(shop: Shop) -> None:
    conversation = await shop.conversation()
    agent = await new_user(shop.db, shop.org_id, name="Sarra")
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, agent.id)
    assert conversation.status == ConversationStatusEnum.RESOLVED and conversation.resolved_at is not None
    last = (await thread(shop.db, conversation))[-1]
    assert last.sender_type == SenderTypeEnum.SYSTEM and last.content == "Resolved by Sarra"


async def test_resolving_twice_is_a_conflict(shop: Shop) -> None:
    conversation = await shop.conversation()
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)
    with pytest.raises(ConflictError):
        await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)


async def test_takeover_assigns_the_agent_and_marks_the_inquiry_handled(shop: Shop) -> None:
    inquiry = await shop.inquiry()
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    agent = await new_user(shop.db, shop.org_id, name="Mariem Trabelsi")
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, agent.id)
    await shop.db.refresh(inquiry)
    assert (conversation.assigned_to_user_id, conversation.status) == (agent.id, ConversationStatusEnum.ASSIGNED) and inquiry.status == InquiryStatusEnum.HANDLED
    events = [m.content for m in await thread(shop.db, conversation) if m.sender_type == SenderTypeEnum.SYSTEM]
    assert events[-2:] == ["Human agent Mariem Trabelsi has taken over this conversation.", svc.AI_PAUSED_EVENT]


async def test_takeover_of_an_approved_inquiry_marks_it_handled(shop: Shop) -> None:
    inquiry = await shop.inquiry(status=InquiryStatusEnum.APPROVED)
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, (await new_user(shop.db, shop.org_id)).id)
    await shop.db.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.HANDLED


async def test_takeover_cancels_a_workflow_that_was_waiting_for_an_approval(shop: Shop) -> None:
    from app.database.models import WorkflowDefinition

    shop.db.add(WorkflowDefinition(organization_id=shop.org_id, name="VIP", trigger_type="inquiry_created", version=1, definition=GRAPH_VIP, status="active"))
    inquiry = await shop.inquiry()
    await shop.db.commit()
    execution = await workflow_engine.trigger_workflow(shop.db, shop.org_id, "inquiry_created", {"inquiry_id": str(inquiry.id), "customer_tier": "regular"}, f"k-{inquiry.id}", inquiry.id)
    await shop.db.commit()
    assert execution is not None
    await workflow_engine._execute_from_node(shop.db, execution, "start")
    await shop.db.refresh(execution)
    assert execution.status == "waiting_human"
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, (await new_user(shop.db, shop.org_id)).id)
    await shop.db.refresh(execution)
    await shop.db.refresh(inquiry)
    assert execution.status == "cancelled" and "human" in (execution.error_message or "") and inquiry.status == InquiryStatusEnum.HANDLED


async def test_takeover_leaves_a_closed_inquiry_closed(shop: Shop) -> None:
    inquiry = await shop.inquiry(status=InquiryStatusEnum.CLOSED)
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, (await new_user(shop.db, shop.org_id)).id)
    await shop.db.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.CLOSED


async def test_takeover_without_an_inquiry_still_assigns(shop: Shop) -> None:
    conversation = InboxConversation(organization_id=shop.org_id, customer_name="Walk-in")
    shop.db.add(conversation)
    await shop.db.flush()
    agent = await new_user(shop.db, shop.org_id)
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, agent.id)
    assert conversation.assigned_to_user_id == agent.id


async def test_takeover_by_a_stranger_or_of_a_resolved_conversation_is_refused(shop: Shop) -> None:
    conversation = await shop.conversation()
    stranger = await new_user(shop.db, await new_org(shop.db))
    with pytest.raises(InvalidInputError):
        await svc.human_takeover(shop.db, shop.org_id, conversation.id, stranger.id)
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)
    with pytest.raises(ConflictError):
        await svc.human_takeover(shop.db, shop.org_id, conversation.id, (await new_user(shop.db, shop.org_id)).id)


async def test_a_second_agent_can_take_over_from_the_first(shop: Shop) -> None:
    conversation = await shop.conversation()
    first, second = await new_user(shop.db, shop.org_id, name="A"), await new_user(shop.db, shop.org_id, name="B")
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, first.id)
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, second.id)
    assert conversation.assigned_to_user_id == second.id


# ================================================================== listing
async def test_the_list_shows_open_conversations_by_default(shop: Shop) -> None:
    opened, assigned, resolved = await shop.conversation(), await shop.conversation(), await shop.conversation()
    await svc.human_takeover(shop.db, shop.org_id, assigned.id, (await new_user(shop.db, shop.org_id)).id)
    await svc.resolve_conversation(shop.db, shop.org_id, resolved.id, None)
    page = await svc.list_conversations(shop.db, shop.org_id)
    assert [c.id for c in page.items] == [opened.id] and page.total == 1


async def test_the_list_filters_by_status(shop: Shop) -> None:
    opened, assigned, resolved = await shop.conversation(), await shop.conversation(), await shop.conversation()
    await svc.human_takeover(shop.db, shop.org_id, assigned.id, (await new_user(shop.db, shop.org_id)).id)
    await svc.resolve_conversation(shop.db, shop.org_id, resolved.id, None)
    by = lambda s: svc.list_conversations(shop.db, shop.org_id, ConversationFilters(status=s))  # noqa: E731
    assert [c.id for c in (await by("assigned")).items] == [assigned.id] and [c.id for c in (await by("resolved")).items] == [resolved.id]
    assert {c.id for c in (await by("all")).items} == {opened.id, assigned.id, resolved.id} and (await by(None)).total == 3


async def test_the_list_filters_by_priority_assignee_team_and_channel(shop: Shop) -> None:
    urgent, normal = await shop.conversation(), await shop.conversation()
    await svc.set_priority(shop.db, shop.org_id, urgent.id, "urgent")
    agent = await new_user(shop.db, shop.org_id)
    team = Team(organization_id=shop.org_id, name="VIP")
    shop.db.add(team)
    await shop.db.flush()
    await svc.assign_conversation(shop.db, shop.org_id, normal.id, agent.id, team.id)
    normal.status = ConversationStatusEnum.OPEN  # keep both in the default list for this check
    normal.channel = ChannelEnum.WHATSAPP
    f = lambda **k: svc.list_conversations(shop.db, shop.org_id, ConversationFilters(status="all", **k))  # noqa: E731
    assert [c.id for c in (await f(priority="urgent")).items] == [urgent.id]
    assert [c.id for c in (await f(assigned_to_user_id=agent.id)).items] == [normal.id]
    assert [c.id for c in (await f(assigned_to_team_id=team.id)).items] == [normal.id]
    assert [c.id for c in (await f(channel="whatsapp")).items] == [normal.id]


async def test_the_list_searches_name_phone_and_subject(shop: Shop) -> None:
    a = await shop.conversation(customer_name="Ahmed Dridi", customer_phone="+21655123456", destination="Sousse")
    b = await shop.conversation(customer_name="Mariem Trabelsi", customer_phone="+21699000111", destination="Djerba")
    f = lambda q: svc.list_conversations(shop.db, shop.org_id, ConversationFilters(search=q))  # noqa: E731
    assert [c.id for c in (await f("ahmed")).items] == [a.id] and [c.id for c in (await f("TRABELSI")).items] == [b.id]
    assert [c.id for c in (await f("99000")).items] == [b.id] and [c.id for c in (await f("djerba")).items] == [b.id]
    assert (await f("nobody")).items == [] and (await f("   ")).total == 2


async def test_a_search_with_wildcard_characters_is_literal(shop: Shop) -> None:
    await shop.conversation(customer_name="Ahmed Dridi")
    for term in ("%", "_", "A%d", "\\"):
        assert (await svc.list_conversations(shop.db, shop.org_id, ConversationFilters(search=term))).total == 0


async def test_the_list_is_paged_with_a_total(shop: Shop) -> None:
    made = [await shop.conversation() for _ in range(5)]
    first = await svc.list_conversations(shop.db, shop.org_id, ConversationFilters(page=1, page_size=2))
    second = await svc.list_conversations(shop.db, shop.org_id, ConversationFilters(page=2, page_size=2))
    third = await svc.list_conversations(shop.db, shop.org_id, ConversationFilters(page=3, page_size=2))
    assert (first.total, len(first.items), len(second.items), len(third.items)) == (5, 2, 2, 1)
    assert {c.id for c in first.items + second.items + third.items} == {c.id for c in made}
    assert (first.page, first.page_size) == (1, 2)


async def test_the_page_size_is_capped_and_the_page_never_below_one(shop: Shop) -> None:
    await shop.conversation()
    page = await svc.list_conversations(shop.db, shop.org_id, ConversationFilters(page=0, page_size=10_000))
    assert (page.page, page.page_size) == (1, 100)


async def test_the_most_recently_active_conversation_comes_first_and_empty_ones_last(shop: Shop) -> None:
    old, new, silent = await shop.conversation(), await shop.conversation(), await shop.conversation()
    now = utcnow()
    old.last_message_at, new.last_message_at, silent.last_message_at = now - timedelta(days=2), now, None
    page = await svc.list_conversations(shop.db, shop.org_id)
    assert [c.id for c in page.items] == [new.id, old.id, silent.id]


async def test_the_list_never_shows_another_organizations_conversations(shop: Shop) -> None:
    mine = await shop.conversation()
    other = Shop(shop.db, await new_org(shop.db))
    theirs = await other.conversation()
    assert [c.id for c in (await svc.list_conversations(shop.db, shop.org_id, ConversationFilters(status="all"))).items] == [mine.id]
    assert [c.id for c in (await svc.list_conversations(shop.db, other.org_id, ConversationFilters(status="all"))).items] == [theirs.id]


@pytest.mark.parametrize("field", ["status", "priority", "channel"])
async def test_an_unknown_filter_value_is_refused(shop: Shop, field: str) -> None:
    with pytest.raises(InvalidInputError):
        await svc.list_conversations(shop.db, shop.org_id, ConversationFilters(**{field: "bogus"}))


async def test_the_preview_is_the_last_real_message(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "premier"), (RoleEnum.ASSISTANT, "dernier message"))
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, (await shop.inquiry(chat)).id)
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, None)  # a system event after it
    previews = await svc.previews(shop.db, [conversation.id])
    assert previews[conversation.id].content == "dernier message" and await svc.previews(shop.db, []) == {}


async def test_priority_and_tags(shop: Shop) -> None:
    conversation = await shop.conversation()
    await svc.set_priority(shop.db, shop.org_id, conversation.id, "high")
    assert conversation.priority == ConversationPriorityEnum.HIGH
    with pytest.raises(InvalidInputError):
        await svc.set_priority(shop.db, shop.org_id, conversation.id, "critical")
    await svc.set_tags(shop.db, shop.org_id, conversation.id, ["  VIP ", "vip", "Retour  client", "", "  "])
    assert conversation.tags == ["VIP", "Retour client"]  # trimmed, de-duplicated without regard to case, blanks dropped
    for bad in (["x" * (svc.MAX_TAG_CHARS + 1)], [f"t{i}" for i in range(svc.MAX_TAGS + 1)]):
        with pytest.raises(InvalidInputError):
            await svc.set_tags(shop.db, shop.org_id, conversation.id, bad)


# ================================================================== the customer timeline
async def test_the_timeline_finds_a_customer_by_phone_in_any_format(shop: Shop) -> None:
    a = await shop.conversation(customer_phone="+21655123456", destination="Sousse")
    await shop.conversation(customer_phone="+21699000111")
    for key in ("+21655123456", "55123456", "55 123 456", "+216 55 123 456"):
        entries = await svc.customer_timeline(shop.db, shop.org_id, key)
        assert [c.id for c, _, _ in entries] == [a.id], key


async def test_the_timeline_finds_a_customer_by_email_without_regard_to_case(shop: Shop) -> None:
    conversation = InboxConversation(organization_id=shop.org_id, customer_email="Sarra@Example.test")
    shop.db.add(conversation)
    await shop.db.flush()
    assert [c.id for c, _, _ in await svc.customer_timeline(shop.db, shop.org_id, "sarra@example.test")] == [conversation.id]


async def test_the_timeline_has_the_inquiry_and_the_message_count(shop: Shop) -> None:
    chat = await shop.chat((RoleEnum.USER, "bonjour"), (RoleEnum.ASSISTANT, "bonjour !"))
    inquiry = await shop.inquiry(chat)
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    ((found, found_inquiry, count),) = await svc.customer_timeline(shop.db, shop.org_id, "+21655123456")
    assert found.id == conversation.id and found_inquiry.id == inquiry.id and count == 2  # the system event is not counted


async def test_an_unknown_customer_has_an_empty_timeline(shop: Shop) -> None:
    await shop.conversation()
    for key in ("+21600000000", "nobody@example.test", "", "   "):
        assert await svc.customer_timeline(shop.db, shop.org_id, key) == []


async def test_the_timeline_never_crosses_organizations_and_is_newest_first(shop: Shop) -> None:
    older, newer = await shop.conversation(), await shop.conversation()
    older.last_message_at, newer.last_message_at = utcnow() - timedelta(days=1), utcnow()
    other = Shop(shop.db, await new_org(shop.db))
    await other.conversation()
    entries = await svc.customer_timeline(shop.db, shop.org_id, "+21655123456")
    assert [c.id for c, _, _ in entries] == [newer.id, older.id]


# ================================================================== teams
async def test_team_service_create_rename_and_name_must_be_unique(shop: Shop) -> None:
    team = await team_service.create_team(shop.db, shop.org_id, TeamCreate(name="  Réservations  ", color="#AABBCC"))
    assert (team.name, team.color, team.is_active) == ("Réservations", "#aabbcc", True)
    with pytest.raises(ConflictError):
        await team_service.create_team(shop.db, shop.org_id, TeamCreate(name="Réservations"))
    other = Shop(shop.db, await new_org(shop.db))
    await team_service.create_team(shop.db, other.org_id, TeamCreate(name="Réservations"))  # another organization may reuse it


async def test_team_service_members(shop: Shop) -> None:
    team = await team_service.create_team(shop.db, shop.org_id, TeamCreate(name="Vols"))
    agent = await new_user(shop.db, shop.org_id, name="Karim")
    await team_service.add_member(shop.db, shop.org_id, team.id, agent.id)
    with pytest.raises(ConflictError):
        await team_service.add_member(shop.db, shop.org_id, team.id, agent.id)
    with pytest.raises(InvalidInputError):
        await team_service.add_member(shop.db, shop.org_id, team.id, (await new_user(shop.db, await new_org(shop.db))).id)
    ((listed, members),) = await team_service.list_teams(shop.db, shop.org_id)
    assert listed.id == team.id and [m.id for m in members] == [agent.id]
    await team_service.remove_member(shop.db, shop.org_id, team.id, agent.id)
    with pytest.raises(NotFoundError):
        await team_service.remove_member(shop.db, shop.org_id, team.id, agent.id)


# ================================================================== tasks (service)
async def test_create_task_defaults_and_links(shop: Shop) -> None:
    conversation = await shop.conversation()
    agent = await new_user(shop.db, shop.org_id)
    task = await task_service.create_task(
        shop.db, shop.org_id, agent.id, TaskCreate(title="  Rappeler  le client ", assigned_to_user_id=agent.id, conversation_id=conversation.id, priority="high")
    )
    assert (task.title, task.status, task.priority.value, task.source) == ("Rappeler le client", TaskStatusEnum.OPEN, "high", "user")
    assert (task.created_by_user_id, task.assigned_to_user_id, task.conversation_id, task.completed_at) == (agent.id, agent.id, conversation.id, None)


async def test_create_task_refuses_foreign_assignee_conversation_and_inquiry(shop: Shop) -> None:
    other = Shop(shop.db, await new_org(shop.db))
    foreign_conversation = await other.conversation()
    foreign_user = await new_user(shop.db, other.org_id)
    me = await new_user(shop.db, shop.org_id)
    for data in (
        TaskCreate(title="x", assigned_to_user_id=foreign_user.id), TaskCreate(title="x", conversation_id=foreign_conversation.id),
        TaskCreate(title="x", inquiry_id=foreign_conversation.inquiry_id), TaskCreate(title="x", conversation_id=uuid.uuid4()),
    ):
        with pytest.raises(InvalidInputError):
            await task_service.create_task(shop.db, shop.org_id, me.id, data)


async def test_list_tasks_filters(shop: Shop) -> None:
    me, colleague = await new_user(shop.db, shop.org_id), await new_user(shop.db, shop.org_id)
    conversation = await shop.conversation()
    soon = await task_service.create_task(shop.db, shop.org_id, me.id, TaskCreate(title="soon", assigned_to_user_id=me.id, due_at=utcnow() + timedelta(hours=1)))
    later = await task_service.create_task(shop.db, shop.org_id, me.id, TaskCreate(title="later", assigned_to_user_id=colleague.id, due_at=utcnow() + timedelta(days=3), conversation_id=conversation.id))
    undated = await task_service.create_task(shop.db, shop.org_id, me.id, TaskCreate(title="undated"))
    await task_service.complete_task(shop.db, shop.org_id, undated.id, me.id)
    f = lambda **k: task_service.list_tasks(shop.db, shop.org_id, TaskFilters(**k))  # noqa: E731
    assert [t.id for t in (await f()).items] == [soon.id, later.id, undated.id]  # due soonest first, no due date last
    assert [t.id for t in (await f(status="done")).items] == [undated.id]
    assert [t.id for t in (await f(assigned_to_user_id=colleague.id)).items] == [later.id]
    assert [t.id for t in (await f(conversation_id=conversation.id)).items] == [later.id]
    assert [t.id for t in (await f(due_before=utcnow() + timedelta(days=1))).items] == [soon.id]
    with pytest.raises(InvalidInputError):
        await f(status="bogus")


async def test_list_tasks_is_paged_and_scoped_to_the_organization(shop: Shop) -> None:
    me = await new_user(shop.db, shop.org_id)
    for i in range(3):
        await task_service.create_task(shop.db, shop.org_id, me.id, TaskCreate(title=f"t{i}"))
    other = Shop(shop.db, await new_org(shop.db))
    await task_service.create_task(shop.db, other.org_id, (await new_user(shop.db, other.org_id)).id, TaskCreate(title="theirs"))
    page = await task_service.list_tasks(shop.db, shop.org_id, TaskFilters(page_size=2))
    assert (page.total, len(page.items)) == (3, 2) and "theirs" not in [t.title for t in page.items]


async def test_update_task_changes_only_what_is_sent(shop: Shop) -> None:
    me = await new_user(shop.db, shop.org_id)
    task = await task_service.create_task(shop.db, shop.org_id, me.id, TaskCreate(title="a", description="d", assigned_to_user_id=me.id, priority="low"))
    await task_service.update_task(shop.db, shop.org_id, task.id, TaskUpdate(title="b"))
    assert (task.title, task.description, task.assigned_to_user_id, task.priority.value) == ("b", "d", me.id, "low")
    await task_service.update_task(shop.db, shop.org_id, task.id, TaskUpdate(assigned_to_user_id=None, priority="high"))  # an explicit null clears
    assert (task.assigned_to_user_id, task.priority.value, task.title) == (None, "high", "b")


async def test_update_task_status_stamps_and_clears_completed_at(shop: Shop) -> None:
    me = await new_user(shop.db, shop.org_id)
    task = await task_service.create_task(shop.db, shop.org_id, me.id, TaskCreate(title="a"))
    await task_service.update_task(shop.db, shop.org_id, task.id, TaskUpdate(status="in_progress"))
    assert task.status == TaskStatusEnum.IN_PROGRESS and task.completed_at is None
    await task_service.update_task(shop.db, shop.org_id, task.id, TaskUpdate(status="done"))
    assert task.completed_at is not None
    await task_service.update_task(shop.db, shop.org_id, task.id, TaskUpdate(status="open"))
    assert task.status == TaskStatusEnum.OPEN and task.completed_at is None


async def test_complete_task_sets_completed_at(shop: Shop) -> None:
    me = await new_user(shop.db, shop.org_id)
    task = await task_service.create_task(shop.db, shop.org_id, me.id, TaskCreate(title="a"))
    await task_service.complete_task(shop.db, shop.org_id, task.id, me.id)
    assert task.status == TaskStatusEnum.DONE and task.completed_at is not None


async def test_a_task_done_or_cancelled_cannot_be_completed(shop: Shop) -> None:
    me = await new_user(shop.db, shop.org_id)
    done = await task_service.create_task(shop.db, shop.org_id, me.id, TaskCreate(title="a"))
    await task_service.complete_task(shop.db, shop.org_id, done.id, me.id)
    cancelled = await task_service.create_task(shop.db, shop.org_id, me.id, TaskCreate(title="b"))
    await task_service.update_task(shop.db, shop.org_id, cancelled.id, TaskUpdate(status="cancelled"))
    for task in (done, cancelled):
        with pytest.raises(ConflictError):
            await task_service.complete_task(shop.db, shop.org_id, task.id, me.id)


async def test_another_organizations_task_is_not_found(shop: Shop) -> None:
    other = Shop(shop.db, await new_org(shop.db))
    theirs = await task_service.create_task(shop.db, other.org_id, (await new_user(shop.db, other.org_id)).id, TaskCreate(title="theirs"))
    with pytest.raises(NotFoundError):
        await task_service.update_task(shop.db, shop.org_id, theirs.id, TaskUpdate(title="mine now"))
    with pytest.raises(NotFoundError):
        await task_service.complete_task(shop.db, shop.org_id, theirs.id)


@pytest.mark.parametrize("bad", [{"title": ""}, {"title": "   "}, {"title": "x" * 201}, {"priority": "urgent"}])
def test_a_bad_task_is_refused_by_the_schema(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        TaskCreate(**{"title": "ok", **bad})


# ================================================================== tasks made by a workflow (the outbox handler)
async def test_a_workflow_task_is_tied_to_its_inquiry_and_conversation(shop: Shop) -> None:
    from app.database.models import WorkflowDefinition

    shop.db.add(WorkflowDefinition(organization_id=shop.org_id, name="tasks", trigger_type="inquiry_created", version=1, definition=GRAPH_STUBS, status="active"))
    inquiry = await shop.inquiry()
    conversation = await svc.get_or_create_conversation(shop.db, shop.org_id, inquiry.id)
    agent = await new_user(shop.db, shop.org_id)
    await shop.db.commit()
    execution = await workflow_engine.trigger_workflow(shop.db, shop.org_id, "inquiry_created", {"inquiry_id": str(inquiry.id)}, f"k-{inquiry.id}", inquiry.id)
    assert execution is not None
    task = await task_service.create_task_from_workflow(
        shop.db, shop.org_id,
        {"execution_id": str(execution.id), "params": {"title": "Appeler  le client", "description": "avant midi", "priority": "high", "due_in_hours": 2, "assigned_to_user_id": str(agent.id)}},
    )
    assert (task.title, task.source, task.priority.value, task.assigned_to_user_id) == ("Appeler le client", "workflow", "high", agent.id)
    assert (task.inquiry_id, task.conversation_id, task.workflow_execution_id, task.created_by_user_id) == (inquiry.id, conversation.id, execution.id, None)
    assert task.due_at is not None and timedelta(hours=1, minutes=59) < task.due_at - utcnow() < timedelta(hours=2, minutes=1)


async def test_a_workflow_task_without_params_has_a_default_title_and_a_departed_assignee_is_dropped(shop: Shop) -> None:
    ex_member = await new_user(shop.db, shop.org_id, active=False)
    plain = await task_service.create_task_from_workflow(shop.db, shop.org_id, {"execution_id": str(uuid.uuid4())})
    assert plain.title == task_service.DEFAULT_WORKFLOW_TITLE and plain.workflow_execution_id is None and plain.source == "workflow"
    dropped = await task_service.create_task_from_workflow(shop.db, shop.org_id, {"params": {"title": "x", "assigned_to_user_id": str(ex_member.id)}})
    assert dropped.assigned_to_user_id is None


async def test_a_workflow_task_ignores_another_organizations_execution(shop: Shop) -> None:
    other = Shop(shop.db, await new_org(shop.db))
    from app.database.models import WorkflowDefinition

    other.db.add(WorkflowDefinition(organization_id=other.org_id, name="t", trigger_type="inquiry_created", version=1, definition=GRAPH_STUBS, status="active"))
    inquiry = await other.inquiry()
    await other.db.commit()
    foreign = await workflow_engine.trigger_workflow(other.db, other.org_id, "inquiry_created", {"inquiry_id": str(inquiry.id)}, f"k-{inquiry.id}", inquiry.id)
    task = await task_service.create_task_from_workflow(shop.db, shop.org_id, {"execution_id": str(foreign.id), "params": {"title": "x"}})  # type: ignore[union-attr]
    assert task.workflow_execution_id is None and task.inquiry_id is None


@pytest.mark.parametrize("payload", [{"params": {"priority": "urgent"}}, {"params": "not an object"}])
async def test_a_bad_workflow_task_payload_raises(shop: Shop, payload: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        await task_service.create_task_from_workflow(shop.db, shop.org_id, payload)
    with pytest.raises(ValueError):
        await task_service.create_task_from_workflow(shop.db, None, {})


async def test_the_outbox_processor_turns_a_task_event_into_a_task(shop: Shop) -> None:
    await shop.db.execute(__import__("sqlalchemy").text("UPDATE outbox_events SET status = 'delivered' WHERE status = 'pending'"))
    event = OutboxEvent(organization_id=shop.org_id, event_type="task_created", payload={"params": {"title": "Rappeler Ahmed"}}, process_after=utcnow() - timedelta(seconds=5))
    shop.db.add(event)
    await shop.db.commit()
    assert await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch() == 1
    await shop.db.refresh(event)
    created = (await shop.db.execute(select(Task).where(Task.organization_id == shop.org_id))).scalars().all()
    assert event.status == "delivered" and [t.title for t in created] == ["Rappeler Ahmed"]


async def test_a_task_event_that_fails_makes_no_task_and_is_retried(shop: Shop) -> None:
    await shop.db.execute(__import__("sqlalchemy").text("UPDATE outbox_events SET status = 'delivered' WHERE status = 'pending'"))
    event = OutboxEvent(organization_id=shop.org_id, event_type="task_created", payload={"params": {"priority": "urgent"}}, process_after=utcnow() - timedelta(seconds=5))
    shop.db.add(event)
    await shop.db.commit()
    await OutboxProcessor(factory_for(shop.db), poll_seconds=0.01).process_batch()
    await shop.db.refresh(event)
    assert event.status == "pending" and event.attempt_count == 1 and "priority" in (event.last_error or "")
    assert (await shop.db.execute(select(func.count()).select_from(Task).where(Task.organization_id == shop.org_id))).scalar_one() == 0


# ================================================================== routes
def base(org: str) -> str:
    return f"/api/v1/organizations/{org}"


async def add_member(db: AsyncSession, client: httpx.AsyncClient, org: Account, role: str) -> Account:
    member = await register(client)
    db.add(Membership(organization_id=uuid.UUID(org.org_id), user_id=uuid.UUID(member.user_id), role=role))
    await db.flush()
    return member


async def shop_of(db: AsyncSession, account: Account) -> Shop:
    return Shop(db, uuid.UUID(account.org_id))


# ----- teams
async def test_an_admin_creates_a_team_but_an_operator_cannot(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    admin, operator = await add_member(db_session, api, owner, "admin"), await add_member(db_session, api, owner, "operator")
    r = await api.post(f"{base(owner.org_id)}/teams", headers=admin.headers, json={"name": "Réservations", "description": "Hôtels", "color": "#112233"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["name"], body["color"], body["is_active"], body["members"]) == ("Réservations", "#112233", True, [])
    uuid.UUID(body["id"])  # a UUID, never a sequential number
    assert (await api.post(f"{base(owner.org_id)}/teams", headers=operator.headers, json={"name": "Vols"})).status_code == 403


async def test_a_team_name_must_be_unique_and_valid(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    url = f"{base(owner.org_id)}/teams"
    assert (await api.post(url, headers=owner.headers, json={"name": "Vols"})).status_code == 201
    assert (await api.post(url, headers=owner.headers, json={"name": "Vols"})).status_code == 409
    for body in ({"name": ""}, {"name": "x", "color": "red"}, {"name": "x", "color": "#12"}, {}):
        assert (await api.post(url, headers=owner.headers, json=body)).status_code == 422


async def test_an_admin_adds_and_removes_a_team_member(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    agent = await add_member(db_session, api, owner, "operator")
    team = (await api.post(f"{base(owner.org_id)}/teams", headers=owner.headers, json={"name": "Vols"})).json()
    added = await api.post(f"{base(owner.org_id)}/teams/{team['id']}/members", headers=owner.headers, json={"user_id": agent.user_id})
    assert added.status_code == 201, added.text
    assert [m["id"] for m in added.json()["members"]] == [agent.user_id] and "hashed_password" not in added.text
    assert (await api.post(f"{base(owner.org_id)}/teams/{team['id']}/members", headers=owner.headers, json={"user_id": agent.user_id})).status_code == 409
    removed = await api.delete(f"{base(owner.org_id)}/teams/{team['id']}/members/{agent.user_id}", headers=owner.headers)
    assert removed.status_code == 204 and removed.content == b""
    assert (await api.delete(f"{base(owner.org_id)}/teams/{team['id']}/members/{agent.user_id}", headers=owner.headers)).status_code == 404


async def test_an_operator_cannot_manage_team_members(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator = await add_member(db_session, api, owner, "operator")
    team = (await api.post(f"{base(owner.org_id)}/teams", headers=owner.headers, json={"name": "Vols"})).json()
    body = {"user_id": operator.user_id}
    assert (await api.post(f"{base(owner.org_id)}/teams/{team['id']}/members", headers=operator.headers, json=body)).status_code == 403
    assert (await api.delete(f"{base(owner.org_id)}/teams/{team['id']}/members/{operator.user_id}", headers=operator.headers)).status_code == 403
    assert (await api.patch(f"{base(owner.org_id)}/teams/{team['id']}", headers=operator.headers, json={"name": "X"})).status_code == 403


async def test_a_stranger_cannot_join_a_team(api: httpx.AsyncClient) -> None:
    a, b = await register(api), await register(api)
    team = (await api.post(f"{base(a.org_id)}/teams", headers=a.headers, json={"name": "Vols"})).json()
    r = await api.post(f"{base(a.org_id)}/teams/{team['id']}/members", headers=a.headers, json={"user_id": b.user_id})
    assert r.status_code == 422  # not a member of the organization


async def test_teams_are_listed_for_the_callers_organization_only(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, b = await register(api), await register(api)
    viewer = await add_member(db_session, api, a, "viewer")
    await api.post(f"{base(a.org_id)}/teams", headers=a.headers, json={"name": "A-team"})
    await api.post(f"{base(b.org_id)}/teams", headers=b.headers, json={"name": "B-team"})
    assert [t["name"] for t in (await api.get(f"{base(a.org_id)}/teams", headers=a.headers)).json()] == ["A-team"]
    assert [t["name"] for t in (await api.get(f"{base(b.org_id)}/teams", headers=b.headers)).json()] == ["B-team"]
    assert (await api.get(f"{base(a.org_id)}/teams", headers=b.headers)).status_code == 403  # B is not a member of A
    assert (await api.get(f"{base(a.org_id)}/teams", headers=viewer.headers)).status_code == 403  # a viewer reads nothing here


async def test_another_organizations_team_is_not_found(api: httpx.AsyncClient) -> None:
    a, b = await register(api), await register(api)
    team = (await api.post(f"{base(a.org_id)}/teams", headers=a.headers, json={"name": "Vols"})).json()
    assert (await api.patch(f"{base(b.org_id)}/teams/{team['id']}", headers=b.headers, json={"name": "Stolen"})).status_code == 404
    assert (await api.post(f"{base(b.org_id)}/teams/{team['id']}/members", headers=b.headers, json={"user_id": b.user_id})).status_code == 404


async def test_a_team_can_be_renamed_and_deactivated(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    team = (await api.post(f"{base(owner.org_id)}/teams", headers=owner.headers, json={"name": "Vols", "description": "x"})).json()
    r = await api.patch(f"{base(owner.org_id)}/teams/{team['id']}", headers=owner.headers, json={"name": "Vols & hôtels", "description": None, "is_active": False})
    assert r.status_code == 200 and (r.json()["name"], r.json()["description"], r.json()["is_active"]) == ("Vols & hôtels", None, False)
    assert (await api.get(f"{base(owner.org_id)}/teams", headers=owner.headers)).json() == []
    assert len((await api.get(f"{base(owner.org_id)}/teams", params={"include_inactive": True}, headers=owner.headers)).json()) == 1
    assert (await api.patch(f"{base(owner.org_id)}/teams/{team['id']}", headers=owner.headers, json={"surprise": 1})).status_code == 422


# ----- conversations
async def test_the_conversation_list_returns_open_conversations_only_by_default(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    shop = await shop_of(db_session, owner)
    opened, resolved = await shop.conversation(), await shop.conversation()
    await svc.resolve_conversation(db_session, shop.org_id, resolved.id, None)
    page = (await api.get(f"{base(owner.org_id)}/conversations", headers=owner.headers)).json()
    assert [c["id"] for c in page["items"]] == [str(opened.id)] and (page["total"], page["page"], page["page_size"]) == (1, 1, 25)
    assert [c["id"] for c in (await api.get(f"{base(owner.org_id)}/conversations", params={"status": "resolved"}, headers=owner.headers)).json()["items"]] == [str(resolved.id)]
    assert (await api.get(f"{base(owner.org_id)}/conversations", params={"status": "all"}, headers=owner.headers)).json()["total"] == 2


async def test_the_conversation_list_shows_names_and_a_preview(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    shop = await shop_of(db_session, owner)
    chat = await shop.chat((RoleEnum.USER, "Bonjour"), (RoleEnum.ASSISTANT, "Comment puis-je vous aider ?"))
    conversation = await svc.get_or_create_conversation(db_session, shop.org_id, (await shop.inquiry(chat)).id)
    await svc.human_takeover(db_session, shop.org_id, conversation.id, uuid.UUID(owner.user_id))
    (item,) = (await api.get(f"{base(owner.org_id)}/conversations", params={"status": "assigned"}, headers=owner.headers)).json()["items"]
    assert item["assigned_to_user_name"] == "Test User" and item["last_message"] == {"sender_type": "ai", "content": "Comment puis-je vous aider ?", "is_internal": False}
    assert item["customer_name"] == "Ahmed Dridi" and item["channel"] == "chat" and item["priority"] == "normal"


async def test_the_conversation_list_filters_search_and_pages_over_http(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    shop = await shop_of(db_session, owner)
    for i in range(3):
        await shop.conversation(customer_name=f"Client {i}")
    url = f"{base(owner.org_id)}/conversations"
    assert (await api.get(url, params={"search": "Client 1"}, headers=owner.headers)).json()["total"] == 1
    page = (await api.get(url, params={"page": 2, "page_size": 2}, headers=owner.headers)).json()
    assert (len(page["items"]), page["total"]) == (1, 3)
    for params in ({"page_size": 101}, {"page": 0}, {"status": "bogus"}, {"priority": "bogus"}):
        assert (await api.get(url, params=params, headers=owner.headers)).status_code == 422


async def test_the_conversation_detail_has_the_whole_thread_with_internal_notes(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    shop = await shop_of(db_session, owner)
    chat = await shop.chat((RoleEnum.USER, "Bonjour"), (RoleEnum.ASSISTANT, "Bonjour !"))
    conversation = await svc.get_or_create_conversation(db_session, shop.org_id, (await shop.inquiry(chat)).id)
    await svc.add_message(db_session, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "NOTE", sender_user_id=uuid.UUID(owner.user_id), is_internal=True)
    body = (await api.get(f"{base(owner.org_id)}/conversations/{conversation.id}", headers=owner.headers)).json()
    kinds = [(m["sender_type"], m["is_internal"]) for m in body["messages"]]
    assert kinds.count(("customer", False)) == 1 and kinds.count(("ai", False)) == 1 and kinds.count(("system", False)) == 1 and kinds[-1] == ("agent", True)
    note = next(m for m in body["messages"] if m["is_internal"])
    assert note["content"] == "NOTE" and note["sender_name"] == "Test User" and note["metadata"] == {}
    assert body["inquiry"]["customer_phone"] == "+21655123456" and body["inquiry"]["inquiry_type"] == "hotel"
    ConversationDetail.model_validate(body)


async def test_an_agent_posts_a_message_and_an_internal_note(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    shop = await shop_of(db_session, owner)
    conversation = await shop.conversation()
    url = f"{base(owner.org_id)}/conversations/{conversation.id}/messages"
    r = await api.post(url, headers=owner.headers, json={"content": "Bonjour, je m'occupe de votre demande."})
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["sender_type"], body["is_internal"], body["sender_user_id"], body["sender_name"]) == ("agent", False, owner.user_id, "Test User")
    note = await api.post(url, headers=owner.headers, json={"content": "Rappeler avant 17h", "is_internal": True})
    assert note.status_code == 201 and note.json()["is_internal"] is True
    stored = await thread(db_session, conversation)
    assert [(m.content, m.is_internal) for m in stored if m.sender_type == SenderTypeEnum.AGENT] == [("Bonjour, je m'occupe de votre demande.", False), ("Rappeler avant 17h", True)]
    await db_session.refresh(conversation)
    assert conversation.last_message_at == stored[-1].created_at


async def test_a_message_cannot_be_posted_as_someone_else(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    conversation = await (await shop_of(db_session, owner)).conversation()
    r = await api.post(f"{base(owner.org_id)}/conversations/{conversation.id}/messages", headers=owner.headers,
                       json={"content": "hi", "sender_type": "customer", "sender_user_id": str(uuid.uuid4())})
    assert r.status_code == 201 and r.json()["sender_type"] == "agent" and r.json()["sender_user_id"] == owner.user_id  # the extra fields are ignored


@pytest.mark.parametrize("body", [{"content": ""}, {"content": "x" * 10_001}, {}])
async def test_a_bad_message_is_refused(api: httpx.AsyncClient, db_session: AsyncSession, body: dict[str, Any]) -> None:
    owner = await register(api)
    conversation = await (await shop_of(db_session, owner)).conversation()
    assert (await api.post(f"{base(owner.org_id)}/conversations/{conversation.id}/messages", headers=owner.headers, json=body)).status_code == 422


async def test_an_operator_assigns_a_conversation(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator = await add_member(db_session, api, owner, "operator")
    shop = await shop_of(db_session, owner)
    conversation = await shop.conversation()
    team = (await api.post(f"{base(owner.org_id)}/teams", headers=owner.headers, json={"name": "Vols"})).json()
    r = await api.post(f"{base(owner.org_id)}/conversations/{conversation.id}/assign", headers=operator.headers, json={"user_id": operator.user_id, "team_id": team["id"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["status"], body["assigned_to_user_id"], body["assigned_to_user_name"], body["assigned_to_team_name"]) == ("assigned", operator.user_id, "Test User", "Vols")
    assert (await api.post(f"{base(owner.org_id)}/conversations/{conversation.id}/assign", headers=operator.headers, json={})).status_code == 422
    assert (await api.post(f"{base(owner.org_id)}/conversations/{conversation.id}/assign", headers=operator.headers, json={"user_id": str(uuid.uuid4())})).status_code == 422


async def test_takeover_assigns_the_caller_and_marks_the_inquiry_handled(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator = await add_member(db_session, api, owner, "operator")
    shop = await shop_of(db_session, owner)
    inquiry = await shop.inquiry()
    conversation = await svc.get_or_create_conversation(db_session, shop.org_id, inquiry.id)
    r = await api.post(f"{base(owner.org_id)}/conversations/{conversation.id}/takeover", headers=operator.headers)
    assert r.status_code == 200, r.text
    assert (r.json()["assigned_to_user_id"], r.json()["status"]) == (operator.user_id, "assigned")
    await db_session.refresh(inquiry)
    assert inquiry.status == InquiryStatusEnum.HANDLED


async def test_a_viewer_cannot_take_over_or_do_anything_in_the_inbox(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    viewer = await add_member(db_session, api, owner, "viewer")
    shop = await shop_of(db_session, owner)
    inquiry = await shop.inquiry()
    conversation = await svc.get_or_create_conversation(db_session, shop.org_id, inquiry.id)
    cid, root = conversation.id, base(owner.org_id)
    calls = [
        ("get", f"{root}/conversations", None), ("get", f"{root}/conversations/{cid}", None), ("post", f"{root}/conversations/{cid}/takeover", None),
        ("post", f"{root}/conversations/{cid}/resolve", None), ("post", f"{root}/conversations/{cid}/assign", {"user_id": viewer.user_id}),
        ("post", f"{root}/conversations/{cid}/messages", {"content": "x"}), ("patch", f"{root}/conversations/{cid}/priority", {"priority": "high"}),
        ("patch", f"{root}/conversations/{cid}/tags", {"tags": ["x"]}), ("get", f"{root}/assignees", None), ("get", f"{root}/customers/%2B21655123456/timeline", None),
    ]
    for method, url, body in calls:
        r = await getattr(api, method)(url, headers=viewer.headers, **({"json": body} if body is not None else {}))
        assert r.status_code == 403, (method, url, r.status_code)
    await db_session.refresh(inquiry)
    await db_session.refresh(conversation)
    assert inquiry.status == InquiryStatusEnum.PENDING_APPROVAL and conversation.assigned_to_user_id is None  # nothing happened


async def test_resolving_over_http(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    conversation = await (await shop_of(db_session, owner)).conversation()
    r = await api.post(f"{base(owner.org_id)}/conversations/{conversation.id}/resolve", headers=owner.headers)
    assert r.status_code == 200 and r.json()["status"] == "resolved" and r.json()["resolved_at"]
    assert (await api.post(f"{base(owner.org_id)}/conversations/{conversation.id}/resolve", headers=owner.headers)).status_code == 409


async def test_priority_and_tags_over_http(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    conversation = await (await shop_of(db_session, owner)).conversation()
    url = f"{base(owner.org_id)}/conversations/{conversation.id}"
    r = await api.patch(f"{url}/priority", headers=owner.headers, json={"priority": "urgent"})
    assert r.status_code == 200 and r.json()["priority"] == "urgent"
    assert (await api.patch(f"{url}/priority", headers=owner.headers, json={"priority": "meh"})).status_code == 422
    t = await api.patch(f"{url}/tags", headers=owner.headers, json={"tags": ["VIP", " vip ", "retour"]})
    assert t.status_code == 200 and t.json()["tags"] == ["VIP", "retour"]
    assert (await api.patch(f"{url}/tags", headers=owner.headers, json={"tags": ["x" * 41]})).status_code == 422
    assert (await api.patch(f"{url}/tags", headers=owner.headers, json={"tags": [f"t{i}" for i in range(21)]})).status_code == 422


async def test_another_organizations_conversation_is_never_reachable(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, b = await register(api), await register(api)
    conversation = await (await shop_of(db_session, a)).conversation()
    cid = conversation.id
    # B inside B's own organization: the id does not exist there (404, indistinguishable from an unknown id)
    mine = base(b.org_id)
    for method, path, body in (
        ("get", f"/conversations/{cid}", None), ("post", f"/conversations/{cid}/messages", {"content": "intrusion"}), ("post", f"/conversations/{cid}/assign", {"user_id": b.user_id}),
        ("post", f"/conversations/{cid}/takeover", None), ("post", f"/conversations/{cid}/resolve", None), ("patch", f"/conversations/{cid}/priority", {"priority": "high"}),
        ("patch", f"/conversations/{cid}/tags", {"tags": ["x"]}),
    ):
        r = await getattr(api, method)(mine + path, headers=b.headers, **({"json": body} if body is not None else {}))
        assert r.status_code == 404, (method, path, r.status_code)
    # B naming A's organization: not a member there
    assert (await api.get(f"{base(a.org_id)}/conversations/{cid}", headers=b.headers)).status_code == 403
    assert (await api.post(f"{base(a.org_id)}/conversations/{cid}/takeover", headers=b.headers)).status_code == 403
    assert (await api.get(f"{base(b.org_id)}/conversations", params={"status": "all"}, headers=b.headers)).json()["total"] == 0
    await db_session.refresh(conversation)
    assert conversation.assigned_to_user_id is None and conversation.status == ConversationStatusEnum.OPEN
    assert [m for m in await thread(db_session, conversation) if m.sender_type == SenderTypeEnum.AGENT] == []


async def test_the_inbox_routes_need_a_token(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    for method, path in (("get", "/conversations"), ("get", "/teams"), ("get", "/tasks"), ("get", "/assignees"), ("get", "/customers/x/timeline")):
        assert (await getattr(api, method)(base(owner.org_id) + path)).status_code == 401


async def test_the_assignees_are_the_active_members_with_no_secrets(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator = await add_member(db_session, api, owner, "operator")
    other = await register(api)
    r = await api.get(f"{base(owner.org_id)}/assignees", headers=operator.headers)
    assert r.status_code == 200
    ids = {a["id"] for a in r.json()}
    assert ids == {owner.user_id, operator.user_id} and other.user_id not in ids
    assert {a["role"] for a in r.json()} == {"owner", "operator"} and "password" not in r.text and "hashed" not in r.text


# ----- the customer timeline
async def test_the_timeline_route_returns_a_customers_conversations(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    shop = await shop_of(db_session, owner)
    chat = await shop.chat((RoleEnum.USER, "bonjour"))
    mine = await svc.get_or_create_conversation(db_session, shop.org_id, (await shop.inquiry(chat, customer_phone="+21655123456")).id)
    await shop.conversation(customer_phone="+21699000111")
    r = await api.get(f"{base(owner.org_id)}/customers/%2B21655123456/timeline", headers=owner.headers)
    assert r.status_code == 200, r.text
    (entry,) = r.json()
    assert entry["conversation"]["id"] == str(mine.id) and entry["message_count"] == 1 and entry["inquiry"]["destination"] == "Sousse"
    assert (await api.get(f"{base(owner.org_id)}/customers/55123456/timeline", headers=owner.headers)).json()[0]["conversation"]["id"] == str(mine.id)


async def test_the_timeline_route_finds_by_email(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    db_session.add(InboxConversation(organization_id=uuid.UUID(owner.org_id), customer_email="sarra@example.test", subject="Contact"))
    await db_session.flush()
    r = await api.get(f"{base(owner.org_id)}/customers/sarra@example.test/timeline", headers=owner.headers)
    assert r.status_code == 200 and [e["conversation"]["subject"] for e in r.json()] == ["Contact"]


async def test_the_timeline_of_an_unknown_phone_is_an_empty_list_not_a_404(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    r = await api.get(f"{base(owner.org_id)}/customers/%2B21600000000/timeline", headers=owner.headers)
    assert r.status_code == 200 and r.json() == []


async def test_the_timeline_never_shows_another_organizations_customer(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    a, b = await register(api), await register(api)
    await (await shop_of(db_session, a)).conversation(customer_phone="+21655123456")
    assert (await api.get(f"{base(b.org_id)}/customers/%2B21655123456/timeline", headers=b.headers)).json() == []
    assert (await api.get(f"{base(a.org_id)}/customers/%2B21655123456/timeline", headers=b.headers)).status_code == 403


# ----- tasks
async def test_tasks_over_http(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    operator = await add_member(db_session, api, owner, "operator")
    conversation = await (await shop_of(db_session, owner)).conversation()
    url = f"{base(owner.org_id)}/tasks"
    created = await api.post(url, headers=operator.headers, json={"title": "Rappeler Ahmed", "assigned_to_user_id": operator.user_id, "conversation_id": str(conversation.id), "priority": "high"})
    assert created.status_code == 201, created.text
    task = created.json()
    uuid.UUID(task["id"])
    assert (task["status"], task["priority"], task["assigned_to_user_name"], task["created_by_user_id"], task["source"]) == ("open", "high", "Test User", operator.user_id, "user")
    listed = (await api.get(url, headers=operator.headers)).json()
    assert [t["id"] for t in listed["items"]] == [task["id"]] and listed["total"] == 1
    patched = await api.patch(f"{url}/{task['id']}", headers=operator.headers, json={"status": "in_progress", "title": "Rappeler Ahmed Dridi"})
    assert patched.status_code == 200 and (patched.json()["status"], patched.json()["title"]) == ("in_progress", "Rappeler Ahmed Dridi")
    done = await api.post(f"{url}/{task['id']}/complete", headers=operator.headers)
    assert done.status_code == 200 and done.json()["status"] == "done" and done.json()["completed_at"]
    assert (await api.post(f"{url}/{task['id']}/complete", headers=operator.headers)).status_code == 409
    assert [t["id"] for t in (await api.get(url, params={"status": "done"}, headers=operator.headers)).json()["items"]] == [task["id"]]


async def test_a_bad_task_over_http(api: httpx.AsyncClient) -> None:
    owner = await register(api)
    url = f"{base(owner.org_id)}/tasks"
    for body in ({"title": ""}, {}, {"title": "x", "priority": "urgent"}, {"title": "x", "assigned_to_user_id": "not-a-uuid"}):
        assert (await api.post(url, headers=owner.headers, json=body)).status_code == 422
    assert (await api.post(url, headers=owner.headers, json={"title": "x", "assigned_to_user_id": str(uuid.uuid4())})).status_code == 422  # not a member
    assert (await api.get(url, params={"status": "bogus"}, headers=owner.headers)).status_code == 422
    assert (await api.get(url, params={"page_size": 500}, headers=owner.headers)).status_code == 422


async def test_a_viewer_cannot_use_tasks(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    viewer = await add_member(db_session, api, owner, "viewer")
    url = f"{base(owner.org_id)}/tasks"
    assert (await api.get(url, headers=viewer.headers)).status_code == 403
    assert (await api.post(url, headers=viewer.headers, json={"title": "x"})).status_code == 403


async def test_tasks_are_isolated_between_organizations(api: httpx.AsyncClient) -> None:
    a, b = await register(api), await register(api)
    task = (await api.post(f"{base(a.org_id)}/tasks", headers=a.headers, json={"title": "secret"})).json()
    assert (await api.get(f"{base(b.org_id)}/tasks", headers=b.headers)).json()["items"] == []
    assert (await api.patch(f"{base(b.org_id)}/tasks/{task['id']}", headers=b.headers, json={"title": "stolen"})).status_code == 404
    assert (await api.post(f"{base(b.org_id)}/tasks/{task['id']}/complete", headers=b.headers)).status_code == 404
    assert (await api.get(f"{base(a.org_id)}/tasks", headers=b.headers)).status_code == 403
    assert (await api.get(f"{base(a.org_id)}/tasks", headers=a.headers)).json()["items"][0]["title"] == "secret"


async def test_a_task_can_be_filtered_by_assignee_conversation_and_due_date(api: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(api)
    conversation = await (await shop_of(db_session, owner)).conversation()
    url = f"{base(owner.org_id)}/tasks"
    soon = (await api.post(url, headers=owner.headers, json={"title": "soon", "assigned_to_user_id": owner.user_id, "due_at": (utcnow() + timedelta(hours=2)).isoformat()})).json()
    linked = (await api.post(url, headers=owner.headers, json={"title": "linked", "conversation_id": str(conversation.id)})).json()
    assert [t["id"] for t in (await api.get(url, params={"assigned_to_user_id": owner.user_id}, headers=owner.headers)).json()["items"]] == [soon["id"]]
    assert [t["id"] for t in (await api.get(url, params={"conversation_id": str(conversation.id)}, headers=owner.headers)).json()["items"]] == [linked["id"]]
    assert [t["id"] for t in (await api.get(url, params={"due_before": (utcnow() + timedelta(days=1)).isoformat()}, headers=owner.headers)).json()["items"]] == [soon["id"]]


# ----- what responses never contain
def test_no_response_schema_exposes_a_secret_or_a_sequential_id() -> None:
    from app.schemas import inbox

    for model in (inbox.ConversationOut, inbox.ConversationDetail, inbox.MessageOut, inbox.TeamOut, inbox.UserBrief, inbox.Assignee, inbox.TaskOut, inbox.TimelineEntry):
        fields = set(model.model_fields)
        assert not fields & {"hashed_password", "password", "token", "api_key", "key_hash"}, model
        assert "id" not in fields or model.model_fields["id"].annotation is uuid.UUID, model


# ================================================================== the inbox end to end (real NLP, database, mock LLM)
def chat_orchestrator() -> AgentOrchestrator:
    from app.nlp.pipeline import get_nlp_pipeline

    tools = ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None, flight_provider=lambda: None, hotel_provider=lambda: None)
    return AgentOrchestrator(nlp=get_nlp_pipeline(), tool_registry=tools, llm=MockLLMProvider(), require_contact=False)


@needs_models
async def test_recording_an_inquiry_in_the_chat_opens_a_conversation_that_the_inbox_lists(shop: Shop) -> None:
    orch, session = chat_orchestrator(), f"p4-e2e-{uuid.uuid4()}"
    reply = await orch.process("je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", session, shop.db, org_id=shop.org_id)
    assert reply.inquiry_status == "pending_approval"
    page = await svc.list_conversations(shop.db, shop.org_id)
    assert page.total == 1
    conversation = page.items[0]
    assert conversation.subject == "Vol · Tunis → Paris" and conversation.status == ConversationStatusEnum.OPEN and conversation.inquiry_id is not None
    inquiry = await shop.db.get(Inquiry, conversation.inquiry_id)
    assert inquiry.inbox_conversation_id == conversation.id
    messages = await thread(shop.db, conversation)
    senders = [m.sender_type for m in messages]
    assert SenderTypeEnum.CUSTOMER in senders and SenderTypeEnum.AI in senders and SenderTypeEnum.SYSTEM in senders
    assert "je cherche un vol de Tunis" in texts(messages)[0] and messages[-1].content == reply.response_text  # the thread ends with the AI's answer


@needs_models
async def test_later_chat_turns_keep_filling_the_thread(shop: Shop) -> None:
    orch, session = chat_orchestrator(), f"p4-e2e-{uuid.uuid4()}"
    await orch.process("je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", session, shop.db, org_id=shop.org_id)
    (conversation,) = (await svc.list_conversations(shop.db, shop.org_id)).items
    before = len(await thread(shop.db, conversation))
    await orch.process("merci beaucoup", session, shop.db, org_id=shop.org_id)
    after = await thread(shop.db, conversation)
    assert len(after) == before + 2 and after[-2].content == "merci beaucoup" and after[-2].sender_type == SenderTypeEnum.CUSTOMER


@needs_models
async def test_takeover_then_resolve_follows_the_whole_story(shop: Shop) -> None:
    orch, session = chat_orchestrator(), f"p4-e2e-{uuid.uuid4()}"
    await orch.process("je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", session, shop.db, org_id=shop.org_id)
    (conversation,) = (await svc.list_conversations(shop.db, shop.org_id)).items
    agent = await new_user(shop.db, shop.org_id, name="Sarra")
    await svc.human_takeover(shop.db, shop.org_id, conversation.id, agent.id)
    inquiry = await shop.db.get(Inquiry, conversation.inquiry_id)
    assert inquiry.status == InquiryStatusEnum.HANDLED and conversation.assigned_to_user_id == agent.id
    assert (await svc.list_conversations(shop.db, shop.org_id)).total == 0  # no longer in the open list...
    assert (await svc.list_conversations(shop.db, shop.org_id, ConversationFilters(status="assigned"))).total == 1  # ...but in the assigned one
    await svc.add_message(shop.db, shop.org_id, conversation.id, SenderTypeEnum.AGENT, "Je m'en occupe", sender_user_id=agent.id)
    await svc.resolve_conversation(shop.db, shop.org_id, conversation.id, agent.id)
    assert conversation.status == ConversationStatusEnum.RESOLVED and conversation.resolved_at is not None
    assert [m.content for m in await thread(shop.db, conversation)][-1] == "Resolved by Sarra"


@needs_models
async def test_a_timeline_follows_a_customer_across_two_requests(shop: Shop) -> None:
    orch = chat_orchestrator()
    await orch.process("je cherche un vol de Tunis à Paris le 20 décembre 2030 pour 2 personnes", f"p4-a-{uuid.uuid4()}", shop.db, org_id=shop.org_id)
    await orch.process("je cherche un vol de Tunis à Rome le 22 décembre 2030 pour 2 personnes", f"p4-b-{uuid.uuid4()}", shop.db, org_id=shop.org_id)
    inquiries = (await shop.db.execute(select(Inquiry).where(Inquiry.org_id == shop.org_id))).scalars().all()
    for inquiry in inquiries:
        inquiry.customer_phone = "+21655123456"
    for conversation in (await svc.list_conversations(shop.db, shop.org_id)).items:
        conversation.customer_phone = "+21655123456"
    entries = await svc.customer_timeline(shop.db, shop.org_id, "55123456")
    assert len(entries) == 2 and {i.destination for _, i, _ in entries} == {"Tunis → Paris", "Tunis → Rome"}


async def test_the_inbox_hook_tolerates_a_test_double_and_a_failure(shop: Shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    await _open_inbox_conversation(object(), shop.org_id, object())  # not a session: nothing happens
    inquiry = await shop.inquiry()
    monkeypatch.setattr(svc, "get_or_create_conversation", AsyncMock(side_effect=RuntimeError("inbox down")))
    with caplog.at_level(logging.ERROR):
        await _open_inbox_conversation(shop.db, shop.org_id, inquiry)  # the inquiry stays: no exception
    assert "Could not open the inbox conversation" in caplog.text
    await shop.db.flush()
    assert (await shop.db.get(Inquiry, inquiry.id)) is not None


async def test_a_failing_mirror_never_breaks_the_chat_turn(shop: Shop, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(svc, "mirror_chat", AsyncMock(side_effect=RuntimeError("mirror down")))
    chat = await shop.chat((RoleEnum.USER, "bonjour"))
    with caplog.at_level(logging.ERROR):
        await AgentOrchestrator._mirror_to_inbox(shop.db, chat.id)  # no exception
    assert "Could not mirror the chat turn" in caplog.text
    await AgentOrchestrator._mirror_to_inbox(object(), chat.id)  # a double: nothing


async def test_the_registry_opens_a_conversation_for_a_recorded_inquiry(shop: Shop) -> None:
    chat = await shop.chat()
    tools = ToolRegistry(weather_provider=lambda: None, exchange_provider=lambda: None, flight_provider=lambda: None, hotel_provider=lambda: None)
    entities = EntityResult(origin="tunis", flight_destination="raw:Paris", destinations=["tunis", "raw:Paris"], travelers=2, phone="+21655123456")
    result = await tools.execute("flight_inquiry", entities, str(chat.id), shop.db, message="vol Tunis Paris", org_id=shop.org_id)
    assert result.success and result.data["status"] == "recorded"
    inquiry = await shop.db.get(Inquiry, uuid.UUID(result.data["inquiry_id"]))
    conversation = await shop.db.get(InboxConversation, inquiry.inbox_conversation_id)
    assert conversation.organization_id == shop.org_id and conversation.customer_phone == "+21655123456"
