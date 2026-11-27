"""Feedback model: thumbs up/down on an assistant message."""

import uuid
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.models.base import Base, OrgOwnedMixin, CreatedAtMixin, UUIDMixin

if TYPE_CHECKING:
    from app.database.models.message import Message


class Feedback(OrgOwnedMixin, UUIDMixin, CreatedAtMixin, Base):
    """Rating of a message: 1 = thumbs up, -1 = thumbs down."""

    __tablename__ = "feedback"
    __table_args__ = (CheckConstraint("rating IN (1, -1)", name="rating_valid"),)

    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), index=True
    )
    rating: Mapped[int]

    message: Mapped["Message"] = relationship(back_populates="feedback")
