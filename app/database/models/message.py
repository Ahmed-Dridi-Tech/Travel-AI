"""Message model: a single turn in a conversation."""

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import Float, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.models.base import Base, CreatedAtMixin, RoleEnum, UUIDMixin, pg_enum

if TYPE_CHECKING:
    from app.database.models.conversation import Conversation
    from app.database.models.feedback import Feedback


class Message(UUIDMixin, CreatedAtMixin, Base):
    """User or assistant message, with the NLP intent/confidence for user turns."""

    __tablename__ = "messages"

    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[RoleEnum] = mapped_column(pg_enum(RoleEnum, "message_role"))
    content: Mapped[str] = mapped_column(Text)
    intent: Mapped[str | None] = mapped_column(String(64), default=None)
    confidence: Mapped[float | None] = mapped_column(Float, default=None)

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")
    feedback: Mapped[list["Feedback"]] = relationship(
        back_populates="message", cascade="all, delete-orphan", passive_deletes=True
    )
