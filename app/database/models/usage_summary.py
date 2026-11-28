"""The month's total of one kind of usage for one organization: what the dashboard and the plan limits read (never the event log)."""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, UUIDMixin, utcnow


class UsageSummary(UUIDMixin, Base):
    """One row per (organization, year, month, event_type), kept up to date by UsageService.record() with a single upsert. Periods are
    UTC calendar months."""

    __tablename__ = "usage_summaries"
    __table_args__ = (UniqueConstraint("organization_id", "period_year", "period_month", "event_type", name="uq_usage_summaries_period_event"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    period_year: Mapped[int] = mapped_column(Integer)
    period_month: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(32))
    total_quantity: Mapped[int] = mapped_column(BigInteger, default=0, server_default=text("0"))  # tokens add up fast: not a 32-bit int
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, server_default=func.now())
