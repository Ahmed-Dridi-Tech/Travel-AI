"""Turns an uploaded document into searchable chunks: read the file, cut it, embed the pieces, store them.

Runs in the API process after the upload response was sent (FastAPI background task). It never raises: whatever goes wrong
is recorded on the document (status "failed", error_message) so the dashboard can show it."""

import asyncio
import logging
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import KnowledgeChunk, KnowledgeDocument
from app.services import vector_store
from app.services.document_text import DocumentError, chunk_pages, extract_pages
from app.services.knowledge_service import _UNSET, document_path, upload_root

logger = logging.getLogger(__name__)

EMBED_BATCH = 32


def default_session_factory():  # type: ignore[no-untyped-def]
    from app.database.session import AsyncSessionLocal

    return AsyncSessionLocal()


async def process_document(
    doc_id: uuid.UUID,
    org_id: uuid.UUID,
    *,
    session_factory: Callable[[], Any] | None = None,
    root: Path | None = None,
    embedder: Any = _UNSET,
) -> None:
    """pending -> processing -> ready (chunk_count = N) or failed (error_message). `session_factory` gives a fresh
    AsyncSession context (the request's session is closed by now); `embedder` overrides the shared model (None = keywords only)."""
    factory = session_factory or default_session_factory
    try:
        async with factory() as db:
            await _run(db, doc_id, org_id, root or upload_root(), embedder)
    except Exception as exc:  # noqa: BLE001 - the contract is "never raises"
        logger.exception("Processing document %s failed", doc_id)
        await _mark_failed(factory, doc_id, org_id, exc)


def _message(exc: Exception) -> str:
    return (str(exc) if isinstance(exc, DocumentError) else f"Processing failed ({type(exc).__name__}: {exc})")[:500]


async def _mark_failed(factory: Callable[[], Any], doc_id: uuid.UUID, org_id: uuid.UUID, exc: Exception) -> None:
    try:
        async with factory() as db:
            document = await _load(db, doc_id, org_id)
            if document is not None:
                document.status, document.error_message = "failed", _message(exc)
                await db.commit()
    except Exception:  # noqa: BLE001 - nothing more can be done
        logger.exception("Could not record the failure of document %s", doc_id)


async def _load(db: AsyncSession, doc_id: uuid.UUID, org_id: uuid.UUID) -> KnowledgeDocument | None:
    stmt = select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id, KnowledgeDocument.organization_id == org_id)
    return (await db.execute(stmt)).scalar_one_or_none()


async def _run(db: AsyncSession, doc_id: uuid.UUID, org_id: uuid.UUID, root: Path, embedder: Any) -> None:
    document = await _load(db, doc_id, org_id)
    if document is None or document.status != "pending":
        return  # unknown, another organization's, already processed, or deleted meanwhile
    document.status, document.error_message = "processing", None
    await db.commit()

    try:
        path = document_path(root, document)
        pages = await asyncio.to_thread(extract_pages, path, document.file_type)  # blocking file and PDF work
        chunks = chunk_pages(pages, source=document.filename)
        if not chunks:
            raise DocumentError("No text could be extracted")

        await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc_id))  # a retry starts clean
        rows = [
            KnowledgeChunk(
                document_id=doc_id, knowledge_base_id=document.knowledge_base_id, organization_id=org_id, chunk_index=c.index,
                content=c.content, content_tokens=c.tokens, chunk_metadata=c.metadata,
            )
            for c in chunks
        ]
        db.add_all(rows)
        await db.flush()

        if embedder is _UNSET:
            from app.services.embeddings import get_embedder

            embedder = await asyncio.to_thread(get_embedder)  # loads the model on first use
        if embedder is None:
            logger.warning("Document %s indexed without embeddings (no embedding model): keyword search only", doc_id)
        else:
            vectors: list[tuple[uuid.UUID, list[float]]] = []
            for start in range(0, len(rows), EMBED_BATCH):
                batch = rows[start:start + EMBED_BATCH]
                encoded = await asyncio.to_thread(embedder.encode, [row.content for row in batch])
                vectors += [(row.id, vector) for row, vector in zip(batch, encoded)]
            await vector_store.store_embeddings(db, org_id, vectors)

        document.status, document.chunk_count, document.error_message = "ready", len(rows), None
        await db.commit()
    except Exception as exc:  # noqa: BLE001
        await db.rollback()
        document = await _load(db, doc_id, org_id)
        if document is not None:
            document.status, document.error_message = "failed", _message(exc)
            await db.commit()
        if not isinstance(exc, DocumentError):
            logger.exception("Processing document %s failed", doc_id)
