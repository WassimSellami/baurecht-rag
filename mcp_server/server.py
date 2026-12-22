"""Local, read-only MCP server for BaurechtRAG passage search."""

from __future__ import annotations

import logging
import re
import sys
import time
from datetime import date
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from store.queries import SearchResult, search_law_hybrid

_REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

mcp = FastMCP(
    "baurecht-rag",
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            "127.0.0.1:*",
            "localhost:*",
            "[::1]:*",
            "127.0.0.1",
            "localhost",
            "[::1]",
            "130.110.112.98:*",
            "130.110.112.98",
            "baurecht.130.110.112.98.sslip.io:*",
            "baurecht.130.110.112.98.sslip.io",
        ],
    ),
)


def _parse_effective_date(value: str) -> date:
    if not _DATE_PATTERN.fullmatch(value):
        raise ValueError("as_of must use the YYYY-MM-DD format.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("as_of must be a valid calendar date.") from exc


def _serialize_result(result: SearchResult) -> dict[str, str | None]:
    return {
        "passage_id": result["chunk_id"],
        "citation": result["citation"],
        "text": result["text"],
        "version_id": result["version_id"],
        "source_url": result["source_url"],
        "valid_from": result["valid_from"].isoformat(),
        "valid_to": result["valid_to"].isoformat() if result["valid_to"] else None,
    }


@mcp.tool()
def search_law(
    question: str, place_id: str, as_of: str, limit: int = 5
) -> dict[str, object]:
    """Search dated legal passages for a question at a place."""
    print("search_law entered", file=sys.stderr, flush=True)

    if not question.strip():
        raise ValueError("question must not be blank.")
    if not place_id.strip():
        raise ValueError("place_id must not be blank.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
        raise ValueError("limit must be an integer from 1 to 10.")

    effective_date = _parse_effective_date(as_of)

    try:
        print("hybrid retrieval started", file=sys.stderr, flush=True)
        started_at = time.perf_counter()
        results = search_law_hybrid(
            question.strip(),
            place=place_id.strip(),
            as_of=effective_date,
            limit=limit,
        )
        elapsed = time.perf_counter() - started_at
        print(
            f"hybrid retrieval finished elapsed={elapsed:.3f}s result_count={len(results)}",
            file=sys.stderr,
            flush=True,
        )
    except psycopg.Error as exc:
        print(type(exc).__name__, file=sys.stderr, flush=True)
        return {
            "error": {
                "code": "database_error",
                "message": "The local database query failed.",
            }
        }
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        print(type(exc).__name__, file=sys.stderr, flush=True)
        return {
            "error": {
                "code": "retrieval_error",
                "message": "The law search could not be completed.",
            }
        }

    response = {"results": [_serialize_result(result) for result in results]}
    print("search_law response ready", file=sys.stderr, flush=True)
    return response


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    load_dotenv(_REPOSITORY_ROOT / ".env", override=False)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
