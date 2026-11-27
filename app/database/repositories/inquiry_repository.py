"""Inquiry queries. Every query is filtered by organization: an inquiry id from another organization is "not found".

`org_id` defaults to the demo organization only so that code which is not tenant-aware yet (seed scripts, older tests)
keeps working; every request path passes it explicitly."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import DEMO_ORG_ID
from app.database.models import Conversation, Inquiry, InquiryStatusEnum, InquiryTypeEnum
from app.database.repositories.base import BaseRepository


class InquiryRepository(BaseRepository[Inquiry]):
    """Data access for flight/hotel/package inquiries."""

    def __init__(self) -> None:
        super().__init__(Inquiry)

    async def get_in_org(self, db: AsyncSession, inquiry_id: uuid.UUID, org_id: uuid.UUID = DEMO_ORG_ID) -> Inquiry | None:
        """The inquiry, only when it belongs to this organization."""
        result = await db.execute(select(Inquiry).where(Inquiry.org_id == org_id, Inquiry.id == inquiry_id))
        return result.scalar_one_or_none()

    async def list_by_conversation(
        self, db: AsyncSession, conversation_id: uuid.UUID, org_id: uuid.UUID = DEMO_ORG_ID
    ) -> Sequence[Inquiry]:
        """Inquiries recorded in one conversation, oldest first."""
        result = await db.execute(
            select(Inquiry)
            .where(Inquiry.org_id == org_id, Inquiry.conversation_id == conversation_id)
            .order_by(Inquiry.created_at)
        )
        return list(result.scalars().all())

    async def list_by_status(
        self, db: AsyncSession, status: InquiryStatusEnum, limit: int = 100, org_id: uuid.UUID = DEMO_ORG_ID
    ) -> Sequence[Inquiry]:
        """Most recent inquiries with the given status."""
        result = await db.execute(
            select(Inquiry)
            .where(Inquiry.org_id == org_id, Inquiry.status == status)
            .order_by(Inquiry.created_at.desc())
            .limit(limit)
        )
        return list(result.scalars().all())

    async def list_filtered(
        self, db: AsyncSession, status: InquiryStatusEnum | None = None, limit: int = 20, org_id: uuid.UUID = DEMO_ORG_ID
    ) -> Sequence[Inquiry]:
        """Newest first, optionally restricted to one status."""
        stmt = select(Inquiry).where(Inquiry.org_id == org_id).order_by(Inquiry.created_at.desc()).limit(limit)
        if status is not None:
            stmt = stmt.where(Inquiry.status == status)
        return list((await db.execute(stmt)).scalars().all())

    async def get_for_update(
        self, db: AsyncSession, inquiry_id: uuid.UUID, org_id: uuid.UUID = DEMO_ORG_ID
    ) -> Inquiry | None:
        """Row-locked fetch, so two agents deciding on the same inquiry cannot both succeed."""
        result = await db.execute(
            select(Inquiry).where(Inquiry.org_id == org_id, Inquiry.id == inquiry_id).with_for_update()
        )
        return result.scalar_one_or_none()

    async def count_by_status(self, db: AsyncSession, status: InquiryStatusEnum, org_id: uuid.UUID = DEMO_ORG_ID) -> int:
        """Number of inquiries currently in `status`."""
        stmt = select(func.count()).select_from(Inquiry).where(Inquiry.org_id == org_id, Inquiry.status == status)
        return int((await db.execute(stmt)).scalar_one())

    async def find_pending_for_session(
        self, db: AsyncSession, conversation_id: uuid.UUID, kind: InquiryTypeEnum, org_id: uuid.UUID = DEMO_ORG_ID
    ) -> Inquiry | None:
        """The inquiry of this kind already waiting for a decision in the same chat session, if any.

        Matches on the session of the given conversation (not only the conversation itself): the session id is what the
        customer, the web app and the voice agent share. Used to make inquiry creation idempotent."""
        session_id = (
            select(Conversation.session_id)
            .where(Conversation.org_id == org_id, Conversation.id == conversation_id)
            .scalar_subquery()
        )
        stmt = (
            select(Inquiry)
            .join(Conversation, Conversation.id == Inquiry.conversation_id)
            .where(
                Inquiry.org_id == org_id,
                Conversation.org_id == org_id,
                Conversation.session_id == session_id,
                Inquiry.inquiry_type == kind,
                Inquiry.status == InquiryStatusEnum.PENDING_APPROVAL,
            )
            .order_by(Inquiry.created_at.desc())
            .limit(1)
        )
        return (await db.execute(stmt)).scalar_one_or_none()
