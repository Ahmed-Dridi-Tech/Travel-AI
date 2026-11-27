"""Knowledge bases and their documents. Under /organizations/{org_id}: the caller must be an active member (403 otherwise).
Reading is open to every role; creating a knowledge base and uploading needs operator or above; deleting a document needs admin or owner.
An id that belongs to another organization is a 404.

An upload answers as soon as the file is stored (status "pending"); reading, chunking and embedding it happens afterwards in the
same process (a FastAPI background task) and moves the document to "ready" or "failed"."""

import uuid
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Request, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.agents import admin_up, http_error, operator_up
from app.core.dependencies import get_current_org_member
from app.database.models import Membership
from app.database.session import get_db
from app.schemas.agents import DocumentOut, KnowledgeBaseCreate, KnowledgeBaseOut
from app.services import audit_service
from app.services.document_text import ALLOWED_TYPES, MAX_UPLOAD_BYTES, file_type_of
from app.services.errors import InvalidInputError, NotFoundError
from app.services.knowledge_service import KnowledgeService, knowledge_service
from app.workers.document_processor import process_document

router = APIRouter(prefix="/organizations/{org_id}/knowledge-bases", tags=["knowledge"])


def get_knowledge_service() -> KnowledgeService:
    """The shared knowledge service (overridable in tests)."""
    return knowledge_service


def get_document_processor() -> Callable[[uuid.UUID, uuid.UUID], Awaitable[None]]:
    """What runs after an upload: reads, chunks and embeds the document (overridable in tests)."""
    return process_document


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.post("", response_model=KnowledgeBaseOut, status_code=status.HTTP_201_CREATED)
async def create_knowledge_base(
    body: KnowledgeBaseCreate, request: Request, member: Membership = Depends(operator_up), db: AsyncSession = Depends(get_db),
    service: KnowledgeService = Depends(get_knowledge_service),
) -> KnowledgeBaseOut:
    try:
        kb = await service.create_knowledge_base(db, member.organization_id, body.name, body.description, member.user_id)
    except InvalidInputError as exc:
        raise http_error(exc) from exc
    await audit_service.record(
        db, "knowledge_base.created", organization_id=member.organization_id, user_id=member.user_id, resource_type="knowledge_base",
        resource_id=kb.id, payload={"name": kb.name}, ip_address=_ip(request),
    )
    return KnowledgeBaseOut.model_validate(kb)


@router.get("", response_model=list[KnowledgeBaseOut])
async def list_knowledge_bases(
    member: Membership = Depends(get_current_org_member), db: AsyncSession = Depends(get_db),
    service: KnowledgeService = Depends(get_knowledge_service),
) -> list[KnowledgeBaseOut]:
    return [KnowledgeBaseOut.model_validate(k) for k in await service.list_knowledge_bases(db, member.organization_id)]


@router.post("/{kb_id}/documents", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
async def upload_document(
    kb_id: uuid.UUID,
    request: Request,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    member: Membership = Depends(operator_up),
    db: AsyncSession = Depends(get_db),
    service: KnowledgeService = Depends(get_knowledge_service),
    processor: Callable[[uuid.UUID, uuid.UUID], Awaitable[None]] = Depends(get_document_processor),
) -> DocumentOut:
    """A PDF, Markdown, plain-text or Word file of at most 10 MB. Returns the document with status "pending"."""
    filename = file.filename or ""
    file_type = file_type_of(filename)
    if file_type is None:
        raise HTTPException(422, f"Unsupported file type (allowed: {', '.join(ALLOWED_TYPES)})")
    content = await file.read(MAX_UPLOAD_BYTES + 1)  # never reads more than the limit plus one byte
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    try:
        document = await service.upload_document(db, kb_id, member.organization_id, filename, content, file_type, member.user_id)
    except (NotFoundError, InvalidInputError) as exc:
        raise http_error(exc) from exc
    await audit_service.record(
        db, "knowledge_document.uploaded", organization_id=member.organization_id, user_id=member.user_id, resource_type="knowledge_document",
        resource_id=document.id, payload={"filename": document.filename, "size": document.file_size_bytes}, ip_address=_ip(request),
    )
    out = DocumentOut.model_validate(document)
    await db.commit()  # the row must be visible to the background task, which uses its own session
    background.add_task(processor, document.id, member.organization_id)  # runs once the response has been sent
    return out


@router.get("/{kb_id}/documents", response_model=list[DocumentOut])
async def list_documents(
    kb_id: uuid.UUID, member: Membership = Depends(get_current_org_member), db: AsyncSession = Depends(get_db),
    service: KnowledgeService = Depends(get_knowledge_service),
) -> list[DocumentOut]:
    try:
        return [DocumentOut.model_validate(d) for d in await service.list_documents(db, kb_id, member.organization_id)]
    except NotFoundError as exc:
        raise http_error(exc) from exc


@router.get("/{kb_id}/documents/{doc_id}", response_model=DocumentOut)
async def get_document(
    kb_id: uuid.UUID, doc_id: uuid.UUID, member: Membership = Depends(get_current_org_member), db: AsyncSession = Depends(get_db),
    service: KnowledgeService = Depends(get_knowledge_service),
) -> DocumentOut:
    try:
        return DocumentOut.model_validate(await service.get_document_status(db, doc_id, member.organization_id, kb_id))
    except NotFoundError as exc:
        raise http_error(exc) from exc


@router.delete("/{kb_id}/documents/{doc_id}", response_model=DocumentOut)
async def delete_document(
    kb_id: uuid.UUID, doc_id: uuid.UUID, request: Request, member: Membership = Depends(admin_up), db: AsyncSession = Depends(get_db),
    service: KnowledgeService = Depends(get_knowledge_service),
) -> DocumentOut:
    """Soft delete: the document is marked failed ("Deleted") and its passages are no longer searched; the rows and the file stay."""
    try:
        await service.delete_document(db, doc_id, member.organization_id, kb_id)
        document = await service.get_document_status(db, doc_id, member.organization_id, kb_id)
    except NotFoundError as exc:
        raise http_error(exc) from exc
    await audit_service.record(
        db, "knowledge_document.deleted", organization_id=member.organization_id, user_id=member.user_id, resource_type="knowledge_document",
        resource_id=doc_id, ip_address=_ip(request),
    )
    return DocumentOut.model_validate(document)
