"""Typed read queries for the PostgreSQL legal knowledge store."""

from __future__ import annotations

import os
import re
from collections import Counter
from datetime import date
from difflib import SequenceMatcher
from math import log
from typing import Literal, TypedDict

import psycopg
from psycopg.rows import dict_row

from store.embeddings import MODEL_ID, encode_texts, vector_literal

_DEFAULT_DATABASE_URL = "postgresql://baurecht:baurecht@localhost:5432/baurecht"
_LAW_LEVELS = {"eu", "federal", "state", "municipal"}
_BM25_K1 = 1.5
_BM25_B = 0.75
_RRF_K = 60
_BM25_EXACT_CITATION_BOOST = 100.0
_RRF_EXACT_CITATION_BOOST = 1.0
_CITATION_LAW_IDS = {
    "baybo": "by/baybo",
    "baunvo": "de/baunvo",
    "stpls": "by-passau/stpls",
    "stellplatzsatzung": "by-passau/stpls",
    "werbeanlagensatzung": "by-passau/werbeanlagen",
    "stadtbildsatzung": "by-passau/stadtbild",
}
_CITATION_QUERY_RE = re.compile(
    r"\b(?P<kind>Art\.|§)\s*(?P<number>\d+[a-z]?)"
    r"(?:\s*(?:Abs\.|Satz|Nr\.|Ziffer)\s*\d+[a-z]?)*"
    r"\s+(?P<law>BayBO|BauNVO|StplS|Stellplatzsatzung|"
    r"Werbeanlagensatzung|Stadtbildsatzung)\b",
    re.IGNORECASE,
)
_VERSION_COLUMNS = """
    version_id,
    provision_id,
    text,
    valid_from,
    valid_to,
    source_published_on,
    effective_date_verified,
    content_hash,
    source_url
"""


class VersionRecord(TypedDict):
    version_id: str
    provision_id: str
    text: str
    valid_from: date
    valid_to: date | None
    source_published_on: date | None
    effective_date_verified: bool
    content_hash: str
    source_url: str


class TextChange(TypedDict):
    operation: Literal["added", "removed"]
    text: str


class VersionDiff(TypedDict):
    version_a: VersionRecord
    version_b: VersionRecord
    word_changes: list[TextChange]
    paragraph_changes: list[TextChange]


class SearchResult(TypedDict):
    law_id: str
    law_name: str
    level: str
    provision_id: str
    article_number: str
    title: str | None
    version_id: str
    text: str
    valid_from: date
    valid_to: date | None
    source_url: str
    rank: float


class ApplicableLawResult(TypedDict):
    law_id: str
    law_name: str
    level: str
    issuer: str
    provision_id: str
    article_number: str
    title: str | None
    version_id: str
    text: str
    valid_from: date
    valid_to: date | None
    source_url: str
    rank: float
    enabling_references: list[dict[str, str | None]]


class CitationCheckResult(TypedDict):
    provision_id: str
    as_of: date
    valid_on_date: bool
    version: VersionRecord | None
    changed_after: bool
    later_versions: list[VersionRecord]
    claim_support_assessment: Literal["not_assessed"]


class DenseSearchUnavailableError(RuntimeError):
    """Raised when an explicit hybrid search cannot run its dense leg."""

    code: Literal["dense_unavailable"] = "dense_unavailable"


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", _DEFAULT_DATABASE_URL)


def _as_date(value: date | str) -> date:
    return date.fromisoformat(value) if isinstance(value, str) else value


def _version_from_row(row: dict | None) -> VersionRecord | None:
    return dict(row) if row is not None else None


def _get_version(
    connection: psycopg.Connection, provision_id: str, as_of: date
) -> VersionRecord | None:
    row = connection.execute(
        f"""
        SELECT {_VERSION_COLUMNS}
        FROM provision_versions
        WHERE provision_id = %s
          AND valid_from <= %s
          AND (valid_to IS NULL OR valid_to >= %s)
        """,
        (provision_id, as_of, as_of),
    ).fetchone()
    return _version_from_row(row)


def get_norm_record(provision_id: str, as_of: date | str) -> VersionRecord | None:
    """Return a version and its citation metadata on the requested date."""
    effective_date = _as_date(as_of)
    with psycopg.connect(_database_url(), row_factory=dict_row) as connection:
        return _get_version(connection, provision_id, effective_date)


def get_norm(provision_id: str, as_of: date | str) -> str | None:
    """Return the text of a provision that was valid on the requested date."""
    version = get_norm_record(provision_id, as_of)
    return version["text"] if version is not None else None


def list_versions(provision_id: str) -> list[VersionRecord]:
    """Return every stored version of a provision, oldest first."""
    with psycopg.connect(_database_url(), row_factory=dict_row) as connection:
        rows = connection.execute(
            f"""
            SELECT {_VERSION_COLUMNS}
            FROM provision_versions
            WHERE provision_id = %s
            ORDER BY valid_from, version_id
            """,
            (provision_id,),
        ).fetchall()
    return [VersionRecord(**row) for row in rows]


def _changed_segments(old: list[str], new: list[str]) -> list[TextChange]:
    changes: list[TextChange] = []
    matcher = SequenceMatcher(a=old, b=new, autojunk=False)
    for operation, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if operation in ("delete", "replace"):
            text = "".join(old[old_start:old_end]).strip()
            if text:
                changes.append({"operation": "removed", "text": text})
        if operation in ("insert", "replace"):
            text = "".join(new[new_start:new_end]).strip()
            if text:
                changes.append({"operation": "added", "text": text})
    return changes


def _word_changes(old: str, new: str) -> list[TextChange]:
    return _changed_segments(
        re.findall(r"\w+|[^\w\s]+|\s+", old, flags=re.UNICODE),
        re.findall(r"\w+|[^\w\s]+|\s+", new, flags=re.UNICODE),
    )


def _paragraphs(text: str) -> list[str]:
    # Stored source text is often flattened; numbered statutory paragraphs retain
    # a reliable boundary even when there are no line breaks.
    return [
        paragraph.strip()
        for paragraph in re.split(r"\n\s*\n|(?=(?:\(\d+\)\s))", text.strip())
        if paragraph.strip()
    ]


def diff_versions(
    provision_id: str, date_a: date | str, date_b: date | str
) -> VersionDiff | None:
    """Compare the versions valid on two dates; return None if either is absent."""
    date_a = _as_date(date_a)
    date_b = _as_date(date_b)
    with psycopg.connect(_database_url(), row_factory=dict_row) as connection:
        version_a = _get_version(connection, provision_id, date_a)
        version_b = _get_version(connection, provision_id, date_b)

    if version_a is None or version_b is None:
        return None
    return {
        "version_a": version_a,
        "version_b": version_b,
        "word_changes": _word_changes(version_a["text"], version_b["text"]),
        "paragraph_changes": _changed_segments(
            _paragraphs(version_a["text"]), _paragraphs(version_b["text"])
        ),
    }


def _validate_place(connection: psycopg.Connection, place_id: str) -> None:
    if connection.execute(
        "SELECT 1 FROM places WHERE id = %s", (place_id,)
    ).fetchone() is None:
        raise ValueError(f"Unknown place: {place_id}")


def _validate_level(level: str | None) -> None:
    if level is not None and level not in _LAW_LEVELS:
        raise ValueError(f"Unknown law level: {level}")


def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold(), flags=re.UNICODE)


def _document_tokens(document: dict) -> list[str]:
    law_name = document.get("law_name", "")
    citation_kind = "Art." if law_name.casefold() == "baybo" else "§"
    metadata = " ".join(
        (
            law_name,
            citation_kind,
            str(document.get("article_number", "")),
            document.get("title") or "",
        )
    )
    return _tokens(f"{document['text']} {metadata}")


def _is_exact_citation_match(query: str, document: dict) -> bool:
    for citation in _CITATION_QUERY_RE.finditer(query):
        law_id = _CITATION_LAW_IDS[citation.group("law").casefold()]
        expected_kind = "art." if law_id == "by/baybo" else "§"
        if (
            document["law_id"] == law_id
            and str(document["article_number"]).casefold()
            == citation.group("number").casefold()
            and citation.group("kind").casefold() == expected_kind
        ):
            return True
    return False


def _bm25_scores(query: str, documents: list[dict]) -> list[tuple[float, dict]]:
    query_terms = set(_tokens(query))
    if not query_terms or not documents:
        return []

    tokenized = [(document, _document_tokens(document)) for document in documents]
    average_length = sum(len(tokens) for _, tokens in tokenized) / len(tokenized)
    if average_length == 0:
        return []

    document_frequencies: Counter[str] = Counter()
    term_frequencies: list[Counter[str]] = []
    for _, tokens in tokenized:
        frequencies = Counter(tokens)
        term_frequencies.append(frequencies)
        document_frequencies.update(query_terms.intersection(frequencies))

    scored: list[tuple[float, dict]] = []
    corpus_size = len(tokenized)
    for (document, tokens), frequencies in zip(tokenized, term_frequencies):
        length = len(tokens)
        score = 0.0
        for term in query_terms:
            frequency = frequencies.get(term, 0)
            if not frequency:
                continue
            document_frequency = document_frequencies[term]
            inverse_document_frequency = log(
                1 + (corpus_size - document_frequency + 0.5) / (document_frequency + 0.5)
            )
            denominator = frequency + _BM25_K1 * (
                1 - _BM25_B + _BM25_B * length / average_length
            )
            score += (
                inverse_document_frequency
                * frequency
                * (_BM25_K1 + 1)
                / denominator
            )
        if _is_exact_citation_match(query, document):
            score += _BM25_EXACT_CITATION_BOOST
        if score > 0:
            scored.append((score, document))

    return sorted(
        scored,
        key=lambda item: (-item[0], item[1]["law_id"], item[1]["article_number"]),
    )


def search_law(
    query: str,
    as_of: date | str | None = None,
    place: str | None = None,
    level: str | None = None,
    limit: int = 10,
) -> list[SearchResult]:
    """Search valid provision text with BM25 lexical ranking."""
    query = query.strip()
    if not query:
        raise ValueError("Search query must not be empty")
    if limit < 1:
        raise ValueError("Search limit must be positive")
    _validate_level(level)
    conditions: list[str] = ["TRUE"]
    params: list[object] = []
    if as_of is not None:
        effective_date = _as_date(as_of)
        conditions.extend(
            ["pv.valid_from <= %s", "(pv.valid_to IS NULL OR pv.valid_to >= %s)"]
        )
        params.extend([effective_date, effective_date])
    if level is not None:
        conditions.append("l.level = %s")
        params.append(level)
    if place is not None:
        conditions.append(
            """EXISTS (
                SELECT 1
                FROM place_scope
                WHERE place_scope.id = l.place_id
            )"""
        )

        recursive_cte = """WITH RECURSIVE place_scope(id) AS (
            SELECT id FROM places WHERE id = %s
            UNION ALL
            SELECT parent.parent_id
            FROM places AS parent
            JOIN place_scope AS scope ON parent.id = scope.id
            WHERE parent.parent_id IS NOT NULL
        )"""
        params.insert(0, place)
    else:
        recursive_cte = ""
    sql = f"""
        {recursive_cte}
        SELECT
            l.id AS law_id,
            l.short_name AS law_name,
            l.level,
            p.id AS provision_id,
            p.article_number,
            p.title,
            pv.version_id,
            pv.text,
            pv.valid_from,
            pv.valid_to,
            pv.source_url
        FROM provision_versions AS pv
        JOIN provisions AS p ON p.id = pv.provision_id
        JOIN laws AS l ON l.id = p.law_id
        WHERE {" AND ".join(conditions)}
    """

    with psycopg.connect(_database_url(), row_factory=dict_row) as connection:
        if place is not None:
            _validate_place(connection, place)
        rows = connection.execute(sql, params).fetchall()
    return [
        SearchResult(**document, rank=score)
        for score, document in _bm25_scores(query, rows)[:limit]
    ]


def search_law_dense(
    query: str,
    as_of: date | str | None = None,
    place: str | None = None,
    level: str | None = None,
    limit: int = 10,
) -> list[SearchResult]:
    """Search valid provision versions by BGE-M3 cosine similarity."""
    query = query.strip()
    if not query:
        raise ValueError("Search query must not be empty")
    if limit < 1:
        raise ValueError("Search limit must be positive")
    _validate_level(level)
    with psycopg.connect(_database_url()) as connection:
        embedding_count = connection.execute(
            "SELECT count(*) FROM provision_embeddings WHERE model_id = %s",
            (MODEL_ID,),
        ).fetchone()[0]
    if embedding_count == 0:
        raise RuntimeError(
            f"No {MODEL_ID} embeddings found; run `python -m store.embed_provisions --apply`."
        )

    query_vector = vector_literal(encode_texts([query])[0])
    conditions = ["embedding.model_id = %s"]
    filter_params: list[object] = [MODEL_ID]
    if as_of is not None:
        effective_date = _as_date(as_of)
        conditions[0:0] = [
            "pv.valid_from <= %s",
            "(pv.valid_to IS NULL OR pv.valid_to >= %s)",
        ]
        filter_params[0:0] = [effective_date, effective_date]
    if level is not None:
        conditions.append("l.level = %s")
        filter_params.append(level)
    if place is not None:
        conditions.append("l.place_id IN (SELECT id FROM place_scope)")

    if place is not None:
        recursive_cte = """WITH RECURSIVE place_scope(id) AS (
            SELECT id FROM places WHERE id = %s
            UNION ALL
            SELECT parent.parent_id
            FROM places AS parent
            JOIN place_scope AS scope ON parent.id = scope.id
            WHERE parent.parent_id IS NOT NULL
        )"""
        cte_params: list[object] = [place]
    else:
        recursive_cte = ""
        cte_params = []

    sql = f"""
        {recursive_cte}
        SELECT
            l.id AS law_id,
            l.short_name AS law_name,
            l.level,
            p.id AS provision_id,
            p.article_number,
            p.title,
            pv.version_id,
            pv.text,
            pv.valid_from,
            pv.valid_to,
            pv.source_url,
            1 - (embedding.embedding <=> %s::vector) AS rank
        FROM provision_embeddings AS embedding
        JOIN provision_versions AS pv ON pv.version_id = embedding.version_id
        JOIN provisions AS p ON p.id = pv.provision_id
        JOIN laws AS l ON l.id = p.law_id
        WHERE {" AND ".join(conditions)}
        ORDER BY embedding.embedding <=> %s::vector, pv.version_id
        LIMIT %s
    """
    params = [
        *cte_params,
        query_vector,
        *filter_params,
        query_vector,
        limit,
    ]
    with psycopg.connect(_database_url(), row_factory=dict_row) as connection:
        if place is not None:
            _validate_place(connection, place)
        rows = connection.execute(sql, params).fetchall()
    return [SearchResult(**row) for row in rows]


def search_law_hybrid(
    query: str,
    as_of: date | str | None = None,
    place: str | None = None,
    level: str | None = None,
    limit: int = 5,
) -> list[SearchResult]:
    """Fuse BM25 and BGE-M3 rankings with reciprocal rank fusion."""
    if not query.strip():
        raise ValueError("Search query must not be empty")
    if limit < 1:
        raise ValueError("Search limit must be positive")

    candidate_limit = max(limit * 5, 50)
    lexical_results = search_law(
        query, as_of, place=place, level=level, limit=candidate_limit
    )
    try:
        dense_results = search_law_dense(
            query, as_of, place=place, level=level, limit=candidate_limit
        )
    except (ImportError, OSError, ValueError, RuntimeError, psycopg.Error) as exc:
        raise DenseSearchUnavailableError(
            "dense_unavailable: dense retrieval could not complete"
        ) from exc

    fused: dict[str, tuple[SearchResult, float]] = {}
    for results in (lexical_results, dense_results):
        for rank, result in enumerate(results, start=1):
            version_id = result["version_id"]
            contribution = 1 / (_RRF_K + rank)
            existing = fused.get(version_id)
            if existing is None:
                fused[version_id] = (result, contribution)
            else:
                fused[version_id] = (existing[0], existing[1] + contribution)

    for version_id, (result, score) in list(fused.items()):
        if _is_exact_citation_match(query, result):
            fused[version_id] = (result, score + _RRF_EXACT_CITATION_BOOST)

    ranked = sorted(
        fused.values(),
        key=lambda item: (
            -item[1],
            item[0]["law_id"],
            item[0]["article_number"],
            item[0]["version_id"],
        ),
    )
    return [
        SearchResult(**{**result, "rank": score})
        for result, score in ranked[:limit]
    ]


def applicable_law(
    topic: str, place: str, as_of: date | str, limit: int = 50
) -> list[ApplicableLawResult]:
    """Find topic-matching rules at a place and include municipal enabling edges.

    Topic matching uses `about` graph edges when present and otherwise supports
    lexical matching against provision text.
    """
    topic = topic.strip()
    if not topic:
        raise ValueError("Topic must not be empty")
    if limit < 1:
        raise ValueError("Limit must be positive")
    effective_date = _as_date(as_of)
    sql = """
        WITH RECURSIVE place_scope(id) AS (
            SELECT id FROM places WHERE id = %s
            UNION ALL
            SELECT parent.parent_id
            FROM places AS parent
            JOIN place_scope AS scope ON parent.id = scope.id
            WHERE parent.parent_id IS NOT NULL
        )
        SELECT
            l.id AS law_id,
            l.short_name AS law_name,
            l.level,
            l.issuer,
            p.id AS provision_id,
            p.article_number,
            p.title,
            pv.version_id,
            pv.text,
            pv.valid_from,
            pv.valid_to,
            pv.source_url,
            ts_rank_cd(
                to_tsvector('simple', pv.text),
                websearch_to_tsquery('simple', %s)
            ) AS rank,
            COALESCE((
                SELECT json_agg(json_build_object(
                    'target_id', enabling.target_id,
                    'citation', enabling.raw_citation
                ) ORDER BY enabling.target_id)
                FROM graph_edges AS enabling
                WHERE enabling.source_id = l.id
                  AND enabling.edge_type = 'based_on'
            ), '[]'::json) AS enabling_references
        FROM provision_versions AS pv
        JOIN provisions AS p ON p.id = pv.provision_id
        JOIN laws AS l ON l.id = p.law_id
        WHERE l.place_id IN (SELECT id FROM place_scope)
          AND pv.valid_from <= %s
          AND (pv.valid_to IS NULL OR pv.valid_to >= %s)
          AND (
              to_tsvector('simple', pv.text)
                  @@ websearch_to_tsquery('simple', %s)
              OR EXISTS (
                  SELECT 1
                  FROM graph_edges AS topic_edge
                  WHERE topic_edge.edge_type = 'about'
                    AND topic_edge.target_id ILIKE %s
                    AND topic_edge.source_id IN (l.id, p.id, pv.version_id)
              )
          )
        ORDER BY
            CASE l.level
                WHEN 'federal' THEN 1
                WHEN 'state' THEN 2
                WHEN 'municipal' THEN 3
                ELSE 0
            END,
            rank DESC,
            p.article_number
        LIMIT %s
    """
    params = (
        place,
        topic,
        effective_date,
        effective_date,
        topic,
        topic,
        limit,
    )
    with psycopg.connect(_database_url(), row_factory=dict_row) as connection:
        _validate_place(connection, place)
        rows = connection.execute(sql, params).fetchall()
    return [ApplicableLawResult(**row) for row in rows]


def check_citation(
    claim_text: str, provision_id: str, as_of: date | str
) -> CitationCheckResult:
    """Check temporal validity and later changes for a cited provision.

    Semantic support of `claim_text` is intentionally left to a verifier; text
    similarity alone cannot establish that a legal claim is supported.
    """
    if not claim_text.strip():
        raise ValueError("Claim text must not be empty")
    effective_date = _as_date(as_of)
    with psycopg.connect(_database_url(), row_factory=dict_row) as connection:
        version = _get_version(connection, provision_id, effective_date)
        rows = connection.execute(
            f"""
            SELECT {_VERSION_COLUMNS}
            FROM provision_versions
            WHERE provision_id = %s
              AND valid_from > %s
            ORDER BY valid_from, version_id
            """,
            (provision_id, effective_date),
        ).fetchall()
    later_versions = [VersionRecord(**row) for row in rows]
    return {
        "provision_id": provision_id,
        "as_of": effective_date,
        "valid_on_date": version is not None,
        "version": version,
        "changed_after": version is not None and bool(later_versions),
        "later_versions": later_versions,
        "claim_support_assessment": "not_assessed",
    }
