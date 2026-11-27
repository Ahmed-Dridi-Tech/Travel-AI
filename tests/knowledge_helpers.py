"""Helpers for the agent and knowledge tests: organizations, a deterministic embedder, generated PDF/DOCX files."""

import hashlib
import io
import math
import secrets
import uuid
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import KnowledgeChunk, Organization
from app.services.vector_store import tokenize


async def new_org(db: AsyncSession, name: str | None = None) -> uuid.UUID:
    org = Organization(name=name or f"Org {secrets.token_hex(3)}", slug=f"t-{secrets.token_hex(6)}")
    db.add(org)
    await db.flush()
    return org.id


class FakeEmbedder:
    """768-dimension unit vectors from hashed word stems: texts that share words are close, texts that share none are orthogonal.
    Deterministic, instant, no model download. Counts the texts it was given."""

    DIMENSIONS = 768

    def __init__(self) -> None:
        self.seen = 0

    def encode(self, texts: list[str]) -> list[list[float]]:
        self.seen += len(texts)
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        vector = [0.0] * self.DIMENSIONS
        for token in tokenize(text):
            vector[int(hashlib.md5(token.encode()).hexdigest(), 16) % self.DIMENSIONS] += 1.0
        norm = math.sqrt(sum(x * x for x in vector)) or 1.0
        return [x / norm for x in vector]


def same_session(db: AsyncSession):  # type: ignore[no-untyped-def]
    """A session factory for process_document that hands back the test's own (rolled back at the end) session."""

    @asynccontextmanager
    async def factory():  # type: ignore[no-untyped-def]
        yield db

    return factory


def make_pdf(pages: list[str]) -> bytes:
    """A small valid PDF with one line of text per page."""
    objects: list[bytes] = []
    page_ids = [3 + 2 * i for i in range(len(pages))]
    font_id = 3 + 2 * len(pages)
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(("<< /Type /Pages /Kids [" + " ".join(f"{i} 0 R" for i in page_ids) + f"] /Count {len(pages)} >>").encode())
    for number, text in enumerate(pages):
        safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1", "replace")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {page_ids[number] + 1} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")  # (BytesIO(initial) would leave the write position at 0 and overwrite the header)
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def make_docx(paragraphs: list[str]) -> bytes:
    import docx

    document = docx.Document()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


async def chunks_of(db: AsyncSession, doc_id: uuid.UUID) -> list[KnowledgeChunk]:
    from sqlalchemy import select

    stmt = select(KnowledgeChunk).where(KnowledgeChunk.document_id == doc_id).order_by(KnowledgeChunk.chunk_index)
    return list((await db.execute(stmt)).scalars().all())
