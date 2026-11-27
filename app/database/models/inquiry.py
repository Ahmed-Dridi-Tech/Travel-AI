"""Inquiry model: a lead (flight/hotel/package request) handed to the agency."""

import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.models.base import (
    Base,
    OrgOwnedMixin,
    InquiryStatusEnum,
    InquiryTypeEnum,
    TimestampMixin,
    UUIDMixin,
    pg_enum,
)

if TYPE_CHECKING:
    from app.database.models.conversation import Conversation


class Inquiry(OrgOwnedMixin, UUIDMixin, TimestampMixin, Base):
    """Structured request extracted from a conversation; no real booking is made."""

    __tablename__ = "inquiries"
    __table_args__ = (
        CheckConstraint("travelers IS NULL OR travelers > 0", name="travelers_positive"),
    )

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    inquiry_type: Mapped[InquiryTypeEnum] = mapped_column(pg_enum(InquiryTypeEnum, "inquiry_type"))
    destination: Mapped[str | None] = mapped_column(String(128), default=None)
    departure_date: Mapped[date | None] = mapped_column(Date, default=None)
    return_date: Mapped[date | None] = mapped_column(Date, default=None)
    travelers: Mapped[int | None] = mapped_column(default=None)
    budget: Mapped[str | None] = mapped_column(String(64), default=None)
    language: Mapped[str] = mapped_column(String(16))
    status: Mapped[InquiryStatusEnum] = mapped_column(
        pg_enum(InquiryStatusEnum, "inquiry_status"),
        default=InquiryStatusEnum.PENDING,
        server_default=text("'pending'"),
        index=True,
    )
    raw_message: Mapped[str] = mapped_column(Text)
    customer_phone: Mapped[str | None] = mapped_column(String(32), default=None)  # E.164, for the WhatsApp confirmation
    customer_name: Mapped[str | None] = mapped_column(String(128), default=None)  # full name, asked before the request is recorded
    callback_time: Mapped[str | None] = mapped_column(String(128), default=None)  # free text: "demain matin", "entre 10h et 12h"

    # Human-in-the-loop approval: what the agent collected, and who decided what.
    agent_summary: Mapped[str | None] = mapped_column(Text, default=None)
    agent_recommendation: Mapped[str | None] = mapped_column(String(255), default=None)  # e.g. "TU752 · 850 TND"
    approved_by: Mapped[str | None] = mapped_column(String(128), default=None)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    approval_notes: Mapped[str | None] = mapped_column(Text, default=None)

    # the workflow run that handles this inquiry (None: the inquiry predates workflows, or its organization has none)
    workflow_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("workflow_executions.id", ondelete="SET NULL", use_alter=True), index=True, default=None
    )

    # the inbox conversation an agent works this inquiry in (None until one is opened); `conversation_id` above is the AI chat thread
    inbox_conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("inbox_conversations.id", ondelete="SET NULL", use_alter=True), index=True, default=None
    )

    conversation: Mapped["Conversation"] = relationship(back_populates="inquiries")
