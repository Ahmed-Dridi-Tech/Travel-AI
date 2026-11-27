"""Outbox event: something that must happen after the transaction that wrote it commits (start a workflow, send a message).

Written in the same transaction as the change it follows, delivered later by app/workers/outbox_processor.py with retries."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, CreatedAtMixin, UUIDMixin, utcnow


class OutboxEvent(UUIDMixin, CreatedAtMixin, Base):
    __tablename__ = "outbox_events"
    __table_args__ = (Index("ix_outbox_events_status_process_after", "status", "process_after", postgresql_where=text("status = 'pending'")),)

    organization_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("organizations.id", ondelete="SET NULL"), default=None)
    event_type: Mapped[str] = mapped_column(String(64))  # e.g. workflow.start, whatsapp.send, notification.internal
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default=text("'pending'"))  # pending | delivered | failed
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    process_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=text("now()"))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)  # when the handler succeeded
