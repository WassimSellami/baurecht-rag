from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import psycopg
import pytest
from psycopg import OperationalError, sql
from psycopg.conninfo import make_conninfo
from psycopg.errors import ExclusionViolation

from store.queries import applicable_law, get_norm

_DEFAULT_DATABASE_URL = "postgresql://baurecht:baurecht@localhost:5432/baurecht"
_STORE_DIRECTORY = Path(__file__).resolve().parents[1] / "store"


@pytest.fixture
def store_database(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    base_url = os.environ.get("DATABASE_URL", _DEFAULT_DATABASE_URL)
    schema_name = f"test_store_{uuid.uuid4().hex}"

    try:
        with psycopg.connect(base_url) as connection:
            connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name)))
            connection.execute(
                sql.SQL("SET search_path TO {}, public").format(sql.Identifier(schema_name))
            )
            connection.execute((_STORE_DIRECTORY / "schema.sql").read_text(encoding="utf-8"))
            connection.execute(
                (_STORE_DIRECTORY / "seed_places_and_laws.sql").read_text(encoding="utf-8")
            )
    except OperationalError:
        if "DATABASE_URL" in os.environ:
            raise
        pytest.skip(
            "PostgreSQL is unavailable; start the local Compose database to run store tests"
        )

    monkeypatch.setenv(
        "DATABASE_URL",
        make_conninfo(
            base_url,
            options=f"-c search_path={schema_name},public",
        ),
    )
    try:
        yield schema_name
    finally:
        with psycopg.connect(base_url) as connection:
            connection.execute(
                sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema_name))
            )


def _insert_version(
    connection: psycopg.Connection,
    *,
    law_id: str,
    provision_id: str,
    version_id: str,
    article_number: str,
    valid_from: date,
    valid_to: date | None,
    text: str,
    content_hash: str,
) -> None:
    connection.execute(
        """
        INSERT INTO provisions (id, law_id, article_number)
        VALUES (%s, %s, %s)
        """,
        (provision_id, law_id, article_number),
    )
    connection.execute(
        """
        INSERT INTO provision_versions (
            version_id, provision_id, text, valid_from, valid_to,
            content_hash, source_url
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            version_id,
            provision_id,
            text,
            valid_from,
            valid_to,
            content_hash,
            "https://example.test/source",
        ),
    )


def test_get_norm_returns_version_valid_on_date(store_database: str) -> None:
    with psycopg.connect(os.environ.get("DATABASE_URL", _DEFAULT_DATABASE_URL)) as connection:
        _insert_version(
            connection,
            law_id="by/baybo",
            provision_id="test/baybo/art-1",
            version_id="test/baybo/art-1/2025-01-01",
            article_number="test-1",
            valid_from=date(2025, 1, 1),
            valid_to=date(2025, 7, 31),
            text="synthetic first version",
            content_hash="test-hash-1",
        )
        connection.execute(
            """
            INSERT INTO provision_versions (
                version_id, provision_id, text, valid_from, content_hash, source_url
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                "test/baybo/art-1/2025-08-01",
                "test/baybo/art-1",
                "synthetic second version",
                date(2025, 8, 1),
                "test-hash-2",
                "https://example.test/source",
            ),
        )

    result = get_norm("test/baybo/art-1", date(2025, 8, 1))

    assert result == {
        "version_id": "test/baybo/art-1/2025-08-01",
        "valid_from": date(2025, 8, 1),
        "valid_to": None,
        "text": "synthetic second version",
        "source_url": "https://example.test/source",
        "content_hash": "test-hash-2",
    }


def test_overlapping_versions_raise_exclusion_violation(store_database: str) -> None:
    with psycopg.connect(os.environ.get("DATABASE_URL", _DEFAULT_DATABASE_URL)) as connection:
        connection.execute(
            """
            INSERT INTO provisions (id, law_id, article_number)
            VALUES (%s, %s, %s)
            """,
            ("test/baybo/art-2", "by/baybo", "test-2"),
        )
        connection.execute(
            """
            INSERT INTO provision_versions (
                version_id, provision_id, text, valid_from, valid_to,
                content_hash, source_url
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                "test/baybo/art-2/2025-01-01",
                "test/baybo/art-2",
                "synthetic version",
                date(2025, 1, 1),
                date(2025, 12, 31),
                "test-hash-3",
                "https://example.test/source",
            ),
        )

        with pytest.raises(ExclusionViolation):
            connection.execute(
                """
                INSERT INTO provision_versions (
                    version_id, provision_id, text, valid_from, valid_to,
                    content_hash, source_url
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    "test/baybo/art-2/2025-06-01",
                    "test/baybo/art-2",
                    "synthetic overlapping version",
                    date(2025, 6, 1),
                    None,
                    "test-hash-4",
                    "https://example.test/source",
                ),
            )


def test_applicable_law_returns_municipal_state_federal_order(
    store_database: str,
) -> None:
    with psycopg.connect(os.environ.get("DATABASE_URL", _DEFAULT_DATABASE_URL)) as connection:
        _insert_version(
            connection,
            law_id="by-passau/stpls",
            provision_id="test/stpls/article-1",
            version_id="test/stpls/article-1/2025-01-01",
            article_number="test-1",
            valid_from=date(2025, 1, 1),
            valid_to=None,
            text="synthetic municipal provision",
            content_hash="test-hash-5",
        )
        _insert_version(
            connection,
            law_id="by/baybo",
            provision_id="test/baybo/article-1",
            version_id="test/baybo/article-1/2025-01-01",
            article_number="test-1",
            valid_from=date(2025, 1, 1),
            valid_to=None,
            text="synthetic state provision",
            content_hash="test-hash-6",
        )
        _insert_version(
            connection,
            law_id="de/baunvo",
            provision_id="test/baunvo/article-1",
            version_id="test/baunvo/article-1/2025-01-01",
            article_number="test-1",
            valid_from=date(2025, 1, 1),
            valid_to=None,
            text="synthetic federal provision",
            content_hash="test-hash-7",
        )

    result = applicable_law("de-by-passau", date(2025, 6, 1))

    assert [row["level"] for row in result] == ["municipal", "state", "federal"]
    assert [row["short_name"] for row in result] == ["StplS", "BayBO", "BauNVO"]
