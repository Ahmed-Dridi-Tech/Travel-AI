"""Conversation queries. Every query is filtered by organization.

`org_id` defaults to the demo organization only so that code which is not tenant-aware yet (seed scripts, older tests)
keeps working; every request path passes it explicitly."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.constants import DEMO_ORG_ID
from app.database.models import Conversation, Message, RoleEnum
from app.database.repositories.base import BaseRepository


class ConversationRepository(BaseRepository[Conversation]):
    """Data access for conversations."""

    def __init__(self) -> None:
        super().__init__(Conversation)

    async def get_by_session_id(
        self, db: AsyncSession, session_id: str, org_id: uuid.UUID = DEMO_ORG_ID
    ) -> Conversation | None:
        """Return the most recent conversation of a client session in this organization, or None.
        The same session id in another organization is a different (invisible) conversation."""
        result = await db.execute(
            select(Conversation)
            .where(Conversation.org_id == org_id, Conversation.session_id == session_id)
            .order_by(Conversation.created_at.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def get_with_messages(
        self, db: AsyncSession, conversation_id: uuid.UUID, org_id: uuid.UUID = DEMO_ORG_ID
    ) -> Conversation | None:
        """Return the conversation with `messages` eager-loaded in chronological order."""
        result = await db.execute(
            select(Conversation)
            .where(Conversation.org_id == org_id, Conversation.id == conversation_id)
            .options(selectinload(Conversation.messages))
            .execution_options(populate_existing=True)
        )
        return result.scalar_one_or_none()

    async def create_with_first_message(
        self, db: AsyncSession, session_id: str, language: str, content: str, org_id: uuid.UUID = DEMO_ORG_ID
    ) -> Conversation:
        """Create a conversation and its first user message in the caller's transaction."""
        conversation = Conversation(org_id=org_id, session_id=session_id, language=language)
        conversation.messages.append(Message(role=RoleEnum.USER, content=content))
        db.add(conversation)
        await db.flush()
        return await self.get_with_messages(db, conversation.id, org_id) or conversation
