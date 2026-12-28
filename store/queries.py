"""Typed read queries for the PostgreSQL legal knowledge store."""

from __future__ import annotations

import logging
import os
import re
from collections import Counter
from datetime import date
from difflib import SequenceMatcher
from math import log
from time import perf_counter
from typing import Literal, NotRequired, TypedDict

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from store.embeddings import MODEL_ID, encode_texts, vector_literal
from store.federal_laws import FEDERAL

_LOG = logging.getLogger(__name__)
_LAW_LEVELS = {"eu", "federal", "state", "municipal"}
_BM25_K1 = 1.5
_BM25_B = 0.75
_BM25_TITLE_BOOST = 2.0
_RRF_K = 60
_GERMAN_SUFFIXES = ("ern", "em", "en", "er", "es", "e", "n", "s")
_COMPARISON_PATTERNS = (
    re.compile(
        r"\b(?:unterschied(?:e|en|s)?|differenz(?:en)?)\s+zwischen\s+"
        r"(?P<left>.+?)\s+(?:und|sowie)\s+(?P<right>.+?)(?=[?!.;,]|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bdifference\s+between\s+(?P<left>.+?)\s+and\s+"
        r"(?P<right>.+?)(?=[?!.;,]|$)",
        re.IGNORECASE,
    ),
)
_APPLICABILITY_QUESTION_RE = re.compile(
    r"\b(?:gilt|gelten|anwend\w*|erfasst|maßgeblich|unterliegt|"
    r"appl(?:y|ies|icable)|govern\w*)\b",
    re.IGNORECASE,
)
_APPLICATION_EVENT_RE = re.compile(
    r"\b(?:bauantr[aä]g\w*|antr[aä]g\w*|eingereicht\w*|"
    r"beantragt\w*|gestellt\w*|ereign\w*|ausgeführt\w*|"
    r"application\w*|filed\w*|submitted\w*|occurred\w*|happened\w*)\b",
    re.IGNORECASE,
)
_TRANSITION_MARKER_RE = re.compile(
    r"\b(?:übergang\w*|inkrafttreten|stichtag|bestandsschutz|altfall\w*)\b",
    re.IGNORECASE,
)
_TEMPORAL_BOUNDARY_RE = re.compile(
    r"\b(?:vor|nach|bis|ab|seit|bereits|schon|früher)\b",
    re.IGNORECASE,
)
_CITATION_MENTION_RE = re.compile(
    r"(?<![\w])(?P<kind>Art\.|§)\s*(?P<number>\d+[a-z]?)",
    re.IGNORECASE,
)
_CITATION_LAW_IDS = {
    **{name.casefold(): f"de/{name.lower()}" for name in FEDERAL},
    "baybo": "by/baybo",
    "bauvorlv": "by/bauvorlv",
    "gastellv": "by/gastellv",
    "feuv": "by/feuv",
    "vstättv": "by/vstaettv",
    "vkv": "by/vkv",
    "bayvkv": "by/vkv",
    "baydschg": "by/baydschg",
    "baynatschg": "by/baynatschg",
    "baywg": "by/baywg",
    "baylplg": "by/baylplg",
    "baystrwg": "by/baystrwg",
    "bayvwvfg": "by/bayvwvfg",
    "baunvo": "de/baunvo",
    "stpls": "by-passau/stpls",
    "stellplatzsatzung": "by-passau/stpls",
    "werbeanlagensatzung": "by-passau/werbeanlagen",
    "stadtbildsatzung": "by-passau/stadtbild",
}
_CITATION_LAW_NAMES = "|".join(
    re.escape(name) for name in sorted(_CITATION_LAW_IDS, key=len, reverse=True)
)
_CITATION_ONLY_RE = re.compile(
    rf"^\s*(?:"
    rf"(?P<law_before>{_CITATION_LAW_NAMES})\s+"
    rf"(?P<kind_before>Art\.|§)\s*(?P<number_before>\d+[a-z]?)"
    rf"(?P<details_before>(?:\s*(?:Abs\.|Satz|Nr\.|Ziffer)\s*\d+[a-z]?)*)"
    rf"|(?P<kind_after>Art\.|§)\s*(?P<number_after>\d+[a-z]?)"
    rf"(?P<details_after>(?:\s*(?:Abs\.|Satz|Nr\.|Ziffer)\s*\d+[a-z]?)*)"
    rf"\s+(?P<law_after>{_CITATION_LAW_NAMES})"
    rf")\s*[.!?]?\s*$",
    re.IGNORECASE,
)
# Legacy Passau imports flagged publication-based estimates as verified.
_DATE_VERIFIED = """(pv.effective_date_verified AND NOT (
    starts_with(pv.provision_id, 'by-passau/') AND pv.valid_from IS NOT DISTINCT FROM pv.source_published_on
)) AS effective_date_verified"""
_VERSION_COLUMNS = f"""
    pv.version_id,
    pv.provision_id,
    pv.text,
    pv.valid_from,
    pv.valid_to,
    pv.source_published_on,
    {_DATE_VERIFIED},
    pv.content_hash,
    pv.source_url,
    p.geographically_restricted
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
    geographically_restricted: bool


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
    chunk_id: str
    citation: str
    chunk_type: str
    chunk_label: str | None
    version_id: str
    text: str
    parent_text: str
    valid_from: date
    valid_to: date | None
    effective_date_verified: bool
    source_url: str
    geographically_restricted: bool
    rank: float
    originating_hit: str | None
    edge_type: str | None
    citation_fallback: NotRequired[str]


class HybridSearchDetails(TypedDict):
    results: list[SearchResult]
    dense_status: Literal["available", "partial", "degraded", "missing_corpus", "citation_lookup"]
    eligible_chunks: int
    embedded_chunks: int
    notice: str | None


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
    effective_date_verified: bool
    source_url: str
    rank: float
    enabling_references: list[dict[str, str | None]]


class ProvisionMetadata(TypedDict):
    law_id: str
    law_name: str
    provision_id: str
    article_number: str
    title: str | None


class CitationCheckResult(TypedDict):
    provision_id: str
    as_of: date
    valid_on_date: bool | None
    version: VersionRecord | None
    changed_after: bool | None
    later_versions: list[VersionRecord]
    claim_support_assessment: Literal["not_assessed"]
    coverage_status: Literal["missing_version", "unverified_date", "verified_date"]


class DenseSearchUnavailableError(RuntimeError):
    """Compatibility exception for callers requiring a dense-only search."""

    code: Literal["dense_unavailable"] = "dense_unavailable"


def database_conninfo() -> str:
    """Return a safely escaped connection string from PG* settings or DATABASE_URL."""
    pg_parameters = ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER")
    if all(os.environ.get(name) for name in pg_parameters):
        return make_conninfo(
            host=os.environ["PGHOST"],
            port=os.environ["PGPORT"],
            dbname=os.environ["PGDATABASE"],
            user=os.environ["PGUSER"],
            password=os.environ.get("PGPASSWORD", ""),
        )

    database_url = os.environ.get("DATABASE_URL")
    if database_url:
        return database_url
    return make_conninfo(
        host=os.environ.get("PGHOST", "localhost"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("PGDATABASE", "baurecht"),
        user=os.environ.get("PGUSER", "baurecht"),
        password=os.environ.get("PGPASSWORD", "baurecht"),
    )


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
        FROM provision_versions AS pv
        JOIN provisions AS p ON p.id = pv.provision_id
        WHERE pv.provision_id = %s
          AND pv.valid_from <= %s
          AND (pv.valid_to IS NULL OR pv.valid_to >= %s)
        """,
        (provision_id, as_of, as_of),
    ).fetchone()
    return _version_from_row(row)


def get_norm_record(provision_id: str, as_of: date | str) -> VersionRecord | None:
    """Return a version and its citation metadata on the requested date."""
    effective_date = _as_date(as_of)
    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        return _get_version(connection, provision_id, effective_date)


def get_norm(provision_id: str, as_of: date | str) -> str | None:
    """Return the text of a provision that was valid on the requested date."""
    version = get_norm_record(provision_id, as_of)
    return version["text"] if version is not None else None


def list_versions(provision_id: str) -> list[VersionRecord]:
    """Return every stored version of a provision, oldest first."""
    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        rows = connection.execute(
            f"""
            SELECT {_VERSION_COLUMNS}
            FROM provision_versions AS pv
            JOIN provisions AS p ON p.id = pv.provision_id
            WHERE pv.provision_id = %s
            ORDER BY pv.valid_from, pv.version_id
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
    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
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


def _normalize_token(token: str) -> str:
    if len(token) < 5:
        return token
    for suffix in _GERMAN_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 4:
            return token[: -len(suffix)]
    return token


def _tokens(text: str) -> list[str]:
    return [
        _normalize_token(token)
        for token in re.findall(r"[^\W_]+", text.casefold(), flags=re.UNICODE)
    ]


def _document_tokens(document: dict) -> list[str]:
    law_name = document.get("law_name", "")
    citation_kind = "Art." if law_name.casefold() == "baybo" else "§"
    metadata = " ".join(
        (
            law_name,
            citation_kind,
            str(document.get("article_number", "")),
            str(document.get("citation", "")),
            str(document.get("chunk_label") or ""),
            document.get("title") or "",
        )
    )
    return _tokens(f"{document['text']} {metadata}")


def _bm25_scores(query: str, documents: list[dict]) -> list[tuple[float, dict]]:
    query_terms = set(_tokens(query))
    if not query_terms or not documents:
        return []

    tokenized = [
        (
            document,
            _document_tokens(document),
            set(_tokens(document.get("title") or "")),
        )
        for document in documents
    ]
    average_length = sum(len(tokens) for _, tokens, _ in tokenized) / len(tokenized)
    if average_length == 0:
        return []

    document_frequencies: Counter[str] = Counter()
    term_frequencies: list[Counter[str]] = []
    for _, tokens, _ in tokenized:
        frequencies = Counter(tokens)
        term_frequencies.append(frequencies)
        document_frequencies.update(query_terms.intersection(frequencies))

    scored: list[tuple[float, dict]] = []
    corpus_size = len(tokenized)
    for (document, tokens, heading_tokens), frequencies in zip(
        tokenized, term_frequencies
    ):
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
            if term in heading_tokens:
                score += _BM25_TITLE_BOOST * inverse_document_frequency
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
    """Search versioned legal passages with BM25 lexical ranking."""
    query = query.strip()
    if not query:
        raise ValueError("Search query must not be empty")
    if limit < 1:
        raise ValueError("Search limit must be positive")
    _validate_level(level)
    conditions: list[str] = []
    cte_params: list[object] = []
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
        recursive_cte = """WITH RECURSIVE place_scope(id) AS (
            SELECT id FROM places WHERE id = %s
            UNION ALL
            SELECT parent.parent_id
            FROM places AS parent
            JOIN place_scope AS scope ON parent.id = scope.id
            WHERE parent.parent_id IS NOT NULL
        )"""
        cte_params.append(place)
        conditions.append("l.place_id IN (SELECT id FROM place_scope)")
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
            p.geographically_restricted,
            c.chunk_id,
            c.citation,
            c.chunk_type,
            c.chunk_label,
            pv.version_id,
            c.text,
            pv.text AS parent_text,
            pv.valid_from,
            pv.valid_to,
            {_DATE_VERIFIED},
            pv.source_url
        FROM provision_chunks AS c
        JOIN provision_versions AS pv ON pv.version_id = c.version_id
        JOIN provisions AS p ON p.id = pv.provision_id
        JOIN laws AS l ON l.id = p.law_id
        WHERE {" AND ".join(conditions) if conditions else "TRUE"}
    """

    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        if place is not None:
            _validate_place(connection, place)
        rows = connection.execute(sql, [*cte_params, *params]).fetchall()
    return [
        SearchResult(
            **document,
            rank=score,
            originating_hit=None,
            edge_type=None,
        )
        for score, document in _bm25_scores(query, rows)[:limit]
    ]


def _place_scope_sql(place: str | None) -> tuple[str, list[object]]:
    if place is None:
        return "", []
    return (
        """WITH RECURSIVE place_scope(id) AS (
            SELECT id FROM places WHERE id = %s
            UNION ALL
            SELECT parent.parent_id
            FROM places AS parent
            JOIN place_scope AS scope ON parent.id = scope.id
            WHERE parent.parent_id IS NOT NULL
        )""",
        [place],
    )


def _passage_coverage(
    as_of: date | str | None,
    place: str | None,
    level: str | None,
) -> tuple[int, int]:
    _validate_level(level)
    cte, cte_params = _place_scope_sql(place)
    conditions: list[str] = []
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
        conditions.append("l.place_id IN (SELECT id FROM place_scope)")
    with psycopg.connect(database_conninfo()) as connection:
        if place is not None:
            _validate_place(connection, place)
        eligible, embedded = connection.execute(
            f"""
            {cte}
            SELECT count(*), count(embedding.passage_id)
            FROM provision_chunks AS c
            JOIN provision_versions AS pv ON pv.version_id = c.version_id
            JOIN provisions AS p ON p.id = pv.provision_id
            JOIN laws AS l ON l.id = p.law_id
            LEFT JOIN passage_embeddings AS embedding
              ON embedding.passage_id = c.chunk_id
             AND embedding.model_id = %s
            WHERE {" AND ".join(conditions) if conditions else "TRUE"}
            """,
            [*cte_params, MODEL_ID, *params],
        ).fetchone()
    return int(eligible), int(embedded)


def temporal_coverage_gaps(as_of: date, place: str | None, level: str | None) -> list[dict]:
    """Report provisions without a stored version, not conclusions about legal validity."""
    _validate_level(level)
    cte, params = _place_scope_sql(place)
    filters = []
    if place is not None:
        filters.append("l.place_id IN (SELECT id FROM place_scope)")
    if level is not None:
        filters.append("l.level = %s")
        params.append(level)
    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        rows = connection.execute(
            f"""{cte}
            SELECT l.id AS law_id, count(*) AS provisions_with_gaps
            FROM provisions p JOIN laws l ON l.id = p.law_id
            WHERE {" AND ".join(filters) + " AND " if filters else ""}
              EXISTS (SELECT 1 FROM provision_versions v WHERE v.provision_id=p.id)
              AND NOT EXISTS (SELECT 1 FROM provision_versions v WHERE v.provision_id=p.id
                              AND v.valid_from <= %s AND (v.valid_to IS NULL OR v.valid_to >= %s))
            GROUP BY l.id ORDER BY l.id""",
            [*params, as_of, as_of],
        ).fetchall()
    return [dict(row) for row in rows]


def search_law_dense(
    query: str,
    as_of: date | str | None = None,
    place: str | None = None,
    level: str | None = None,
    limit: int = 10,
) -> list[SearchResult]:
    """Search passage embeddings with BGE-M3 cosine similarity."""
    query = query.strip()
    if not query:
        raise ValueError("Search query must not be empty")
    if limit < 1:
        raise ValueError("Search limit must be positive")
    _validate_level(level)
    eligible, embedded = _passage_coverage(as_of, place, level)
    if eligible == 0 or embedded == 0:
        return []

    query_vector = vector_literal(encode_texts([query])[0])
    cte, cte_params = _place_scope_sql(place)
    conditions = ["embedding.model_id = %s"]
    filter_params: list[object] = [MODEL_ID]
    if as_of is not None:
        effective_date = _as_date(as_of)
        conditions.extend(
            ["pv.valid_from <= %s", "(pv.valid_to IS NULL OR pv.valid_to >= %s)"]
        )
        filter_params.extend([effective_date, effective_date])
    if level is not None:
        conditions.append("l.level = %s")
        filter_params.append(level)
    if place is not None:
        conditions.append("l.place_id IN (SELECT id FROM place_scope)")

    sql = f"""
        {cte}
        SELECT
            l.id AS law_id,
            l.short_name AS law_name,
            l.level,
            p.id AS provision_id,
            p.article_number,
            p.title,
            p.geographically_restricted,
            c.chunk_id,
            c.citation,
            c.chunk_type,
            c.chunk_label,
            pv.version_id,
            c.text,
            pv.text AS parent_text,
            pv.valid_from,
            pv.valid_to,
            {_DATE_VERIFIED},
            pv.source_url,
            1 - (embedding.embedding <=> %s::vector) AS rank
        FROM passage_embeddings AS embedding
        JOIN provision_chunks AS c ON c.chunk_id = embedding.passage_id
        JOIN provision_versions AS pv ON pv.version_id = c.version_id
        JOIN provisions AS p ON p.id = pv.provision_id
        JOIN laws AS l ON l.id = p.law_id
        WHERE {" AND ".join(conditions)}
        ORDER BY embedding.embedding <=> %s::vector, pv.version_id, c.ordinal
        LIMIT %s
    """
    params = [
        *cte_params,
        query_vector,
        *filter_params,
        query_vector,
        limit,
    ]
    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        if place is not None:
            _validate_place(connection, place)
        rows = connection.execute(sql, params).fetchall()
    return [
        SearchResult(
            **{key: value for key, value in row.items() if key != "rank"},
            rank=float(row["rank"]),
            originating_hit=None,
            edge_type=None,
        )
        for row in rows
    ]


def citation_law_id(match: re.Match[str]) -> str:
    law_name = (match.group("law_before") or match.group("law_after")).casefold()
    kind = match.group("kind_before") or match.group("kind_after")
    law_id = _CITATION_LAW_IDS[law_name]
    article_laws = {"by/baybo", "by/baydschg", "by/baynatschg", "by/baywg",
                    "by/baylplg", "by/baystrwg", "by/bayvwvfg"}
    if (kind.casefold() == "art.") != (law_id in article_laws):
        raise ValueError("Citation marker does not match the law.")
    return law_id


def _search_exact_citation(
    query: str,
    as_of: date,
    place: str | None,
    level: str | None,
    limit: int,
) -> list[SearchResult] | None:
    match = _CITATION_ONLY_RE.fullmatch(query)
    if match is None:
        return None

    law_id = citation_law_id(match)
    number = match.group("number_before") or match.group("number_after")
    details = match.group("details_before") or match.group("details_after") or ""

    cte, cte_params = _place_scope_sql(place)
    conditions = [
        "p.law_id = %s",
        "lower(p.article_number) = lower(%s)",
        "pv.valid_from <= %s",
        "(pv.valid_to IS NULL OR pv.valid_to >= %s)",
    ]
    params: list[object] = [law_id, number, as_of, as_of]
    if level is not None:
        conditions.append("l.level = %s")
        params.append(level)
    if place is not None:
        conditions.append("l.place_id IN (SELECT id FROM place_scope)")

    paragraph = re.search(r"Abs\.\s*(\d+[a-z]?)", details, re.IGNORECASE)
    item = re.search(r"(?:Nr\.|Ziffer)\s*(\d+[a-z]?)", details, re.IGNORECASE)
    if paragraph:
        conditions.append("starts_with(c.chunk_label || ' ', %s)")
        params.append(f"Abs. {paragraph.group(1).casefold()} ")
    fallback_conditions = conditions.copy()
    fallback_params = params.copy()
    if item:
        conditions.append("(' ' || c.chunk_label) LIKE %s")
        params.append(f"% Nr. {item.group(1).casefold()}")

    select_sql = f"""
        {cte}
        SELECT
            l.id AS law_id,
            l.short_name AS law_name,
            l.level,
            p.id AS provision_id,
            p.article_number,
            p.title,
            p.geographically_restricted,
            c.chunk_id,
            c.citation,
            c.chunk_type,
            c.chunk_label,
            pv.version_id,
            c.text,
            pv.text AS parent_text,
            pv.valid_from,
            pv.valid_to,
            {_DATE_VERIFIED},
            pv.source_url
        FROM provision_chunks AS c
        JOIN provision_versions AS pv ON pv.version_id = c.version_id
        JOIN provisions AS p ON p.id = pv.provision_id
        JOIN laws AS l ON l.id = p.law_id
        WHERE {{conditions}}
        ORDER BY c.ordinal
        LIMIT %s
    """
    citation_fallback = None
    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        if place is not None:
            _validate_place(connection, place)
        rows = connection.execute(
            select_sql.format(conditions=" AND ".join(conditions)),
            [*cte_params, *params, limit],
        ).fetchall()
        if not rows and paragraph and item:
            fallback_conditions.extend(
                ["c.chunk_type = 'paragraph'", "c.chunk_label = %s"]
            )
            fallback_params.append(f"Abs. {paragraph.group(1).casefold()}")
            rows = connection.execute(
                select_sql.format(conditions=" AND ".join(fallback_conditions)),
                [*cte_params, *fallback_params, limit],
            ).fetchall()
            if rows:
                citation_fallback = (
                    f"Nr. {item.group(1)} is not available as a standalone passage; "
                    f"showing the containing paragraph (Abs. {paragraph.group(1)})."
                )

    results = []
    for row in rows:
        result = SearchResult(
            **row,
            rank=1.0,
            originating_hit=None,
            edge_type=None,
        )
        if citation_fallback:
            result["citation_fallback"] = citation_fallback
        results.append(result)
    return results


def _expand_graph_candidates(
    hits: list[SearchResult],
    as_of: date,
    place: str | None,
    level: str | None,
    limit: int,
    include_incoming: bool = False,
) -> list[SearchResult]:
    if not hits:
        return []
    cte, cte_params = _place_scope_sql(place)
    hit_values = ", ".join(["(%s, %s, %s, %s)"] * len(hits))
    hit_params: list[object] = []
    for hit in hits:
        hit_params.extend(
            [
                hit["version_id"],
                hit["provision_id"],
                hit["law_id"],
                hit["citation"],
            ]
        )
    conditions = [
        "linked.edge_type IN ('refers_to', 'based_on')",
        "pv.valid_from <= %s",
        "(pv.valid_to IS NULL OR pv.valid_to >= %s)",
    ]
    params: list[object] = [as_of, as_of]
    if level is not None:
        conditions.append("l.level = %s")
        params.append(level)
    if place is not None:
        conditions.append("l.place_id IN (SELECT id FROM place_scope)")

    cte_prefix = f"{cte}, " if cte else "WITH "
    incoming_links = ""
    incoming_params: list[object] = []
    if include_incoming:
        incoming_links = """
            UNION ALL
            SELECT
                hit.citation,
                edge.edge_type,
                edge.id,
                referrer.provision_id,
                NULL::text,
                0
            FROM hits AS hit
            JOIN graph_edges AS edge
              ON edge.edge_type = 'refers_to'
             AND edge.target_id = hit.provision_id
            JOIN provision_versions AS referrer
              ON referrer.version_id = edge.source_id
             AND referrer.valid_from <= %s
             AND (referrer.valid_to IS NULL OR referrer.valid_to >= %s)
        """
        incoming_params.extend([as_of, as_of])

    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        if place is not None:
            _validate_place(connection, place)
        rows = connection.execute(
            f"""
            {cte_prefix}
            hits(version_id, provision_id, law_id, citation) AS (
                VALUES {hit_values}
            ),
            linked(
                originating_hit, edge_type, edge_id, linked_provision_id,
                linked_law_id, link_priority
            ) AS (
                SELECT
                    hit.citation,
                    edge.edge_type,
                    edge.id,
                    edge.target_id,
                    NULL::text,
                    1
                FROM hits AS hit
                JOIN graph_edges AS edge
                  ON edge.source_id IN (hit.version_id, hit.provision_id, hit.law_id)
                WHERE edge.edge_type = 'refers_to'
                   OR (edge.edge_type = 'based_on' AND edge.verified IS TRUE)

                UNION ALL

                SELECT
                    hit.citation,
                    edge.edge_type,
                    edge.id,
                    NULL::text,
                    edge.source_id,
                    1
                FROM hits AS hit
                JOIN graph_edges AS edge
                  ON edge.edge_type = 'based_on'
                 AND edge.verified IS TRUE
                 AND edge.target_id = hit.provision_id

                {incoming_links}
            )
            SELECT
                l.id AS law_id,
                l.short_name AS law_name,
                l.level,
                p.id AS provision_id,
                p.article_number,
                p.title,
                p.geographically_restricted,
                c.chunk_id,
                c.citation,
                c.chunk_type,
                c.chunk_label,
                pv.version_id,
                c.text,
                pv.text AS parent_text,
                pv.valid_from,
                pv.valid_to,
                {_DATE_VERIFIED},
                pv.source_url,
                linked.originating_hit,
                linked.edge_type
            FROM linked
            JOIN provisions AS p
              ON p.id = linked.linked_provision_id
              OR (
                  linked.linked_law_id IS NOT NULL
                  AND p.law_id = linked.linked_law_id
              )
            JOIN provision_versions AS pv ON pv.provision_id = p.id
            JOIN provision_chunks AS c ON c.version_id = pv.version_id
            JOIN laws AS l ON l.id = p.law_id
            WHERE {" AND ".join(conditions)}
            ORDER BY linked.link_priority, linked.edge_id, c.ordinal
            LIMIT %s
            """,
            [*cte_params, *hit_params, *incoming_params, *params, limit],
        ).fetchall()
    return [
        SearchResult(
            **row,
            rank=0.0,
        )
        for row in rows
    ]


_RELEVANCE_STOPWORDS = {
    "aber", "als", "am", "an", "auch", "auf", "aus", "bei", "bis", "dabei",
    "damit", "das", "dass", "dem", "den", "der", "des", "die", "dies", "diese",
    "ein", "eine", "einem", "einer", "eines", "für", "hat", "haben", "im", "in", "ist",
    "kann", "mit", "nach", "nicht", "oder", "sich", "sie", "sind", "so", "über",
    "und", "unter", "vom", "von", "vor", "was", "wenn", "wie", "wird", "zu",
    "zum", "zur", "art", "abs", "nr", "baybo", "baunvo", "stpls",
}


def _permit_phrase(query: str) -> str:
    """Include the statutory term for projects exempt from permit procedures."""
    words = set(_tokens(query))
    if words & {"genehmigungsfrei", "genehmigungspflichtig"} or (
        "baugenehmigung" in words and words & {"brauch", "benötig", "erforderlich", "nötig", "muss"}
    ):
        return "verfahrensfreie bauvorhaben"
    return ""


def _relevance_terms(query: str) -> set[str]:
    return {
        token
        for token in _tokens(query)
        if len(token) > 1 and not token.isdigit() and token not in _RELEVANCE_STOPWORDS
    }


def _comparison_queries(query: str) -> tuple[str, str] | None:
    for pattern in _COMPARISON_PATTERNS:
        match = pattern.search(query)
        if match is None:
            continue
        sides = []
        for side in (match.group("left"), match.group("right")):
            terms = [
                term
                for term in _tokens(side)
                if term not in _RELEVANCE_STOPWORDS and not term.isdigit()
            ]
            if not terms:
                break
            sides.append(" ".join(terms))
        if len(sides) == 2 and sides[0] != sides[1]:
            return sides[0], sides[1]
    return None


def _is_temporal_applicability_query(
    query: str,
    as_of: date,
    event_period: tuple[date, date] | None,
) -> bool:
    return bool(
        event_period
        and event_period[1] < as_of
        and _APPLICABILITY_QUESTION_RE.search(query)
        and _APPLICATION_EVENT_RE.search(query)
    )


def _citation_mentions(text: str) -> set[tuple[str, str]]:
    return {
        (match.group("kind").casefold(), match.group("number").casefold())
        for match in _CITATION_MENTION_RE.finditer(text)
    }


def _rerank_candidates(
    query: str,
    candidates: list[SearchResult],
    limit: int,
    comparison_queries: tuple[str, str] | None = None,
    as_of: date | None = None,
    event_period: tuple[date, date] | None = None,
    trace: dict | None = None,
    disabled_features: frozenset[str] = frozenset(),
) -> list[SearchResult]:
    unknown_features = disabled_features - {
        "coverage", "bm25", "dense", "transition_bonus", "heading_bonus", "filter"
    }
    if unknown_features:
        raise ValueError(f"Unknown reranking features: {sorted(unknown_features)}")
    if not candidates:
        return []
    terms = _relevance_terms(query)
    phrase = _permit_phrase(query)
    query_citations = _citation_mentions(query)
    temporal_applicability = bool(
        as_of and _is_temporal_applicability_query(query, as_of, event_period)
    )
    bm25_scores = {
        document["chunk_id"]: score
        for score, document in _bm25_scores(query, [dict(item) for item in candidates])
    }
    max_bm25 = max(bm25_scores.values(), default=0.0)
    reranked: list[tuple[float, SearchResult, bool]] = []
    transition_chunks: set[str] = set()
    for candidate in candidates:
        passage_terms = set(_tokens(candidate["text"] + " " + (candidate["title"] or "")))
        matched = len(terms.intersection(passage_terms))
        coverage = matched / len(terms) if terms else 0.0
        dense_similarity = float(candidate.get("_dense_similarity", 0.0))
        normalized_bm25 = (
            bm25_scores.get(candidate["chunk_id"], 0.0) / max_bm25
            if max_bm25
            else 0.0
        )
        relevance_score = (
            (0 if "coverage" in disabled_features else 0.55 * coverage)
            + (0 if "bm25" in disabled_features else 0.25 * normalized_bm25)
            + (0 if "dense" in disabled_features else 0.20 * dense_similarity)
        )
        lexical_relevant = (
            matched >= (2 if len(terms) > 2 else 1)
            and coverage >= 0.15
        )
        transition_relevant = False
        if temporal_applicability:
            transition_text = " ".join(
                (candidate.get("title") or "", candidate["text"])
            )
            mentions_named_rule = bool(
                query_citations.intersection(_citation_mentions(transition_text))
            )
            has_transition_language = bool(
                _TRANSITION_MARKER_RE.search(transition_text)
                or (
                    _APPLICATION_EVENT_RE.search(transition_text)
                    and _TEMPORAL_BOUNDARY_RE.search(transition_text)
                )
            )
            transition_relevant = bool(
                mentions_named_rule and has_transition_language
            )
        if transition_relevant and "transition_bonus" not in disabled_features:
            relevance_score += 0.6
            transition_chunks.add(candidate["chunk_id"])
        # A mention in a condition (including negation) is not a subject heading.
        phrase_match = bool(phrase and re.match(
            rf"^(?:Art\.|§)\s*\d+[a-z]?\s+{re.escape(phrase)}\b",
            candidate["text"], re.IGNORECASE,
        ))
        if phrase_match and "heading_bonus" not in disabled_features:
            relevance_score += 0.55
        relevant = (
            "filter" in disabled_features or phrase_match or lexical_relevant
            or dense_similarity >= 0.68 or transition_relevant
        )
        reranked.append((relevance_score, candidate, relevant))
        if trace is not None:
            trace.setdefault("rerank", {})[candidate["chunk_id"]] = {
                "score": relevance_score, "matched": sorted(terms & passage_terms),
                "coverage": coverage, "dense": dense_similarity, "bm25": normalized_bm25,
                "bm25_raw": bm25_scores.get(candidate["chunk_id"], 0.0),
                "fusion_score": candidate.get("_fusion_score", 0.0),
                "phrase_match": phrase_match, "transition_relevant": transition_relevant,
                "lexical_relevant": lexical_relevant,
                "thresholds": {"minimum_matches": 2 if len(terms) > 2 else 1,
                               "coverage": 0.15, "dense": 0.68},
                "bonuses": {"heading": 0.55 if phrase_match and "heading_bonus" not in disabled_features else 0,
                            "transition": 0.6 if transition_relevant and "transition_bonus" not in disabled_features else 0},
                "disabled_features": sorted(disabled_features),
                "decision": "below threshold" if not relevant else "outside limit",
            }

    ordered = sorted(
        (item for item in reranked if item[2]),
        key=lambda item: (
            -item[0],
            item[1]["law_id"],
            item[1]["article_number"],
            item[1]["chunk_id"],
        ),
    )
    if temporal_applicability and transition_chunks:
        primary = next(
            item
            for item in ordered
            if item[1]["chunk_id"] in transition_chunks
        )
        context_citation = primary[1].get("originating_hit")
        context = next(
            (
                item
                for item in reranked
                if query_citations.intersection(
                    _citation_mentions(item[1]["citation"])
                )
                and item[1]["chunk_id"] != primary[1]["chunk_id"]
                and item[1]["provision_id"] != primary[1]["provision_id"]
            ),
            None,
        )
        if context is None and context_citation and query_citations.intersection(
            _citation_mentions(context_citation)
        ):
            context = next(
                (
                    item
                    for item in reranked
                    if item[1]["citation"] == context_citation
                    and item[1]["chunk_id"] != primary[1]["chunk_id"]
                ),
                None,
            )
        prioritized = [primary]
        if context is not None:
            prioritized.append(context)
        prioritized_chunks = {item[1]["chunk_id"] for item in prioritized}
        ordered = prioritized + [
            item for item in ordered if item[1]["chunk_id"] not in prioritized_chunks
        ]
    if comparison_queries:
        preferred: list[tuple[float, SearchResult, bool]] = []
        preferred_chunks: set[str] = set()
        preferred_provisions: set[str] = set()
        for side in comparison_queries:
            side_terms = _relevance_terms(side)

            def side_score(
                item: tuple[float, SearchResult, bool],
                side_terms: set[str] = side_terms,
            ) -> tuple[int, int, float, str]:
                score, candidate, _ = item
                heading_terms = set(_tokens(candidate["title"] or ""))
                passage_terms = set(_tokens(candidate["text"]))
                return (
                    len(side_terms.intersection(heading_terms)),
                    len(side_terms.intersection(passage_terms)),
                    score,
                    candidate["chunk_id"],
                )

            side_candidates = [
                item
                for item in ordered
                if side_terms.intersection(
                    set(_tokens(item[1]["title"] or ""))
                    | set(_tokens(item[1]["text"]))
                )
            ]
            side_candidates.sort(
                key=lambda item: (
                    -side_score(item)[0],
                    -side_score(item)[1],
                    -side_score(item)[2],
                    side_score(item)[3],
                )
            )
            available = [
                item
                for item in side_candidates
                if item[1]["chunk_id"] not in preferred_chunks
            ]
            distinct_provision = next(
                (
                    item
                    for item in available
                    if item[1]["provision_id"] not in preferred_provisions
                ),
                None,
            )
            choice = distinct_provision or next(iter(available), None)
            if choice is not None:
                preferred.append(choice)
                preferred_chunks.add(choice[1]["chunk_id"])
                preferred_provisions.add(choice[1]["provision_id"])
        ordered = preferred + [
            item for item in ordered if item[1]["chunk_id"] not in preferred_chunks
        ]
    output: list[SearchResult] = []
    for score, candidate, _relevant in ordered[:limit]:
        clean = {
            key: value
            for key, value in candidate.items()
            if not key.startswith("_")
        }
        clean["rank"] = score
        output.append(SearchResult(**clean))
        if trace is not None:
            trace["rerank"][candidate["chunk_id"]]["decision"] = "selected"
    return output


def search_law_hybrid_detailed(
    query: str,
    as_of: date | str | None = None,
    place: str | None = None,
    level: str | None = None,
    limit: int = 5,
    event_period: tuple[date, date] | None = None,
    trace: dict | None = None,
    *,
    use_graph: bool = True,
    use_reranker: bool = True,
    disabled_rerank_features: frozenset[str] = frozenset(),
) -> HybridSearchDetails:
    """Fuse keyword and BGE-M3 passage rankings, expand, and relevance-rerank."""
    started = perf_counter()
    if trace is not None:
        trace.clear()
        trace.update(original=query, normalized=query.strip(), place=place, level=level,
                     terms=sorted(_relevance_terms(query)), citations=sorted(_citation_mentions(query)))
    query = query.strip()
    if not query:
        raise ValueError("Search query must not be empty")
    if limit < 1:
        raise ValueError("Search limit must be positive")
    _validate_level(level)
    effective_date = _as_date(as_of) if as_of is not None else date.today()
    eligible, embedded = _passage_coverage(effective_date, place, level)

    exact = _search_exact_citation(query, effective_date, place, level, limit)
    if trace is not None:
        trace.update(as_of=effective_date.isoformat(), eligible=eligible, embedded=embedded,
                     lookup_seconds=perf_counter() - started,
                     intent="citation" if exact is not None else "search",
                     final=[r["chunk_id"] for r in exact or []])
    if exact is not None:
        status: Literal[
            "available", "partial", "degraded", "missing_corpus", "citation_lookup"
        ] = "citation_lookup" if eligible else "missing_corpus"
        return {
            "results": exact,
            "dense_status": status,
            "eligible_chunks": eligible,
            "embedded_chunks": embedded,
            "notice": None if eligible else "No corpus passages are available for this date and jurisdiction.",
        }

    if eligible == 0:
        return {
            "results": [],
            "dense_status": "missing_corpus",
            "eligible_chunks": 0,
            "embedded_chunks": 0,
            "notice": "No corpus passages are available for this date and jurisdiction.",
        }

    candidate_limit = max(limit * 8, 60)
    temporal_applicability = _is_temporal_applicability_query(
        query, effective_date, event_period
    )
    comparison_queries = _comparison_queries(query)
    retrieval_queries = (query, *(comparison_queries or ()))
    fused: dict[str, SearchResult] = {}
    fusion_scores: Counter[str] = Counter()
    dense_similarities: dict[str, float] = {}
    side_fusion_scores: list[Counter[str]] = []
    dense_error: Exception | None = None
    for query_index, retrieval_query in enumerate(retrieval_queries):
        before = perf_counter()
        lexical_query = (retrieval_query + " " + _permit_phrase(retrieval_query)).strip()
        lexical_results = search_law(
            lexical_query,
            effective_date,
            place=place,
            level=level,
            limit=candidate_limit,
        )
        after_lexical = perf_counter()
        dense_results: list[SearchResult] = []
        if embedded:
            try:
                dense_results = search_law_dense(
                    retrieval_query,
                    effective_date,
                    place=place,
                    level=level,
                    limit=candidate_limit,
                )
            except (ImportError, OSError, ValueError, RuntimeError, psycopg.Error) as exc:
                dense_error = dense_error or exc
                _LOG.warning(
                    "BGE-M3 passage retrieval failed for query %r; "
                    "continuing with keyword and graph search: %s",
                    retrieval_query,
                    exc,
                    exc_info=True,
                )

        if trace is not None:
            trace.setdefault("queries", []).append({
                "query": retrieval_query, "lexical_query": lexical_query, "limit": candidate_limit,
                "bm25_seconds": after_lexical - before, "dense_seconds": perf_counter() - after_lexical,
                "bm25": [(r["chunk_id"], r["rank"]) for r in lexical_results],
                "dense": [(r["chunk_id"], r["rank"]) for r in dense_results],
            })
        query_fusion_scores: Counter[str] = Counter()
        for results in (lexical_results, dense_results):
            for rank, result in enumerate(results, start=1):
                chunk_id = result["chunk_id"]
                reciprocal_rank = 1 / (_RRF_K + rank)
                query_fusion_scores[chunk_id] += reciprocal_rank
                fusion_scores[chunk_id] += reciprocal_rank
                fused.setdefault(chunk_id, result)
        for result in dense_results:
            chunk_id = result["chunk_id"]
            dense_similarities[chunk_id] = max(
                dense_similarities.get(chunk_id, 0.0), result["rank"]
            )
        if query_index:
            side_fusion_scores.append(query_fusion_scores)

    direct = sorted(
        fused.values(),
        key=lambda result: (
            -fusion_scores[result["chunk_id"]],
            result["law_id"],
            result["article_number"],
            result["chunk_id"],
        ),
    )
    expansion_seeds = {result["chunk_id"]: result for result in direct[:5]}
    for side_scores in side_fusion_scores:
        for chunk_id, _score in side_scores.most_common(2):
            expansion_seeds.setdefault(chunk_id, fused[chunk_id])
    expansion_limit = (
        max(limit * 10, 50)
        if temporal_applicability
        else max(limit * 5, 25)
    )
    before_graph = perf_counter()
    expanded = _expand_graph_candidates(
        list(expansion_seeds.values()),
        effective_date,
        place,
        level,
        limit=expansion_limit,
        include_incoming=temporal_applicability,
    ) if use_graph else []

    candidates: dict[str, SearchResult] = {}
    query_citations = (
        _citation_mentions(query) if temporal_applicability else set()
    )
    for result in [*direct, *expanded]:
        chunk_id = result["chunk_id"]
        existing = candidates.get(chunk_id)
        result_origin_matches_query = bool(
            query_citations.intersection(
                _citation_mentions(result.get("originating_hit") or "")
            )
        )
        existing_origin_matches_query = bool(
            existing
            and query_citations.intersection(
                _citation_mentions(existing.get("originating_hit") or "")
            )
        )
        if existing is None or (
            result_origin_matches_query and not existing_origin_matches_query
        ) or (
            result.get("originating_hit") and not existing.get("originating_hit")
        ):
            candidates[chunk_id] = result
    for chunk_id, result in candidates.items():
        result["_dense_similarity"] = dense_similarities.get(chunk_id, 0.0)
        result["_fusion_score"] = fusion_scores.get(chunk_id, 0.0)

    before_rerank = perf_counter()
    if trace is not None:
        trace.update(fused=[(r["chunk_id"], fusion_scores[r["chunk_id"]]) for r in direct],
                     seeds=list(expansion_seeds), graph=[r["chunk_id"] for r in expanded],
                     temporal=temporal_applicability, graph_seconds=before_rerank - before_graph)
    if use_reranker:
        results = _rerank_candidates(
            query,
            list(candidates.values()),
            limit,
            comparison_queries=comparison_queries,
            as_of=effective_date,
            event_period=event_period,
            trace=trace,
            disabled_features=disabled_rerank_features,
        )
    else:
        results = []
        for candidate in list(candidates.values())[:limit]:
            clean = {key: value for key, value in candidate.items() if not key.startswith("_")}
            clean["rank"] = fusion_scores[candidate["chunk_id"]]
            results.append(SearchResult(**clean))
    if trace is not None:
        trace.update(final=[r["chunk_id"] for r in results], rerank_seconds=perf_counter()-before_rerank,
                     total_seconds=perf_counter()-started)
    if dense_error is not None or embedded == 0:
        dense_status: Literal[
            "available", "partial", "degraded", "missing_corpus", "citation_lookup"
        ] = "degraded"
        reason = "BGE-M3 retrieval is unavailable" if dense_error else "No eligible passages have BGE-M3 embeddings"
        notice = (
            f"{reason}; showing keyword and graph results only. "
            f"{embedded}/{eligible} eligible passages are embedded."
        )
    elif embedded < eligible:
        dense_status = "partial"
        notice = (
            f"Dense embedding coverage is partial ({embedded}/{eligible} eligible passages); "
            "unembedded passages remain searchable by keyword."
        )
    else:
        dense_status = "available"
        notice = None
    return {
        "results": results,
        "dense_status": dense_status,
        "eligible_chunks": eligible,
        "embedded_chunks": embedded,
        "notice": notice,
    }


def search_law_hybrid(
    query: str,
    as_of: date | str | None = None,
    place: str | None = None,
    level: str | None = None,
    limit: int = 5,
    event_period: tuple[date, date] | None = None,
) -> list[SearchResult]:
    """Return hybrid-ranked legal passages with reciprocal rank fusion."""
    return search_law_hybrid_detailed(
        query,
        as_of=as_of,
        place=place,
        level=level,
        limit=limit,
        event_period=event_period,
    )["results"]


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
    sql = f"""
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
            {_DATE_VERIFIED},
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
                  AND enabling.verified IS TRUE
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
    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        _validate_place(connection, place)
        rows = connection.execute(sql, params).fetchall()
    return [ApplicableLawResult(**row) for row in rows]


def list_provision_metadata(
    place: str, as_of: date | str
) -> list[ProvisionMetadata]:
    """List dated provision titles in a place hierarchy for metadata-based matching."""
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
            p.id AS provision_id,
            p.article_number,
            p.title
        FROM provisions AS p
        JOIN laws AS l ON l.id = p.law_id
        WHERE l.place_id IN (SELECT id FROM place_scope)
          AND EXISTS (
              SELECT 1
              FROM provision_versions AS pv
              WHERE pv.provision_id = p.id
                AND pv.valid_from <= %s
                AND (pv.valid_to IS NULL OR pv.valid_to >= %s)
          )
        ORDER BY l.id, p.article_number
    """
    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        _validate_place(connection, place)
        rows = connection.execute(
            sql,
            (place, effective_date, effective_date),
        ).fetchall()
    return [ProvisionMetadata(**row) for row in rows]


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
    with psycopg.connect(database_conninfo(), row_factory=dict_row) as connection:
        version = _get_version(connection, provision_id, effective_date)
        rows = connection.execute(
            f"""
            SELECT {_VERSION_COLUMNS}
            FROM provision_versions AS pv
            JOIN provisions AS p ON p.id = pv.provision_id
            WHERE pv.provision_id = %s
              AND pv.valid_from > %s
            ORDER BY pv.valid_from, pv.version_id
            """,
            (provision_id, effective_date),
        ).fetchall()
    later_versions = [VersionRecord(**row) for row in rows]
    return {
        "provision_id": provision_id,
        "as_of": effective_date,
        # An absent corpus version is not evidence that the law was invalid.
        "valid_on_date": True if version and version["effective_date_verified"] else None,
        "coverage_status": "missing_version" if version is None else (
            "verified_date" if version["effective_date_verified"] else "unverified_date"
        ),
        "version": version,
        "changed_after": bool(later_versions) if version is not None else None,
        "later_versions": later_versions,
        "claim_support_assessment": "not_assessed",
    }
