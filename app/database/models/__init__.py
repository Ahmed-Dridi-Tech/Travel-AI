"""Import every model so Base.metadata is fully populated (Alembic, tests)."""

from app.database.models.base import (
    Base,
    InquiryStatusEnum,
    InquiryTypeEnum,
    RoleEnum,
)
from app.database.models.conversation import Conversation
from app.database.models.destination import Destination
from app.database.models.feedback import Feedback
from app.database.models.inquiry import Inquiry
from app.database.models.message import Message

__all__ = [
    "Base",
    "Conversation",
    "Destination",
    "Feedback",
    "Inquiry",
    "InquiryStatusEnum",
    "InquiryTypeEnum",
    "Message",
    "RoleEnum",
]
