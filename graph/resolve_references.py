"""Resolve one-hop provision references for a requested date."""

from __future__ import annotations

from datetime import date
from typing import Literal, TypedDict

import psycopg

from store.queries import _DATE_VERIFIED, database_conninfo

_SOURCE_VERIFIED = _DATE_VERIFIED.replace("pv.", "source.").replace(
    " AS effective_date_verified", ""
)
_TARGET_VERIFIED = _DATE_VERIFIED.replace("pv.", "target.").replace(
    " AS effective_date_verified", ""
)


class ReferenceResolution(TypedDict):
    direction: Literal["incoming", "outgoing"]
    edge_type: str
    citation: str | None
    source_id: str
    target_id: str
    version_id: str | None
    text: str | None
    unresolved: bool
    edge_verified: bool | None
    extraction_method: str | None
    source_effective_date_verified: bool
    target_effective_date_verified: bool | None
    source_url: str | None
    target_url: str | None


def resolve_references(
    provision_id: str,
    as_of: date | str,
    direction: Literal["incoming", "outgoing", "both"] = "both",
) -> list[ReferenceResolution]:
    """Resolve direct incoming and/or outgoing citations valid on ``as_of``."""
    effective_date = date.fromisoformat(as_of) if isinstance(as_of, str) else as_of
    if direction not in ("incoming", "outgoing", "both"):
        raise ValueError(f"Unknown reference direction: {direction}")

    database_url = database_conninfo()
    with psycopg.connect(database_url) as connection:
        exists = connection.execute(
            f"""
            SELECT {_DATE_VERIFIED}, pv.source_url
            FROM provision_versions AS pv
            WHERE provision_id = %s
              AND valid_from <= %s
              AND (valid_to IS NULL OR valid_to >= %s)
            """,
            (provision_id, effective_date, effective_date),
        ).fetchone()
        if exists is None:
            return []

        references: list[ReferenceResolution] = []
        if direction in ("outgoing", "both"):
            outgoing = connection.execute(
                f"""
                SELECT
                    edge.edge_type,
                    edge.raw_citation,
                    edge.source_id,
                    edge.target_id,
                    target.version_id,
                    target.text,
                    edge.verified,
                    edge.extraction_method,
                    {_SOURCE_VERIFIED},
                    {_TARGET_VERIFIED},
                    source.source_url,
                    target.source_url
                FROM graph_edges AS edge
                JOIN provision_versions AS source
                  ON source.version_id = edge.source_id
                LEFT JOIN provision_versions AS target
                  ON target.provision_id = edge.target_id
                 AND target.valid_from <= %s
                 AND (target.valid_to IS NULL OR target.valid_to >= %s)
                WHERE source.provision_id = %s
                  AND source.valid_from <= %s
                  AND (source.valid_to IS NULL OR source.valid_to >= %s)
                  AND edge.edge_type = 'refers_to'
                ORDER BY edge.id
                """,
                (
                    effective_date,
                    effective_date,
                    provision_id,
                    effective_date,
                    effective_date,
                ),
            ).fetchall()
            references.extend(
                {
                    "direction": "outgoing",
                    "edge_type": edge_type,
                    "citation": citation,
                    "source_id": source_id,
                    "target_id": target_id,
                    "version_id": version_id,
                    "text": text,
                    "unresolved": version_id is None,
                    "edge_verified": edge_verified,
                    "extraction_method": extraction_method,
                    "source_effective_date_verified": source_verified,
                    "target_effective_date_verified": target_verified,
                    "source_url": source_url,
                    "target_url": target_url,
                }
                for (edge_type, citation, source_id, target_id, version_id, text,
                     edge_verified, extraction_method, source_verified, target_verified,
                     source_url, target_url) in outgoing
            )

        if direction in ("incoming", "both"):
            incoming = connection.execute(
                f"""
                SELECT
                    edge.edge_type,
                    edge.raw_citation,
                    edge.source_id,
                    edge.target_id,
                    source.version_id,
                    source.text,
                    edge.verified,
                    edge.extraction_method,
                    {_SOURCE_VERIFIED},
                    source.source_url
                FROM graph_edges AS edge
                JOIN provision_versions AS source
                  ON source.version_id = edge.source_id
                WHERE edge.target_id = %s
                  AND edge.edge_type = 'refers_to'
                  AND source.valid_from <= %s
                  AND (source.valid_to IS NULL OR source.valid_to >= %s)
                ORDER BY edge.id
                """,
                (provision_id, effective_date, effective_date),
            ).fetchall()
            references.extend(
                {
                    "direction": "incoming",
                    "edge_type": edge_type,
                    "citation": citation,
                    "source_id": source_id,
                    "target_id": target_id,
                    "version_id": version_id,
                    "text": text,
                    "unresolved": False,
                    "edge_verified": edge_verified,
                    "extraction_method": extraction_method,
                    "source_effective_date_verified": source_verified,
                    "target_effective_date_verified": exists[0],
                    "source_url": source_url,
                    "target_url": exists[1],
                }
                for (edge_type, citation, source_id, target_id, version_id, text,
                     edge_verified, extraction_method, source_verified, source_url) in incoming
            )

    return references
