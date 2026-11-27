"""Knowledge bases and their documents: create, upload, look up, search, delete. Every method takes the organization and only
ever sees that organization's rows; an id from another organization is NotFoundError, as if it did not exist.

Processing an uploaded document (text extraction, chunking, embeddings) is app/workers/document_processor.py."""

import asyncio
import logging
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.database.models import KnowledgeBase, KnowledgeChunk, KnowledgeDocument
from app.services import vector_store
from app.services.document_text import ALLOWED_TYPES, DocumentError, safe_filename, validate_content
from app.services.embeddings import Embedder, get_embedder
from app.services.errors import InvalidInputError, NotFoundError

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
_UNSET: Any = object()

# What counts as "the passage answers the question". Cosine similarity of multilingual sentence embeddings, and the share of
# the question's (rarity-weighted) words found in the passage for keyword search. Used by the agent, not by search_knowledge.
SEMANTIC_MIN_SCORE = 0.35
KEYWORD_MIN_SCORE = 0.5


def upload_root() -> Path:
    configured = Path(get_settings().upload_dir)
    return configured if configured.is_absolute() else PROJECT_ROOT / configured


def document_path(root: Path, document: KnowledgeDocument) -> Path:
    """Where the raw file of a document is kept: <root>/<organization>/<document>/<file name>."""
    return root / str(document.organization_id) / str(document.id) / safe_filename(document.filename)


class KnowledgeService:
    """`embedder`: leave unset for the shared sentence-transformers model, or pass one (or None for keyword-only) explicitly."""

    def __init__(self, root: Path | None = None, embedder: Any = _UNSET) -> None:
        self._root = root
        self._embedder = embedder

    @property
    def root(self) -> Path:
        return self._root or upload_root()

    @property
    def embedder(self) -> Embedder | None:
        return get_embedder() if self._embedder is _UNSET else self._embedder

    # ------------------------------------------------------------------ knowledge bases
    async def create_knowledge_base(
        self, db: AsyncSession, org_id: uuid.UUID, name: str, description: str | None = None, created_by: uuid.UUID | None = None
    ) -> KnowledgeBase:
        name = name.strip()
        if not name:
            raise InvalidInputError("A knowledge base needs a name")
        kb = KnowledgeBase(organization_id=org_id, name=name[:100], description=(description or "").strip() or None, created_by=created_by)
        db.add(kb)
        await db.flush()
        await db.refresh(kb)
        return kb

    async def list_knowledge_bases(self, db: AsyncSession, org_id: uuid.UUID) -> list[KnowledgeBase]:
        stmt = select(KnowledgeBase).where(KnowledgeBase.organization_id == org_id, KnowledgeBase.status == "active")
        return list((await db.execute(stmt.order_by(KnowledgeBase.created_at))).scalars().all())

    async def get_knowledge_base(self, db: AsyncSession, kb_id: uuid.UUID, org_id: uuid.UUID) -> KnowledgeBase:
        kb = (
            await db.execute(select(KnowledgeBase).where(KnowledgeBase.id == kb_id, KnowledgeBase.organization_id == org_id))
        ).scalar_one_or_none()
        if kb is None:
            raise NotFoundError("Knowledge base not found")
        return kb

    # ------------------------------------------------------------------ documents
    async def upload_document(
        self,
        db: AsyncSession,
        kb_id: uuid.UUID,
        org_id: uuid.UUID,
        filename: str,
        content: bytes,
        file_type: str,
        created_by: uuid.UUID | None = None,
    ) -> KnowledgeDocument:
        """Keeps the raw file under <upload root>/<org>/<document>/ and records a document with status "pending".
        Processing is separate (the caller commits, then runs app.workers.document_processor.process_document)."""
        await self.get_knowledge_base(db, kb_id, org_id)
        file_type = file_type.lower()
        if file_type not in ALLOWED_TYPES:
            raise InvalidInputError(f"Unsupported file type '{file_type}' (allowed: {', '.join(ALLOWED_TYPES)})")
        try:
            validate_content(file_type, content)
        except DocumentError as exc:
            raise InvalidInputError(str(exc)) from exc
        document = KnowledgeDocument(
            knowledge_base_id=kb_id, organization_id=org_id, filename=safe_filename(filename), file_type=file_type,
            file_size_bytes=len(content), status="pending", created_by=created_by,
        )
        db.add(document)
        await db.flush()
        path = document_path(self.root, document)
        path.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(path.write_bytes, content)
        await db.refresh(document)
        return document

    async def list_documents(self, db: AsyncSession, kb_id: uuid.UUID, org_id: uuid.UUID) -> list[KnowledgeDocument]:
        await self.get_knowledge_base(db, kb_id, org_id)
        stmt = select(KnowledgeDocument).where(KnowledgeDocument.knowledge_base_id == kb_id, KnowledgeDocument.organization_id == org_id)
        return list((await db.execute(stmt.order_by(KnowledgeDocument.created_at.desc()))).scalars().all())

    async def get_document_status(
        self, db: AsyncSession, doc_id: uuid.UUID, org_id: uuid.UUID, kb_id: uuid.UUID | None = None
    ) -> KnowledgeDocument:
        stmt = select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id, KnowledgeDocument.organization_id == org_id)
        if kb_id is not None:
            stmt = stmt.where(KnowledgeDocument.knowledge_base_id == kb_id)
        document = (await db.execute(stmt)).scalar_one_or_none()
        if document is None:
            raise NotFoundError("Document not found")
        return document

    async def delete_document(self, db: AsyncSession, doc_id: uuid.UUID, org_id: uuid.UUID, kb_id: uuid.UUID | None = None) -> None:
        """Soft delete: the document turns "failed" (reason "Deleted") and its chunks stop being searched. The rows and the raw
        file stay, for the audit trail."""
        document = await self.get_document_status(db, doc_id, org_id, kb_id)
        document.status = "failed"
        document.error_message = "Deleted"
        await db.execute(
            update(KnowledgeChunk).where(KnowledgeChunk.document_id == doc_id, KnowledgeChunk.organization_id == org_id).values(is_active=False)
        )
        await db.flush()

    # ------------------------------------------------------------------ search
    async def search_knowledge(
        self, db: AsyncSession, kb_ids: Sequence[uuid.UUID], org_id: uuid.UUID, query: str, top_k: int = 5
    ) -> list[KnowledgeChunk]:
        """The best `top_k` active passages for `query`, best first, each with `.score` (0..1) and `.search_mode`
        ("semantic" or "keyword"). Only knowledge bases of `org_id` count: another organization's ids give an empty list."""
        if not kb_ids or not query.strip():
            return []
        own = (
            await db.execute(
                select(KnowledgeBase.id).where(
                    KnowledgeBase.organization_id == org_id, KnowledgeBase.status == "active", KnowledgeBase.id.in_(list(kb_ids))
                )
            )
        ).scalars().all()
        if not own:
            return []
        total, missing = (
            await db.execute(
                select(func.count(), func.count().filter(text("embedding IS NULL"))).select_from(KnowledgeChunk).where(
                    KnowledgeChunk.organization_id == org_id, KnowledgeChunk.is_active.is_(True), KnowledgeChunk.knowledge_base_id.in_(own)
                )
            )
        ).one()
        if not total:
            return []
        embedder = self.embedder
        ranked: list[tuple[uuid.UUID, float]] = []
        mode = "keyword"
        if embedder is not None and missing == 0:
            try:
                (vector,) = await asyncio.to_thread(embedder.encode, [query])
                ranked = await vector_store.semantic_search(db, org_id, own, vector, top_k)
                mode = "semantic"
            except Exception as exc:  # noqa: BLE001 - never lose an answer because the embedding step failed
                logger.warning("Semantic search failed (%s): using keyword search", type(exc).__name__)
        if mode == "keyword":
            ranked = await vector_store.keyword_search(db, org_id, own, query, top_k)
        if not ranked:
            return []
        rows = (
            await db.execute(
                select(KnowledgeChunk).where(KnowledgeChunk.id.in_([i for i, _ in ranked]), KnowledgeChunk.organization_id == org_id)
            )
        ).scalars().all()
        by_id = {chunk.id: chunk for chunk in rows}
        hits = []
        for chunk_id, score in ranked:
            chunk = by_id.get(chunk_id)
            if chunk is not None:
                chunk.score = score  # type: ignore[attr-defined]
                chunk.search_mode = mode  # type: ignore[attr-defined]
                hits.append(chunk)
        return hits

    @staticmethod
    def is_relevant(chunk: KnowledgeChunk) -> bool:
        """True when a search hit is good enough to answer from (the threshold depends on how it was found)."""
        threshold = SEMANTIC_MIN_SCORE if getattr(chunk, "search_mode", "keyword") == "semantic" else KEYWORD_MIN_SCORE
        return getattr(chunk, "score", 0.0) >= threshold


knowledge_service = KnowledgeService()
