"""The knowledge routes: knowledge bases, uploads, processing status, soft delete, roles and tenant isolation."""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes import auth as auth_routes
from app.api.routes import knowledge as knowledge_routes
from app.database.models import AuditLog, KnowledgeChunk, Membership
from app.database.session import get_db
from app.services.knowledge_service import KnowledgeService
from app.workers.document_processor import process_document
from tests.auth_helpers import Account, register
from tests.knowledge_helpers import FakeEmbedder, make_docx, make_pdf, same_session

HOURS = b"Clinic opening hours: Monday to Friday 8 am to 6 pm, Saturday 9 am to 1 pm, closed on Sunday."


@pytest_asyncio.fixture
async def kapi(db_session: AsyncSession, tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    """The app on the test session, storing uploads under tmp_path and processing them with the fake embedder."""
    from app.main import create_app

    auth_routes.login_limiter.reset()
    auth_routes.register_limiter.reset()
    app = create_app()
    service = KnowledgeService(root=tmp_path, embedder=FakeEmbedder())

    async def override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    async def processor(doc_id: uuid.UUID, org_id: uuid.UUID) -> None:
        await process_document(doc_id, org_id, session_factory=same_session(db_session), root=tmp_path, embedder=service.embedder)

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[knowledge_routes.get_knowledge_service] = lambda: service
    app.dependency_overrides[knowledge_routes.get_document_processor] = lambda: processor
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        client.storage = tmp_path  # type: ignore[attr-defined]
        yield client
    auth_routes.login_limiter.reset()
    auth_routes.register_limiter.reset()


def kb_url(org: str, *rest: str) -> str:
    return "/".join([f"/api/v1/organizations/{org}/knowledge-bases", *rest])


async def add_member(db: AsyncSession, client: httpx.AsyncClient, org: Account, role: str) -> Account:
    member = await register(client)
    db.add(Membership(organization_id=uuid.UUID(org.org_id), user_id=uuid.UUID(member.user_id), role=role))
    await db.flush()
    return member


async def new_kb(client: httpx.AsyncClient, owner: Account, name: str = "Clinic FAQ") -> dict:  # type: ignore[type-arg]
    r = await client.post(kb_url(owner.org_id), headers=owner.headers, json={"name": name, "description": "Hours and practical information"})
    assert r.status_code == 201, r.text
    return r.json()


async def upload(client: httpx.AsyncClient, who: Account, org: str, kb: str, filename: str = "hours.txt", content: bytes = HOURS, ctype: str = "text/plain") -> httpx.Response:
    return await client.post(kb_url(org, kb, "documents"), headers=who.headers, files={"file": (filename, content, ctype)})


# ------------------------------------------------------------------ knowledge bases
async def test_create_and_list_knowledge_bases(kapi: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(kapi)
    kb = await new_kb(kapi, owner)
    assert (kb["name"], kb["status"], kb["organization_id"]) == ("Clinic FAQ", "active", owner.org_id)
    assert [k["id"] for k in (await kapi.get(kb_url(owner.org_id), headers=owner.headers)).json()] == [kb["id"]]
    audit = (await db_session.execute(select(AuditLog).where(AuditLog.action == "knowledge_base.created", AuditLog.organization_id == uuid.UUID(owner.org_id)))).scalar_one()
    assert audit.resource_id == kb["id"]


async def test_knowledge_base_roles(kapi: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(kapi)
    viewer, operator = await add_member(db_session, kapi, owner, "viewer"), await add_member(db_session, kapi, owner, "operator")
    assert (await kapi.post(kb_url(owner.org_id), headers=viewer.headers, json={"name": "x"})).status_code == 403
    assert (await kapi.post(kb_url(owner.org_id), headers=operator.headers, json={"name": "x"})).status_code == 201
    assert (await kapi.get(kb_url(owner.org_id), headers=viewer.headers)).status_code == 200
    assert (await kapi.post(kb_url(owner.org_id), headers=owner.headers, json={"name": ""})).status_code == 422
    assert (await kapi.get(kb_url(owner.org_id))).status_code == 401


# ------------------------------------------------------------------ upload and processing
async def test_uploading_a_text_file_returns_pending_then_it_becomes_ready(kapi: httpx.AsyncClient) -> None:
    owner = await register(kapi)
    kb = await new_kb(kapi, owner)
    r = await upload(kapi, owner, owner.org_id, kb["id"])
    assert r.status_code == 201
    document = r.json()
    assert (document["status"], document["chunk_count"], document["filename"], document["file_type"]) == ("pending", 0, "hours.txt", "txt")
    assert document["file_size_bytes"] == len(HOURS) and document["knowledge_base_id"] == kb["id"]
    status = (await kapi.get(kb_url(owner.org_id, kb["id"], "documents", document["id"]), headers=owner.headers)).json()
    assert (status["status"], status["chunk_count"], status["error_message"]) == ("ready", 1, None)  # processed after the response
    assert [d["id"] for d in (await kapi.get(kb_url(owner.org_id, kb["id"], "documents"), headers=owner.headers)).json()] == [document["id"]]


async def test_markdown_pdf_and_word_files_are_accepted(kapi: httpx.AsyncClient) -> None:
    owner = await register(kapi)
    kb = await new_kb(kapi, owner)
    files = (("guide.md", b"# Guide\n\nThe pool is heated.", "text/markdown"), ("menu.pdf", make_pdf(["Breakfast is served from seven"]), "application/pdf"),
             ("rules.docx", make_docx(["No smoking indoors."]), "application/vnd.openxmlformats-officedocument.wordprocessingml.document"))
    for name, content, ctype in files:
        document = (await upload(kapi, owner, owner.org_id, kb["id"], name, content, ctype)).json()
        status = (await kapi.get(kb_url(owner.org_id, kb["id"], "documents", document["id"]), headers=owner.headers)).json()
        assert status["status"] == "ready" and status["chunk_count"] >= 1, name


async def test_bad_uploads_are_refused(kapi: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = await register(kapi)
    kb = await new_kb(kapi, owner)
    assert (await upload(kapi, owner, owner.org_id, kb["id"], "run.exe", b"MZ")).status_code == 422
    assert (await upload(kapi, owner, owner.org_id, kb["id"], "empty.txt", b"")).status_code == 422
    assert (await upload(kapi, owner, owner.org_id, kb["id"], "fake.pdf", b"this is not a pdf")).status_code == 422
    assert (await kapi.post(kb_url(owner.org_id, kb["id"], "documents"), headers=owner.headers)).status_code == 422  # no file at all
    monkeypatch.setattr(knowledge_routes, "MAX_UPLOAD_BYTES", 50)
    assert (await upload(kapi, owner, owner.org_id, kb["id"], "big.txt", b"x" * 51)).status_code == 413
    assert (await kapi.get(kb_url(owner.org_id, kb["id"], "documents"), headers=owner.headers)).json() == []  # nothing recorded


async def test_a_document_that_cannot_be_read_fails_with_a_reason(kapi: httpx.AsyncClient) -> None:
    owner = await register(kapi)
    kb = await new_kb(kapi, owner)
    document = (await upload(kapi, owner, owner.org_id, kb["id"], "broken.pdf", b"%PDF-1.4 truncated")).json()
    status = (await kapi.get(kb_url(owner.org_id, kb["id"], "documents", document["id"]), headers=owner.headers)).json()
    assert status["status"] == "failed" and status["error_message"] and status["chunk_count"] == 0


async def test_file_names_are_sanitized(kapi: httpx.AsyncClient) -> None:
    owner = await register(kapi)
    kb = await new_kb(kapi, owner)
    document = (await upload(kapi, owner, owner.org_id, kb["id"], "../../evil.txt", HOURS)).json()
    assert document["filename"] == "evil.txt"
    assert (kapi.storage / owner.org_id / document["id"] / "evil.txt").exists()  # type: ignore[attr-defined]


async def test_only_operators_upload(kapi: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(kapi)
    viewer = await add_member(db_session, kapi, owner, "viewer")
    kb = await new_kb(kapi, owner)
    assert (await upload(kapi, viewer, owner.org_id, kb["id"])).status_code == 403
    assert (await kapi.get(kb_url(owner.org_id, kb["id"], "documents"), headers=viewer.headers)).status_code == 200


# ------------------------------------------------------------------ delete
async def test_deleting_a_document_is_soft(kapi: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(kapi)
    kb = await new_kb(kapi, owner)
    document = (await upload(kapi, owner, owner.org_id, kb["id"])).json()
    r = await kapi.delete(kb_url(owner.org_id, kb["id"], "documents", document["id"]), headers=owner.headers)
    assert r.status_code == 200 and (r.json()["status"], r.json()["error_message"]) == ("failed", "Deleted")
    chunk = (await db_session.execute(select(KnowledgeChunk).where(KnowledgeChunk.document_id == uuid.UUID(document["id"])))).scalar_one()
    assert chunk.is_active is False  # the row is kept, but nothing will search it
    assert (kapi.storage / owner.org_id / document["id"] / "hours.txt").exists()  # type: ignore[attr-defined]
    audit = (await db_session.execute(select(AuditLog).where(AuditLog.action == "knowledge_document.deleted"))).scalar_one()
    assert audit.resource_id == document["id"]


async def test_deleting_needs_an_admin(kapi: httpx.AsyncClient, db_session: AsyncSession) -> None:
    owner = await register(kapi)
    operator = await add_member(db_session, kapi, owner, "operator")
    kb = await new_kb(kapi, owner)
    document = (await upload(kapi, operator, owner.org_id, kb["id"])).json()
    assert (await kapi.delete(kb_url(owner.org_id, kb["id"], "documents", document["id"]), headers=operator.headers)).status_code == 403
    assert (await kapi.get(kb_url(owner.org_id, kb["id"], "documents", document["id"]), headers=owner.headers)).json()["status"] == "ready"


# ------------------------------------------------------------------ tenant isolation
async def test_another_organization_cannot_reach_my_knowledge_base(kapi: httpx.AsyncClient) -> None:
    owner, outsider = await register(kapi), await register(kapi)
    kb = await new_kb(kapi, owner)
    document = (await upload(kapi, owner, owner.org_id, kb["id"])).json()
    # naming my organization: not a member -> 403
    for method, url in (("GET", kb_url(owner.org_id)), ("POST", kb_url(owner.org_id)), ("GET", kb_url(owner.org_id, kb["id"], "documents")),
                        ("GET", kb_url(owner.org_id, kb["id"], "documents", document["id"])), ("DELETE", kb_url(owner.org_id, kb["id"], "documents", document["id"]))):
        assert (await kapi.request(method, url, headers=outsider.headers, json={"name": "x"} if method == "POST" else None)).status_code == 403, url
    # using their own organization with my ids -> 404
    mine = outsider.org_id
    assert (await kapi.get(kb_url(mine, kb["id"], "documents"), headers=outsider.headers)).status_code == 404
    assert (await kapi.get(kb_url(mine, kb["id"], "documents", document["id"]), headers=outsider.headers)).status_code == 404
    assert (await kapi.delete(kb_url(mine, kb["id"], "documents", document["id"]), headers=outsider.headers)).status_code == 404
    assert (await upload(kapi, outsider, mine, kb["id"])).status_code == 404
    assert (await kapi.get(kb_url(mine), headers=outsider.headers)).json() == []
    assert (await kapi.get(kb_url(owner.org_id, kb["id"], "documents", document["id"]), headers=owner.headers)).json()["status"] == "ready"  # untouched


async def test_a_document_is_only_found_under_its_own_knowledge_base(kapi: httpx.AsyncClient) -> None:
    owner = await register(kapi)
    first, second = await new_kb(kapi, owner, "One"), await new_kb(kapi, owner, "Two")
    document = (await upload(kapi, owner, owner.org_id, first["id"])).json()
    assert (await kapi.get(kb_url(owner.org_id, second["id"], "documents", document["id"]), headers=owner.headers)).status_code == 404
    assert (await kapi.delete(kb_url(owner.org_id, second["id"], "documents", document["id"]), headers=owner.headers)).status_code == 404
