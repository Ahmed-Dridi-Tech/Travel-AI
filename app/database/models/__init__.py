"""Import every model so Base.metadata is fully populated (Alembic, tests)."""

from app.database.models.agent import Agent
from app.database.models.agent_version import AgentVersion
from app.database.models.api_key import ApiKey
from app.database.models.audit_log import AuditLog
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
from app.database.models.knowledge_base import KnowledgeBase
from app.database.models.knowledge_chunk import KnowledgeChunk
from app.database.models.knowledge_document import KnowledgeDocument
from app.database.models.membership import Membership
from app.database.models.message import Message
from app.database.models.organization import Organization
from app.database.models.outbox_event import OutboxEvent
from app.database.models.user import User
from app.database.models.workflow_approval import WorkflowApproval
from app.database.models.workflow_definition import WorkflowDefinition
from app.database.models.workflow_execution import WorkflowExecution
from app.database.models.workflow_step import WorkflowStep

__all__ = [
    "Agent",
    "AgentVersion",
    "ApiKey",
    "AuditLog",
    "Base",
    "Conversation",
    "Destination",
    "Feedback",
    "Inquiry",
    "InquiryStatusEnum",
    "InquiryTypeEnum",
    "KnowledgeBase",
    "KnowledgeChunk",
    "KnowledgeDocument",
    "Membership",
    "Message",
    "Organization",
    "OutboxEvent",
    "RoleEnum",
    "User",
    "WorkflowApproval",
    "WorkflowDefinition",
    "WorkflowExecution",
    "WorkflowStep",
]
