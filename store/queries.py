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
