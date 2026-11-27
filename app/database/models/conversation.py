"""Conversation model: one chat thread between a visitor and the assistant."""

from typing import TYPE_CHECKING

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.models.base import Base, OrgOwnedMixin, TimestampMixin, UUIDMixin

if TYPE_CHECKING:
    from app.database.models.inquiry import Inquiry
    from app.database.models.message import Message


class Conversation(OrgOwnedMixin, UUIDMixin, TimestampMixin, Base):
    """A chat thread, identified externally by a client-generated session_id."""

    __tablename__ = "conversations"

    session_id: Mapped[str] = mapped_column(String(128), index=True)
    language: Mapped[str] = mapped_column(String(16))  # fr | en | ar | tun_ar | tun_lat

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Message.created_at",
    )
    inquiries: Mapped[list["Inquiry"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Inquiry.created_at",
    )
