"""Knowledge chunk: a passage of a document with its embedding, the unit the agent retrieves.

The embedding column is `vector(768)` (pgvector) when the extension exists in the database, and a plain `REAL[]` when it does
not (the migration decides). It is never read or written through the ORM: see app/services/vector_store.py."""

import uuid
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, deferred, mapped_column
from sqlalchemy.types import UserDefinedType

from app.database.models.base import Base, CreatedAtMixin, UUIDMixin

EMBEDDING_DIMENSIONS = 768  # paraphrase-multilingual-mpnet-base-v2


class Embedding(UserDefinedType):  # type: ignore[type-arg]
    """Declares the column as vector(768) for the model. Values travel through raw SQL in vector_store, not through this type."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return f"vector({EMBEDDING_DIMENSIONS})"


class KnowledgeChunk(UUIDMixin, CreatedAtMixin, Base):
    __tablename__ = "knowledge_chunks"
    __table_args__ = (Index("ix_knowledge_chunks_knowledge_base_id", "knowledge_base_id"),)

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True)
    knowledge_base_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"))
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    content_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    embedding: Mapped[Any] = deferred(mapped_column(Embedding(), nullable=True))
    # "metadata" is reserved by SQLAlchemy's declarative base: the attribute is chunk_metadata, the column is "metadata"
    chunk_metadata: Mapped[dict[str, Any]] = mapped_column("metadata", JSONB, default=dict, server_default=text("'{}'::jsonb"))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))  # False after the document is deleted
