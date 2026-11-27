"""Turning text into vectors with the sentence-transformers model the NLP pipeline already uses
(paraphrase-multilingual-mpnet-base-v2, 768 dimensions, French / English / Arabic).

The model is optional: the lean deployment has no ML packages. `get_embedder()` then returns None and knowledge search falls
back to keyword matching, so a missing model never breaks an upload or a chat."""

import logging
from functools import lru_cache
from typing import Protocol

logger = logging.getLogger(__name__)


class Embedder(Protocol):
    """Anything that maps texts to equally long, unit-length vectors."""

    def encode(self, texts: list[str]) -> list[list[float]]: ...


class SentenceTransformerEmbedder:
    def __init__(self, model) -> None:  # type: ignore[no-untyped-def]
        self._model = model

    def encode(self, texts: list[str]) -> list[list[float]]:
        vectors = self._model.encode(texts, show_progress_bar=False, normalize_embeddings=True, batch_size=32)
        return [[float(x) for x in vector] for vector in vectors]


@lru_cache(maxsize=1)
def get_embedder() -> Embedder | None:
    """The shared embedder, or None (with one warning) when the model or its packages are not there."""
    from app.core.config import get_settings

    if get_settings().use_mock_nlp:
        logger.warning("USE_MOCK_NLP=true: knowledge documents are indexed without embeddings (keyword search only)")
        return None
    try:
        from app.nlp.intent_classifier import get_intent_classifier

        return SentenceTransformerEmbedder(get_intent_classifier().embedder)  # the same model object: loaded once per process
    except Exception as exc:  # noqa: BLE001 - missing packages, missing model files, out of memory...
        logger.warning("No embedding model (%s): knowledge documents are indexed without embeddings (keyword search only)", type(exc).__name__)
        return None
