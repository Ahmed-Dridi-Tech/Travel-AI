"""Storing chunk embeddings and ranking chunks for a question, whatever the database offers.

Two storage modes, decided by the migration and detected here:
- "pgvector": knowledge_chunks.embedding is vector(768) with an ivfflat cosine index; ranking happens in SQL (`<=>`).
- "array":    pgvector is not installed, the column is REAL[]; ranking happens in Python with numpy over the chunks of the
              organization's selected knowledge bases (fine for thousands of chunks; install pgvector for more).
When there are no usable embeddings at all (no model, or a document indexed without one) the ranking is by keywords.

Embeddings are written and read with raw SQL on purpose: the column's type depends on the database, so the ORM never touches it.
Every query is filtered by organization_id."""

import math
import re
import unicodedata
import uuid
from collections.abc import Sequence

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings

MODE_PGVECTOR = "pgvector"
MODE_ARRAY = "array"
MAX_SCANNED_CHUNKS = 20_000  # array / keyword mode: the most chunks compared per question

_mode_cache: dict[str, str] = {}


def reset_mode_cache() -> None:
    _mode_cache.clear()


async def embedding_mode(db: AsyncSession) -> str:
    """"pgvector" or "array", read once per process from the column's actual type."""
    key = get_settings().database_url
    if key not in _mode_cache:
        udt = (
            await db.execute(
                text(
                    "SELECT udt_name FROM information_schema.columns WHERE table_schema = current_schema() "
                    "AND table_name = 'knowledge_chunks' AND column_name = 'embedding'"
                )
            )
        ).scalar()
        _mode_cache[key] = MODE_PGVECTOR if udt == "vector" else MODE_ARRAY
    return _mode_cache[key]


def _vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in vector) + "]"


def _array_literal(vector: Sequence[float]) -> str:
    return "{" + ",".join(f"{x:.7g}" for x in vector) + "}"


async def store_embeddings(
    db: AsyncSession, org_id: uuid.UUID, vectors: Sequence[tuple[uuid.UUID, Sequence[float]]], mode: str | None = None
) -> None:
    """Writes (chunk id, vector) pairs of one organization."""
    if not vectors:
        return
    mode = mode or await embedding_mode(db)
    if mode == MODE_PGVECTOR:
        statement = "UPDATE knowledge_chunks SET embedding = CAST(:v AS vector) WHERE id = :id AND organization_id = :org"
        literal = _vector_literal
    else:
        statement = "UPDATE knowledge_chunks SET embedding = CAST(:v AS real[]) WHERE id = :id AND organization_id = :org"
        literal = _array_literal
    await db.execute(text(statement), [{"v": literal(vector), "id": chunk_id, "org": org_id} for chunk_id, vector in vectors])


# ------------------------------------------------------------------ ranking
_STOPWORDS = frozenset(
    "le la les un une des de du d l et ou en au aux ce cet cette ces je tu il elle nous vous ils elles on que qui quoi dont est sont "
    "a as avez avons ont pour par sur dans avec sans mon ma mes votre vos notre nos quel quelle quels quelles comment combien "
    "the a an of to in on at for and or is are was were be do does did how what which who when where my your our with from by it its this that these those "
    "ال في من على الى إلى عن هل ما ماذا كيف متى اين أين".split()
)
_WORD = re.compile(r"[\w]+", re.UNICODE)
_STEM = 6  # letters kept: "horaires" and "horaire", "opening" and "opens" meet well enough for ranking


def tokenize(text_: str) -> list[str]:
    """Lower-case, accents folded, short words and stop words dropped, long words cut to a stem."""
    folded = unicodedata.normalize("NFKD", text_.lower())
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return [w[:_STEM] for w in _WORD.findall(folded) if len(w) > 1 and w not in _STOPWORDS and not w.isdigit()]


def keyword_scores(query: str, documents: Sequence[tuple[uuid.UUID, str]]) -> dict[uuid.UUID, float]:
    """For each document, the share (0..1) of the question's weight that it contains. A word's weight is its rarity among
    the documents, so "horaires" counts more than a word every passage has."""
    terms = set(tokenize(query))
    if not terms or not documents:
        return {}
    tokenized = {doc_id: set(tokenize(content)) for doc_id, content in documents}
    count = len(documents)
    weight = {t: math.log(1 + (count + 1) / (1 + sum(1 for toks in tokenized.values() if t in toks))) for t in terms}
    total = sum(weight.values())
    return {doc_id: sum(weight[t] for t in terms if t in toks) / total for doc_id, toks in tokenized.items()}


async def semantic_search(
    db: AsyncSession, org_id: uuid.UUID, kb_ids: Sequence[uuid.UUID], query_vector: Sequence[float], top_k: int, mode: str | None = None
) -> list[tuple[uuid.UUID, float]]:
    """(chunk id, cosine similarity) of the best active chunks, best first. Chunks without an embedding are not considered."""
    mode = mode or await embedding_mode(db)
    if not kb_ids:
        return []
    if mode == MODE_PGVECTOR:
        statement = text(
            "SELECT id, 1 - (embedding <=> CAST(:q AS vector)) AS score FROM knowledge_chunks "
            "WHERE organization_id = :org AND is_active AND embedding IS NOT NULL AND knowledge_base_id IN :kbs "
            "ORDER BY embedding <=> CAST(:q AS vector) LIMIT :k"
        ).bindparams(bindparam("kbs", expanding=True))
        rows = (await db.execute(statement, {"q": _vector_literal(query_vector), "org": org_id, "kbs": list(kb_ids), "k": top_k})).all()
        return [(row[0], float(row[1])) for row in rows]
    import numpy as np

    statement = text(
        "SELECT id, embedding FROM knowledge_chunks WHERE organization_id = :org AND is_active AND embedding IS NOT NULL "
        "AND knowledge_base_id IN :kbs LIMIT :limit"
    ).bindparams(bindparam("kbs", expanding=True))
    rows = (await db.execute(statement, {"org": org_id, "kbs": list(kb_ids), "limit": MAX_SCANNED_CHUNKS})).all()
    if not rows:
        return []
    matrix = np.asarray([row[1] for row in rows], dtype=np.float32)
    query = np.asarray(query_vector, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1) * (np.linalg.norm(query) or 1.0)
    scores = (matrix @ query) / np.where(norms == 0, 1.0, norms)
    order = np.argsort(-scores)[:top_k]
    return [(rows[i][0], float(scores[i])) for i in order]


async def keyword_search(
    db: AsyncSession, org_id: uuid.UUID, kb_ids: Sequence[uuid.UUID], query: str, top_k: int
) -> list[tuple[uuid.UUID, float]]:
    """(chunk id, keyword coverage 0..1) of the best active chunks, best first."""
    if not kb_ids:
        return []
    statement = text(
        "SELECT id, content FROM knowledge_chunks WHERE organization_id = :org AND is_active AND knowledge_base_id IN :kbs LIMIT :limit"
    ).bindparams(bindparam("kbs", expanding=True))
    rows = (await db.execute(statement, {"org": org_id, "kbs": list(kb_ids), "limit": MAX_SCANNED_CHUNKS})).all()
    scores = keyword_scores(query, [(row[0], row[1]) for row in rows])
    return sorted(((i, s) for i, s in scores.items() if s > 0), key=lambda pair: -pair[1])[:top_k]
