"""Local BGE-M3 embedding helpers."""

from __future__ import annotations

import os
from math import sqrt
from threading import Lock
from typing import TYPE_CHECKING, Protocol

MODEL_ID = "BAAI/bge-m3"
EMBEDDING_DIMENSIONS = 1024
MAX_SEQUENCE_LENGTH = 512
_TOKENS_PER_CHUNK = 400
_MAX_PAYLOAD_TOKENS = MAX_SEQUENCE_LENGTH - 2

if TYPE_CHECKING:
    from sentence_transformers import SentenceTransformer

_MODEL_LOCK = Lock()
_ENCODE_LOCK = Lock()
_MODEL: SentenceTransformer | None = None


class _Tokenizer(Protocol):
    def encode(self, text: str, *, add_special_tokens: bool = ...) -> list[int]: ...

    def decode(
        self, token_ids: list[int], *, skip_special_tokens: bool = ...
    ) -> str:  # noqa: E704
        ...


def _model() -> SentenceTransformer:
    global _MODEL
    if _MODEL is None:
        with _MODEL_LOCK:
            if _MODEL is None:
                os.environ.setdefault("USE_TF", "0")
                from sentence_transformers import SentenceTransformer

                model = SentenceTransformer(MODEL_ID)
                model.max_seq_length = MAX_SEQUENCE_LENGTH
                _MODEL = model
    return _MODEL


def _chunks(text: str, tokenizer: _Tokenizer) -> list[tuple[str, int]]:
    token_ids = tokenizer.encode(text, add_special_tokens=False)
    if not token_ids:
        return [(text, 1)]

    def bounded_chunks(chunk_text: str) -> list[tuple[str, int]]:
        chunk_ids = tokenizer.encode(chunk_text, add_special_tokens=False)
        if len(chunk_ids) <= _MAX_PAYLOAD_TOKENS:
            return [(chunk_text, max(len(chunk_ids), 1))]
        midpoint = len(chunk_ids) // 2
        return bounded_chunks(
            tokenizer.decode(chunk_ids[:midpoint], skip_special_tokens=True)
        ) + bounded_chunks(
            tokenizer.decode(chunk_ids[midpoint:], skip_special_tokens=True)
        )

    chunks: list[tuple[str, int]] = []
    for start in range(0, len(token_ids), _TOKENS_PER_CHUNK):
        decoded = tokenizer.decode(
            token_ids[start : start + _TOKENS_PER_CHUNK],
            skip_special_tokens=True,
        )
        chunks.extend(bounded_chunks(decoded))
    return chunks


def encode_texts(texts: list[str], batch_size: int = 16) -> list[list[float]]:
    """Encode and L2-normalize texts with the configured dense retrieval model."""
    if not texts:
        return []
    model = _model()
    chunks: list[str] = []
    owners: list[tuple[int, int]] = []
    for owner, text in enumerate(texts):
        for chunk, weight in _chunks(text, model.tokenizer):
            chunks.append(chunk)
            owners.append((owner, weight))

    with _ENCODE_LOCK:
        vectors = model.encode(
            chunks,
            batch_size=batch_size,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
    if vectors.shape[1] != EMBEDDING_DIMENSIONS:
        raise ValueError(
            f"{MODEL_ID} returned {vectors.shape[1]} dimensions; "
            f"expected {EMBEDDING_DIMENSIONS}"
        )

    pooled = [[0.0] * EMBEDDING_DIMENSIONS for _ in texts]
    weights = [0] * len(texts)
    for vector, (owner, weight) in zip(vectors, owners):
        for dimension, value in enumerate(vector):
            pooled[owner][dimension] += float(value) * weight
        weights[owner] += weight

    for index, vector in enumerate(pooled):
        vector = [value / weights[index] for value in vector]
        norm = sqrt(sum(value * value for value in vector))
        if norm == 0:
            raise ValueError(f"{MODEL_ID} returned a zero-length embedding")
        pooled[index] = [value / norm for value in vector]
    return pooled


def vector_literal(vector: list[float]) -> str:
    """Format a vector for PostgreSQL's vector input parser."""
    if len(vector) != EMBEDDING_DIMENSIONS:
        raise ValueError(
            f"Expected {EMBEDDING_DIMENSIONS} vector values, got {len(vector)}"
        )
    return "[" + ",".join(format(value, ".8g") for value in vector) + "]"
