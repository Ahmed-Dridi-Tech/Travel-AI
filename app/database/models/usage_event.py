"""One thing an organization used: a batch of LLM tokens, an API call, a WhatsApp message, a workflow run. The log; UsageSummary is its total."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.models.base import Base, UUIDMixin, utcnow

USAGE_EVENT_TYPES = ("llm_tokens_input", "llm_tokens_output", "api_call", "whatsapp_message", "workflow_execution")


class UsageEvent(UUIDMixin, Base):
    """event_type: llm_tokens_input | llm_tokens_output | api_call | whatsapp_message | workflow_execution. `quantity` is a token count, or 1
    for a discrete event. Written by UsageService.record(), never by a request handler directly."""

    __tablename__ = "usage_events"
    __table_args__ = (
        Index("ix_usage_events_organization_id_recorded_at", "organization_id", "recorded_at"),
        Index("ix_usage_events_organization_id_event_type_recorded_at", "organization_id", "event_type", "recorded_at"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    event_type: Mapped[str] = mapped_column(String(32))
    quantity: Mapped[int] = mapped_column(Integer, default=1)
    model: Mapped[str | None] = mapped_column(String(64), default=None)
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"), default=None)
    agent_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_versions.id", ondelete="SET NULL"), default=None)
    extra: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSONB, default=None)  # {"intent": "flight", "tool": "hotel_search"}
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, server_default=func.now())
