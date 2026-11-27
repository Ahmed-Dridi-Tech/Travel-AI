"""Knowledge bases, documents, processing and search, on the rolled-back test database. A fake embedder keeps them fast; one
test (skipped without the model files) uses the real multilingual model."""

import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import KnowledgeChunk, KnowledgeDocument
from app.nlp.intent_classifier import PROJECT_ROOT
from app.services import document_text, vector_store
from app.services.document_text import DocumentError, chunk_text, safe_filename
from app.services.errors import InvalidInputError, NotFoundError
from app.services.knowledge_service import KnowledgeService
from app.workers.document_processor import process_document
from tests.knowledge_helpers import FakeEmbedder, chunks_of, make_docx, make_pdf, new_org, same_session

HOURS = (
    "Our clinic is open Monday to Friday from 8 am to 6 pm. Saturday opening hours are 9 am to 1 pm. "
    "The clinic is closed on Sundays and on public holidays."
)
PARKING = "Free parking is available behind the building. Visitors can use the parking lot for two hours without a ticket."


@pytest.fixture
def service(tmp_path: Path) -> KnowledgeService:
    return KnowledgeService(root=tmp_path, embedder=FakeEmbedder())


async def make_kb(service: KnowledgeService, db: AsyncSession, org: uuid.UUID, name: str = "Clinic FAQ"):  # type: ignore[no-untyped-def]
    return await service.create_knowledge_base(db, org, name, "Opening hours and practical information")


async def upload_and_process(service: KnowledgeService, db: AsyncSession, org: uuid.UUID, kb_id: uuid.UUID, filename: str, content: bytes, file_type: str):  # type: ignore[no-untyped-def]
    document = await service.upload_document(db, kb_id, org, filename, content, file_type)
    await db.commit()
    await process_document(document.id, org, session_factory=same_session(db), root=service.root, embedder=service.embedder)
    await db.refresh(document)
    return document


# ------------------------------------------------------------------ knowledge bases
async def test_create_knowledge_base(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await service.create_knowledge_base(db_session, org, "  Clinic FAQ  ", "  hours  ")
    assert (kb.name, kb.description, kb.status, kb.organization_id) == ("Clinic FAQ", "hours", "active", org)
    assert [k.id for k in await service.list_knowledge_bases(db_session, org)] == [kb.id]


async def test_a_knowledge_base_needs_a_name(service: KnowledgeService, db_session: AsyncSession) -> None:
    with pytest.raises(InvalidInputError):
        await service.create_knowledge_base(db_session, await new_org(db_session), "   ")


async def test_knowledge_bases_are_listed_per_organization(service: KnowledgeService, db_session: AsyncSession) -> None:
    a, b = await new_org(db_session), await new_org(db_session)
    kb = await make_kb(service, db_session, a)
    assert await service.list_knowledge_bases(db_session, b) == []
    with pytest.raises(NotFoundError):
        await service.get_knowledge_base(db_session, kb.id, b)


# ------------------------------------------------------------------ upload
async def test_upload_creates_a_pending_row_and_keeps_the_file(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    document = await service.upload_document(db_session, kb.id, org, "hours.txt", HOURS.encode(), "txt", created_by=None)
    assert (document.status, document.chunk_count, document.file_type, document.file_size_bytes) == ("pending", 0, "txt", len(HOURS.encode()))
    stored = service.root / str(org) / str(document.id) / "hours.txt"
    assert stored.read_bytes() == HOURS.encode()


async def test_upload_never_writes_outside_its_folder(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    document = await service.upload_document(db_session, kb.id, org, "../../../evil.txt", b"hello there", "txt")
    assert document.filename == "evil.txt"
    assert (service.root / str(org) / str(document.id) / "evil.txt").exists() and not (service.root.parent / "evil.txt").exists()


async def test_upload_refuses_bad_files(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    for filename, content, file_type in (("a.exe", b"MZ", "exe"), ("empty.txt", b"", "txt"), ("fake.pdf", b"not a pdf at all", "pdf"),
                                         ("fake.docx", b"not a zip", "docx"), ("bin.txt", b"abc\x00def", "txt")):
        with pytest.raises(InvalidInputError):
            await service.upload_document(db_session, kb.id, org, filename, content, file_type)
    count = (await db_session.execute(select(func.count()).select_from(KnowledgeDocument).where(KnowledgeDocument.organization_id == org))).scalar_one()
    assert count == 0  # nothing half-recorded


async def test_upload_refuses_a_file_over_the_limit(service: KnowledgeService, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(document_text, "MAX_UPLOAD_BYTES", 100)
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    with pytest.raises(InvalidInputError, match="larger"):
        await service.upload_document(db_session, kb.id, org, "big.txt", b"x" * 101, "txt")


async def test_upload_into_another_organizations_knowledge_base_is_not_found(service: KnowledgeService, db_session: AsyncSession) -> None:
    a, b = await new_org(db_session), await new_org(db_session)
    kb = await make_kb(service, db_session, a)
    with pytest.raises(NotFoundError):
        await service.upload_document(db_session, kb.id, b, "x.txt", b"hello there", "txt")


async def test_a_document_of_another_organization_is_not_found(service: KnowledgeService, db_session: AsyncSession) -> None:
    a, b = await new_org(db_session), await new_org(db_session)
    kb = await make_kb(service, db_session, a)
    document = await service.upload_document(db_session, kb.id, a, "x.txt", b"hello there", "txt")
    assert (await service.get_document_status(db_session, document.id, a)).id == document.id
    for call in (service.get_document_status(db_session, document.id, b), service.delete_document(db_session, document.id, b), service.list_documents(db_session, kb.id, b)):
        with pytest.raises(NotFoundError):
            await call


# ------------------------------------------------------------------ processing
async def test_processing_a_text_file_makes_searchable_chunks(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    document = await upload_and_process(service, db_session, org, kb.id, "hours.txt", HOURS.encode(), "txt")
    assert (document.status, document.chunk_count, document.error_message) == ("ready", 1, None)
    (chunk,) = await chunks_of(db_session, document.id)
    assert chunk.content == HOURS and chunk.organization_id == org and chunk.knowledge_base_id == kb.id
    assert chunk.chunk_metadata == {"source": "hours.txt"} and chunk.content_tokens and chunk.is_active
    stored = (await db_session.execute(text("SELECT array_length(embedding, 1) FROM knowledge_chunks WHERE id = :i"), {"i": chunk.id})).scalar()
    assert stored == FakeEmbedder.DIMENSIONS  # the embedding was written


async def test_processing_markdown_pdf_and_docx(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    md = await upload_and_process(service, db_session, org, kb.id, "guide.md", b"# Guide\n\nThe pool is heated all year.", "md")
    pdf = await upload_and_process(service, db_session, org, kb.id, "menu.pdf", make_pdf(["Breakfast is served from seven", "Dinner is served from eight"]), "pdf")
    word = await upload_and_process(service, db_session, org, kb.id, "rules.docx", make_docx(["No smoking indoors.", "Pets are welcome."]), "docx")
    assert [d.status for d in (md, pdf, word)] == ["ready"] * 3
    assert "heated" in (await chunks_of(db_session, md.id))[0].content
    pdf_chunks = await chunks_of(db_session, pdf.id)
    assert [c.chunk_metadata["page"] for c in pdf_chunks] == [1, 2] and "Breakfast" in pdf_chunks[0].content
    assert "Pets" in (await chunks_of(db_session, word.id))[0].content


async def test_a_corrupt_or_empty_document_fails_with_a_reason_and_never_raises(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    broken = await upload_and_process(service, db_session, org, kb.id, "broken.pdf", b"%PDF-1.4 this is not really a pdf", "pdf")
    blank = await upload_and_process(service, db_session, org, kb.id, "blank.txt", b"   \n\n  \t ", "txt")
    assert broken.status == "failed" and broken.error_message and broken.chunk_count == 0
    assert blank.status == "failed" and "No text" in blank.error_message


async def test_processing_a_missing_file_fails_cleanly(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    document = await service.upload_document(db_session, kb.id, org, "gone.txt", b"hello there", "txt")
    await db_session.commit()
    (service.root / str(org) / str(document.id) / "gone.txt").unlink()
    await process_document(document.id, org, session_factory=same_session(db_session), root=service.root, embedder=None)
    await db_session.refresh(document)
    assert document.status == "failed" and document.error_message


async def test_only_pending_documents_of_the_right_organization_are_processed(service: KnowledgeService, db_session: AsyncSession) -> None:
    a, b = await new_org(db_session), await new_org(db_session)
    kb = await make_kb(service, db_session, a)
    document = await service.upload_document(db_session, kb.id, a, "x.txt", HOURS.encode(), "txt")
    await db_session.commit()
    await process_document(document.id, b, session_factory=same_session(db_session), root=service.root, embedder=None)  # wrong organization
    await db_session.refresh(document)
    assert document.status == "pending"
    await process_document(document.id, a, session_factory=same_session(db_session), root=service.root, embedder=None)
    await process_document(document.id, a, session_factory=same_session(db_session), root=service.root, embedder=None)  # a second run changes nothing
    await db_session.refresh(document)
    assert document.status == "ready" and len(await chunks_of(db_session, document.id)) == 1


async def test_without_an_embedding_model_documents_are_still_indexed(service: KnowledgeService, db_session: AsyncSession) -> None:
    keyword_only = KnowledgeService(root=service.root, embedder=None)
    org = await new_org(db_session)
    kb = await make_kb(keyword_only, db_session, org)
    document = await upload_and_process(keyword_only, db_session, org, kb.id, "hours.txt", HOURS.encode(), "txt")
    assert document.status == "ready"
    stored = (await db_session.execute(text("SELECT embedding IS NULL FROM knowledge_chunks WHERE document_id = :d"), {"d": document.id})).scalar()
    assert stored is True
    hits = await keyword_only.search_knowledge(db_session, [kb.id], org, "what are the opening hours on Saturday")
    assert hits and hits[0].search_mode == "keyword" and "Saturday" in hits[0].content


# ------------------------------------------------------------------ search
async def test_search_returns_the_relevant_chunk_first(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    await upload_and_process(service, db_session, org, kb.id, "hours.txt", HOURS.encode(), "txt")
    await upload_and_process(service, db_session, org, kb.id, "parking.txt", PARKING.encode(), "txt")
    hits = await service.search_knowledge(db_session, [kb.id], org, "when is the clinic open on Saturday")
    assert [h.content for h in hits][0] == HOURS and hits[0].search_mode == "semantic" and hits[0].score > hits[1].score
    assert (await service.search_knowledge(db_session, [kb.id], org, "where can I park my car, is parking free"))[0].content == PARKING


async def test_search_respects_top_k(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    for i in range(4):
        await upload_and_process(service, db_session, org, kb.id, f"d{i}.txt", f"The clinic offers service number {i} to every patient.".encode(), "txt")
    assert len(await service.search_knowledge(db_session, [kb.id], org, "clinic service patient", top_k=2)) == 2


async def test_search_never_returns_another_organizations_chunks(service: KnowledgeService, db_session: AsyncSession) -> None:
    a, b = await new_org(db_session), await new_org(db_session)
    kb_a, kb_b = await make_kb(service, db_session, a), await make_kb(service, db_session, b, "Other")
    await upload_and_process(service, db_session, a, kb_a.id, "hours.txt", HOURS.encode(), "txt")
    assert await service.search_knowledge(db_session, [kb_a.id], b, "opening hours Saturday") == []  # B names A's knowledge base
    assert await service.search_knowledge(db_session, [kb_a.id, kb_b.id], b, "opening hours Saturday") == []  # ...among its own
    assert len(await service.search_knowledge(db_session, [kb_a.id], a, "opening hours Saturday")) == 1


async def test_search_in_an_empty_knowledge_base_or_without_a_query_is_empty(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    assert await service.search_knowledge(db_session, [kb.id], org, "anything at all") == []
    assert await service.search_knowledge(db_session, [], org, "anything") == []
    await upload_and_process(service, db_session, org, kb.id, "hours.txt", HOURS.encode(), "txt")
    assert await service.search_knowledge(db_session, [kb.id], org, "   ") == []


async def test_soft_delete_hides_the_chunks_but_keeps_the_rows_and_the_file(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    document = await upload_and_process(service, db_session, org, kb.id, "hours.txt", HOURS.encode(), "txt")
    assert await service.search_knowledge(db_session, [kb.id], org, "opening hours Saturday")
    await service.delete_document(db_session, document.id, org)
    await db_session.refresh(document)
    assert (document.status, document.error_message) == ("failed", "Deleted")
    assert await service.search_knowledge(db_session, [kb.id], org, "opening hours Saturday") == []
    chunks = await chunks_of(db_session, document.id)
    assert len(chunks) == 1 and chunks[0].is_active is False  # still there, for the audit trail
    assert (service.root / str(org) / str(document.id) / "hours.txt").exists()


async def test_relevance_thresholds_depend_on_how_the_hit_was_found(service: KnowledgeService, db_session: AsyncSession) -> None:
    org = await new_org(db_session)
    kb = await make_kb(service, db_session, org)
    await upload_and_process(service, db_session, org, kb.id, "hours.txt", HOURS.encode(), "txt")
    (good,) = await service.search_knowledge(db_session, [kb.id], org, "clinic opening hours Saturday")
    assert service.is_relevant(good)
    good.score = 0.05
    assert not service.is_relevant(good)


@pytest.mark.skipif(not (PROJECT_ROOT / "data" / "models" / "intent_classifier.pkl").exists(), reason="the NLP models are not installed")
async def test_the_real_multilingual_model_finds_an_answer_in_french(tmp_path: Path, db_session: AsyncSession) -> None:
    real = KnowledgeService(root=tmp_path)  # the shared sentence-transformers model
    org = await new_org(db_session)
    kb = await make_kb(real, db_session, org)
    await upload_and_process(real, db_session, org, kb.id, "hours.txt", HOURS.encode(), "txt")
    await upload_and_process(real, db_session, org, kb.id, "parking.txt", PARKING.encode(), "txt")
    hits = await real.search_knowledge(db_session, [kb.id], org, "À quelle heure ouvrez-vous le samedi ?")
    assert hits and hits[0].search_mode == "semantic" and hits[0].content == HOURS


# ------------------------------------------------------------------ pure helpers
def test_chunking_overlaps_windows_and_keeps_the_text() -> None:
    words = [f"w{i}" for i in range(1000)]
    chunks = chunk_text(" ".join(words))
    assert len(chunks) == 4 and chunks[0].split()[0] == "w0"
    assert chunks[0].split()[-37:] == chunks[1].split()[:37]  # 50 tokens of overlap = 37 words
    assert set(" ".join(chunks).split()) == set(words)  # nothing lost
    assert chunk_text("") == [] and chunk_text("short text") == ["short text"]


def test_filenames_and_types() -> None:
    assert safe_filename("..\\..\\a/b/report.pdf") == "report.pdf" and safe_filename("") == "document" and len(safe_filename("x" * 400)) == 255
    assert document_text.file_type_of("A.PDF") == "pdf" and document_text.file_type_of("n.markdown") == "md"
    assert document_text.file_type_of("a.exe") is None and document_text.file_type_of("noextension") is None


def test_keyword_scores_prefer_rarer_words() -> None:
    docs = [(uuid.uuid4(), "opening hours Saturday morning"), (uuid.uuid4(), "parking lot and garage"), (uuid.uuid4(), "morning coffee")]
    scores = vector_store.keyword_scores("opening hours", docs)
    assert scores[docs[0][0]] == pytest.approx(1.0) and scores[docs[1][0]] == 0 and scores[docs[2][0]] == 0
    assert vector_store.keyword_scores("", docs) == {} and vector_store.keyword_scores("le la les", docs) == {}  # stop words only


def test_extracting_a_missing_or_garbage_file_raises_document_error(tmp_path: Path) -> None:
    with pytest.raises(DocumentError):
        document_text.extract_pages(tmp_path / "nope.pdf", "pdf")
    garbage = tmp_path / "g.docx"
    garbage.write_bytes(b"PK this is not a zip")
    with pytest.raises(DocumentError):
        document_text.extract_pages(garbage, "docx")
