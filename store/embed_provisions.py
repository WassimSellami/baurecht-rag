"""Generate dense embeddings for provision versions.

Run:
    python -m store.embed_provisions --dry-run
    python -m store.embed_provisions --apply
"""

from __future__ import annotations

import argparse
import os

import psycopg

from store.embeddings import MODEL_ID, encode_texts, vector_literal

DEFAULT_DATABASE_URL = "postgresql://baurecht:baurecht@localhost:5432/baurecht"


def embed_missing(database_url: str, apply: bool, batch_size: int = 16) -> None:
    with psycopg.connect(database_url) as connection:
        missing = connection.execute(
            """
            SELECT pv.version_id, pv.text
            FROM provision_versions AS pv
            LEFT JOIN provision_embeddings AS embedding
              ON embedding.version_id = pv.version_id
             AND embedding.model_id = %s
            WHERE embedding.version_id IS NULL
            ORDER BY pv.version_id
            """,
            (MODEL_ID,),
        ).fetchall()
        print(f"Provision versions without {MODEL_ID} embeddings: {len(missing)}")
        if not apply:
            print("Dry run complete. PostgreSQL was not modified.")
            return

        for start in range(0, len(missing), batch_size):
            batch = missing[start : start + batch_size]
            vectors = encode_texts([text for _, text in batch], batch_size=batch_size)
            for (version_id, _text), vector in zip(batch, vectors):
                connection.execute(
                    """
                    INSERT INTO provision_embeddings (version_id, model_id, embedding)
                    VALUES (%s, %s, %s::vector)
                    ON CONFLICT (version_id, model_id) DO NOTHING
                    """,
                    (version_id, MODEL_ID, vector_literal(vector)),
                )
            connection.commit()
            print(
                f"Embedded {min(start + len(batch), len(missing))}/{len(missing)}",
                flush=True,
            )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate local BGE-M3 vectors for unembedded provision versions."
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
