"""Usage metering: what each organization used this month (LLM tokens, API calls, WhatsApp messages, workflow runs).

record() writes one UsageEvent (the log) and adds to the month's UsageSummary (the total the dashboard and the plan limits read) in a
single savepoint. It never raises: metering must not be able to break a chat answer, a message delivery or a workflow run.
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import UsageEvent, UsageSummary
from app.database.models.base import utcnow

logger = logging.getLogger(__name__)


class UsageService:
    @staticmethod
    async def record(
        db: AsyncSession,
        organization_id: uuid.UUID,
        event_type: str,
        quantity: int = 1,
        model: str | None = None,
        conversation_id: uuid.UUID | None = None,
        agent_version_id: uuid.UUID | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Logs the event and adds `quantity` to the month's total for (organization, event_type): INSERT ... ON CONFLICT DO UPDATE, so two
        requests at once cannot lose a count. Done in a SAVEPOINT: if anything fails (a missing organization, a closed connection) only the
        metering is rolled back, the caller's transaction carries on, and the failure is logged, never raised. The caller's own commit makes
        the row durable. A quantity of 0 or less records nothing."""
        try:
            if quantity <= 0:
                return
            now = utcnow()
            async with db.begin_nested():
                db.add(
                    UsageEvent(
                        organization_id=organization_id, event_type=event_type, quantity=quantity, model=model, conversation_id=conversation_id,
                        agent_version_id=agent_version_id, extra=metadata, recorded_at=now,
                    )
                )
                stmt = pg_insert(UsageSummary).values(
                    id=uuid.uuid4(), organization_id=organization_id, period_year=now.year, period_month=now.month, event_type=event_type,
                    total_quantity=quantity, updated_at=now,
                )
                await db.execute(
                    stmt.on_conflict_do_update(
                        constraint="uq_usage_summaries_period_event",
                        set_={"total_quantity": UsageSummary.total_quantity + quantity, "updated_at": now},
                    )
                )
        except Exception:  # noqa: BLE001 - metering must never break the request it is measuring
            logger.warning("Could not record usage (%s x %s) for organization %s", event_type, quantity, organization_id, exc_info=True)

    @staticmethod
    async def get_monthly_summary(db: AsyncSession, organization_id: uuid.UUID, year: int, month: int) -> dict[str, int]:
        """{event_type: total} for the organization in that UTC month, from the pre-aggregated summaries (no scan of the event log)."""
        rows = (
            await db.execute(
                select(UsageSummary.event_type, UsageSummary.total_quantity).where(
                    UsageSummary.organization_id == organization_id, UsageSummary.period_year == year, UsageSummary.period_month == month
                )
            )
        ).all()
        return {event_type: int(total) for event_type, total in rows}

    @staticmethod
    async def get_current_month_summary(db: AsyncSession, organization_id: uuid.UUID) -> dict[str, int]:
        now = datetime.now(timezone.utc)
        return await UsageService.get_monthly_summary(db, organization_id, now.year, now.month)
