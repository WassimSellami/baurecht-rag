"""Materialize legal passages and generate their dense embeddings.

Run:
    python -m store.embed_provisions --dry-run
    python -m store.embed_provisions --apply
"""

from __future__ import annotations

import argparse
import os
from contextlib import nullcontext

import psycopg

from store.embeddings import MODEL_ID, encode_texts, vector_literal
from store.passages import build_passages

DEFAULT_DATABASE_URL = "postgresql://baurecht:baurecht@localhost:5432/baurecht"


def embed_missing(database_url: str, apply: bool, batch_size: int = 16, connection=None) -> None:
    own_connection = connection is None
    with nullcontext(connection) if connection is not None else psycopg.connect(database_url) as connection:
        versions = connection.execute(
            """
            SELECT pv.version_id, pv.text, p.law_id, p.id, p.article_number
            FROM provision_versions AS pv
            JOIN provisions AS p ON p.id = pv.provision_id
            ORDER BY pv.version_id
            """
        ).fetchall()
        passage_rows: list[tuple[str, str, str, int, str, str, str | None, str]] = []
        for version_id, text, law_id, provision_id, article_number in versions:
            for passage in build_passages(version_id, law_id, article_number, text):
                passage_rows.append(
                    (
                        passage["chunk_id"],
                        version_id,
                        provision_id,
                        passage["ordinal"],
                        passage["citation"],
                        passage["chunk_type"],
                        passage["chunk_label"],
                        passage["text"],
                    )
                )

        passage_ids = [row[0] for row in passage_rows]
        stale_ids = [
            row[0] for row in connection.execute(
                "SELECT chunk_id FROM provision_chunks WHERE NOT (chunk_id = ANY(%s))",
                (passage_ids,),
            ).fetchall()
        ]
        existing_chunks: dict[str, str] = {}
        existing_embeddings = set()
        if passage_ids:
            existing_chunks = {
                row[0]: row[1]
                for row in connection.execute(
                    "SELECT chunk_id, text FROM provision_chunks WHERE chunk_id = ANY(%s)",
                    (passage_ids,),
                ).fetchall()
            }
            existing_embeddings = {
                row[0]
                for row in connection.execute(
                    """
                    SELECT passage_id
                    FROM passage_embeddings
                    WHERE model_id = %s AND passage_id = ANY(%s)
                    """,
                    (MODEL_ID, passage_ids),
                ).fetchall()
            }
        changed_passages = {
            row[0]
            for row in passage_rows
            if row[0] in existing_chunks and existing_chunks[row[0]] != row[7]
        }
        missing_embeddings = [
            row
            for row in passage_rows
            if row[0] not in existing_embeddings or row[0] in changed_passages
        ]
        print(
            f"Passages to materialize: {len(passage_rows) - len(existing_chunks)}; "
            f"passages without {MODEL_ID} embeddings: {len(missing_embeddings)}; "
            f"obsolete passages: {len(stale_ids)}"
        )
        if not apply:
            print("Dry run complete. PostgreSQL was not modified.")
            return

        if stale_ids:
            connection.execute(
                "DELETE FROM passage_embeddings WHERE passage_id = ANY(%s)", (stale_ids,)
            )
            connection.execute("DELETE FROM provision_chunks WHERE chunk_id = ANY(%s)", (stale_ids,))
        if changed_passages:
            connection.execute(
                "DELETE FROM passage_embeddings WHERE passage_id = ANY(%s)",
                (list(changed_passages),),
            )
        for row in passage_rows:
            connection.execute(
                """
                INSERT INTO provision_chunks (
                    chunk_id, version_id, parent_provision_id, ordinal,
                    citation, chunk_type, chunk_label, text
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (chunk_id) DO UPDATE SET
                    citation = EXCLUDED.citation,
                    chunk_type = EXCLUDED.chunk_type,
                    chunk_label = EXCLUDED.chunk_label,
                    text = EXCLUDED.text
                """,
                row,
            )

        for start in range(0, len(missing_embeddings), batch_size):
            batch = missing_embeddings[start : start + batch_size]
            vectors = encode_texts([row[7] for row in batch], batch_size=batch_size)
            if len(vectors) != len(batch):
                raise ValueError("Embedding count does not match passage count")
            for row, vector in zip(batch, vectors):
                connection.execute(
                    """
                    INSERT INTO passage_embeddings (passage_id, model_id, embedding)
                    VALUES (%s, %s, %s::vector)
                    ON CONFLICT (passage_id, model_id) DO NOTHING
                    """,
                    (row[0], MODEL_ID, vector_literal(vector)),
                )
            print(
                f"Embedded {min(start + len(batch), len(missing_embeddings))}"
                f"/{len(missing_embeddings)} passages",
                flush=True,
            )
        if own_connection:
            connection.commit()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Materialize passages and generate local BGE-M3 passage vectors."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--batch-size", type=int, default=16)
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be positive")

    database_url = os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    embed_missing(database_url, apply=args.apply, batch_size=args.batch_size)


if __name__ == "__main__":
    main()
