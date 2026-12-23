"""Local, read-only MCP server for BaurechtRAG passage search."""

from __future__ import annotations

import logging
import re
import sys
import time
from datetime import date
from pathlib import Path
from typing import Literal

import psycopg
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from graph.resolve_references import resolve_references as _resolve_references
from store import queries
from store.queries import SearchResult, search_law_hybrid_detailed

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


def _serialize_result(result: SearchResult) -> dict[str, str | bool | None]:
    return {
        "passage_id": result["chunk_id"],
        "provision_id": result["provision_id"],
        "citation": result["citation"],
        "text": result["text"],
        "version_id": result["version_id"],
        "source_url": result["source_url"],
        "valid_from": result["valid_from"].isoformat(),
        "effective_date_verified": result["effective_date_verified"],
        "valid_to": result["valid_to"].isoformat() if result["valid_to"] else None,
    }


def _normalize_place_id(value: str) -> str:
    value = value.strip()
    return {
        "passau": "de-by-passau",
        "stadt passau": "de-by-passau",
        "bayern": "de-by",
        "bavaria": "de-by",
        "deutschland": "de",
        "germany": "de",
    }.get(value.casefold(), value)


@mcp.tool()
def search_law(
    question: str,
    place_id: str,
    as_of: str,
    limit: int = 5,
    level: Literal["eu", "federal", "state", "municipal"] | None = None,
) -> dict[str, object]:
    """Search law as of YYYY-MM-DD. Places: de-by-passau (or Passau), de-by (Bayern), de (Deutschland). Omit level to search all jurisdiction levels."""
    print("search_law entered", file=sys.stderr, flush=True)

    if not question.strip() or len(question) > 2000:
        raise ValueError("question must not be blank.")
    if not place_id.strip() or len(place_id) > 200:
        raise ValueError("place_id must not be blank.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
        raise ValueError("limit must be an integer from 1 to 10.")

    effective_date = _parse_effective_date(as_of)

    try:
        print("hybrid retrieval started", file=sys.stderr, flush=True)
        started_at = time.perf_counter()
        details = search_law_hybrid_detailed(
            question.strip(),
            place=_normalize_place_id(place_id),
            as_of=effective_date,
            limit=limit,
            level=level,
        )
        results = details["results"]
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
    except ValueError as exc:
        message = str(exc)
        if message.startswith("Citation marker"):
            return {"error": {"code": "invalid_input", "message": message}}
        if message.startswith(("Unknown place:", "Unknown law level:")):
            return {
                "error": {
                    "code": "invalid_input",
                    "message": message
                    + ". Use de-by-passau (Passau), de-by (Bayern), or de (Deutschland); level may be eu, federal, state, municipal, or omitted.",
                }
            }
        print(type(exc).__name__, file=sys.stderr, flush=True)
        return {
            "error": {
                "code": "retrieval_error",
                "message": "The law search could not be completed.",
            }
        }
    except (ImportError, OSError, RuntimeError) as exc:
        print(type(exc).__name__, file=sys.stderr, flush=True)
        return {
            "error": {
                "code": "retrieval_error",
                "message": "The law search could not be completed.",
            }
        }

    notice = details["notice"]
    if any(not result["effective_date_verified"] for result in results):
        notice = ((notice or "") + " Some commencement dates are unverified. "
                  "Do not infer applicability from these stored dates.").strip()
    response = {
        "as_of": effective_date.isoformat(),
        "place_id": _normalize_place_id(place_id),
        "results": [_serialize_result(result) for result in results],
        "retrieval_status": details["dense_status"],
        "notice": notice,
    }
    print("search_law response ready", file=sys.stderr, flush=True)
    return response


def _provision_id(value: str) -> str:
    """Accept a project provision ID or a citation such as BayBO Art. 57."""
    value = value.strip()
    if not value or len(value) > 200:
        raise ValueError("A provision ID or citation is required (maximum 200 characters).")
    match = queries._CITATION_ONLY_RE.fullmatch(value)
    if not match:
        return value
    law_id = queries.citation_law_id(match)
    kind = match.group("kind_before") or match.group("kind_after")
    number = match.group("number_before") or match.group("number_after")
    details = match.group("details_before") or match.group("details_after") or ""
    if details.strip():
        raise ValueError("Supply a provision without paragraph or item qualifiers.")
    return f"{law_id}/{'art' if kind.lower() == 'art.' else 'sec'}-{number.lower()}"


@mcp.tool()
def get_norm(citation: str, as_of: str) -> dict[str, object]:
    """Get a provision version by citation or provision ID on a specified date."""
    return {
        "version": queries.get_norm_record(_provision_id(citation), _parse_effective_date(as_of))
    }


@mcp.tool()
def list_versions(citation: str) -> dict[str, object]:
    """List stored versions of a provision by citation or provision ID."""
    return {"versions": queries.list_versions(_provision_id(citation))}


@mcp.tool()
def diff_versions(citation: str, date_a: str, date_b: str) -> dict[str, object]:
    """Compare a provision's versions on two dates, including word and paragraph changes."""
    return {
        "diff": queries.diff_versions(
            _provision_id(citation), _parse_effective_date(date_a), _parse_effective_date(date_b)
        )
    }


@mcp.tool()
def resolve_references(citation: str, as_of: str, direction: str = "both") -> dict[str, object]:
    """Resolve direct incoming and outgoing legal references on a date."""
    if direction not in ("incoming", "outgoing", "both"):
        raise ValueError("direction must be incoming, outgoing, or both.")
    return {
        "references": _resolve_references(
            _provision_id(citation), _parse_effective_date(as_of), direction
        )
    }


@mcp.tool()
def applicable_law(topic: str, place_id: str, as_of: str, limit: int = 10) -> dict[str, object]:
    """Find topic-matching law by jurisdiction; results may not be exhaustive."""
    if not topic.strip() or len(topic) > 2000 or not place_id.strip() or len(place_id) > 200:
        raise ValueError("Supply a topic and place ID within the length limits.")
    if isinstance(limit, bool) or not 1 <= limit <= 10:
        raise ValueError("limit must be an integer from 1 to 10.")
    return {
        "results": queries.applicable_law(
            topic.strip(), _normalize_place_id(place_id), _parse_effective_date(as_of), limit
        )
    }


@mcp.tool()
def check_citation(claim: str, citation: str, as_of: str) -> dict[str, object]:
    """Check stored date coverage. Unverified commencement gives null validity. Claim support is not assessed."""
    if not claim.strip() or len(claim) > 2000:
        raise ValueError("claim must be nonempty and at most 2000 characters.")
    return queries.check_citation(
        claim.strip(), _provision_id(citation), _parse_effective_date(as_of)
    )


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    load_dotenv(_REPOSITORY_ROOT / ".env", override=False)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
