"""Resolve one-hop provision references for a requested date."""

from __future__ import annotations

from datetime import date
from typing import Literal, TypedDict

import psycopg

from store.queries import database_conninfo


class ReferenceResolution(TypedDict):
    direction: Literal["incoming", "outgoing"]
    edge_type: str
    citation: str | None
    source_id: str
    target_id: str
    version_id: str | None
    text: str | None
    unresolved: bool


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
            """
            SELECT 1
            FROM provision_versions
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
                """
                SELECT
                    edge.edge_type,
                    edge.raw_citation,
                    edge.source_id,
                    edge.target_id,
                    target.version_id,
                    target.text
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
                }
                for edge_type, citation, source_id, target_id, version_id, text in outgoing
            )

        if direction in ("incoming", "both"):
            incoming = connection.execute(
                """
                SELECT
                    edge.edge_type,
                    edge.raw_citation,
                    edge.source_id,
                    edge.target_id,
                    source.version_id,
                    source.text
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
                }
                for edge_type, citation, source_id, target_id, version_id, text in incoming
            )

    return references
