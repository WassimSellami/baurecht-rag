"""Typed read queries for the PostgreSQL legal knowledge store."""

import os
from datetime import date
from typing import Any

import psycopg
from psycopg.rows import dict_row

_DEFAULT_DATABASE_URL = "postgresql://baurecht:baurecht@localhost:5432/baurecht"


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", _DEFAULT_DATABASE_URL)


def get_norm(provision_id: str, as_of: date) -> dict[str, Any] | None:
    """Return the version of a provision that was valid on the requested date."""
    with psycopg.connect(_database_url(), row_factory=dict_row) as connection:
        return connection.execute(
            """
            SELECT version_id, valid_from, valid_to, text, source_url, content_hash
            FROM provision_versions
            WHERE provision_id = %s
              AND valid_from <= %s
              AND (valid_to IS NULL OR valid_to >= %s)
            """,
            (provision_id, as_of, as_of),
        ).fetchone()


def list_versions(provision_id: str) -> list[dict[str, Any]]:
    """Return all versions of a provision in validity-start order."""
    with psycopg.connect(_database_url(), row_factory=dict_row) as connection:
        return connection.execute(
            """
            SELECT version_id, valid_from, valid_to, text, source_url, content_hash,
                   source_published_on, effective_date_verified, amending_act_id,
                   supersedes_version_id
            FROM provision_versions
            WHERE provision_id = %s
            ORDER BY valid_from
            """,
            (provision_id,),
        ).fetchall()


def applicable_law(place_id: str, as_of: date) -> list[dict[str, Any]]:
    """Return in-force law versions from the place through its jurisdictional parents."""
    with psycopg.connect(_database_url(), row_factory=dict_row) as connection:
        return connection.execute(
            """
            WITH RECURSIVE place_chain AS (
                SELECT id, parent_id, level, 0 AS depth
                FROM places
                WHERE id = %s
                UNION ALL
                SELECT parent.id, parent.parent_id, parent.level, child.depth + 1
                FROM places AS parent
                JOIN place_chain AS child ON parent.id = child.parent_id
            )
            SELECT law.level, law.short_name, version.version_id,
                   version.valid_from, version.valid_to
            FROM place_chain AS place
            JOIN laws AS law ON law.place_id = place.id
            JOIN provisions AS provision ON provision.law_id = law.id
            JOIN provision_versions AS version ON version.provision_id = provision.id
            WHERE version.valid_from <= %s
              AND (version.valid_to IS NULL OR version.valid_to >= %s)
            ORDER BY place.depth, provision.article_number, version.valid_from
            """,
            (place_id, as_of, as_of),
        ).fetchall()
