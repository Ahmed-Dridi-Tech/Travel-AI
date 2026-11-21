"""Inquiry queries."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Inquiry, InquiryStatusEnum
from app.database.repositories.base import BaseRepository


class InquiryRepository(BaseRepository[Inquiry]):
    """Data access for flight/hotel/package inquiries."""

    def __init__(self) -> None:
        super().__init__(Inquiry)

    async def list_by_conversation(self, db: AsyncSession, conversation_id: uuid.UUID) -> Sequence[Inquiry]:
        """Inquiries recorded in one conversation, oldest first."""
        result = await db.execute(
            select(Inquiry).where(Inquiry.conversation_id == conversation_id).order_by(Inquiry.created_at)
        )
        return list(result.scalars().all())

    async def list_by_status(
        self, db: AsyncSession, status: InquiryStatusEnum, limit: int = 100
    ) -> Sequence[Inquiry]:
        """Most recent inquiries with the given status."""
        result = await db.execute(
            select(Inquiry).where(Inquiry.status == status).order_by(Inquiry.created_at.desc()).limit(limit)
        )
        return list(result.scalars().all())

    async def list_filtered(
        self, db: AsyncSession, status: InquiryStatusEnum | None = None, limit: int = 20
    ) -> Sequence[Inquiry]:
        """Newest first, optionally restricted to one status."""
        stmt = select(Inquiry).order_by(Inquiry.created_at.desc()).limit(limit)
        if status is not None:
            stmt = stmt.where(Inquiry.status == status)
        return list((await db.execute(stmt)).scalars().all())

    async def get_for_update(self, db: AsyncSession, inquiry_id: uuid.UUID) -> Inquiry | None:
        """Row-locked fetch, so two agents deciding on the same inquiry cannot both succeed."""
        result = await db.execute(select(Inquiry).where(Inquiry.id == inquiry_id).with_for_update())
        return result.scalar_one_or_none()

    async def count_by_status(self, db: AsyncSession, status: InquiryStatusEnum) -> int:
        """Number of inquiries currently in `status`."""
        return int((await db.execute(select(func.count()).select_from(Inquiry).where(Inquiry.status == status))).scalar_one())
