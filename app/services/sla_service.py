"""SLA alerting: how long a conversation may wait, and which ones have waited too long.

`sla_due_at` is set from the priority when a conversation is created and whenever its priority changes; a conversation is overdue when that
moment has passed and nobody has resolved it. Nothing here notifies anyone: the dashboard shows the count.
"""

import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import ConversationStatusEnum, InboxConversation
from app.database.models.base import utcnow

# hours allowed per priority (the inbox's priorities are low / normal / high / urgent; "medium" is accepted as another name for normal)
SLA_HOURS: dict[str, int] = {"urgent": 1, "high": 2, "normal": 8, "medium": 8, "low": 24}
DEFAULT_SLA_HOURS = SLA_HOURS["normal"]
CLOSED_STATUSES = (ConversationStatusEnum.RESOLVED, ConversationStatusEnum.CLOSED)


def _priority_name(conversation: InboxConversation) -> str:
    priority = conversation.priority
    return getattr(priority, "value", priority)


class SLAService:
    @staticmethod
    async def set_sla(db: AsyncSession, conversation: InboxConversation) -> None:
        """sla_due_at = now + the hours of the conversation's priority. Called on creation and on a priority change (a new priority starts
        the clock again)."""
        hours = SLA_HOURS.get(_priority_name(conversation), DEFAULT_SLA_HOURS)
        conversation.sla_due_at = utcnow() + timedelta(hours=hours)

    @staticmethod
    def _overdue(organization_id: uuid.UUID):  # type: ignore[no-untyped-def]
        return (
            InboxConversation.organization_id == organization_id,
            InboxConversation.sla_due_at.is_not(None),
            InboxConversation.sla_due_at < utcnow(),
            InboxConversation.status.not_in(CLOSED_STATUSES),
        )

    @staticmethod
    async def get_overdue_count(db: AsyncSession, organization_id: uuid.UUID) -> int:
        """Open, assigned and pending conversations whose SLA has passed (resolved and closed ones never count)."""
        return int((await db.execute(select(func.count()).select_from(InboxConversation).where(*SLAService._overdue(organization_id)))).scalar_one())

    @staticmethod
    async def get_overdue_conversations(db: AsyncSession, organization_id: uuid.UUID, limit: int = 50) -> list[InboxConversation]:
        """The overdue conversations, the longest overdue first."""
        stmt = select(InboxConversation).where(*SLAService._overdue(organization_id)).order_by(InboxConversation.sla_due_at.asc()).limit(limit)
        return list((await db.execute(stmt)).scalars().all())
