"""Serve a loopback-only browser UI for hybrid legal search."""

from __future__ import annotations

import argparse
import json
import logging
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

import psycopg

from store.queries import DenseSearchUnavailableError, SearchResult, search_law_hybrid

_LOG = logging.getLogger(__name__)
_STATIC_DIR = Path(__file__).resolve().parent
_MAX_REQUEST_BYTES = 16_384
_MAX_RESULTS = 25
_STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}


class SearchRequest(TypedDict):
    query: str
    limit: int


def parse_search_request(payload: object) -> SearchRequest:
    """Validate request data before it reaches the query layer."""
    if not isinstance(payload, dict):
        raise TypeError("Request body must be a JSON object")

    query = payload.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Enter a question or citation")

    limit = payload.get("limit", 5)
    if type(limit) is not int or not 1 <= limit <= _MAX_RESULTS:
        raise ValueError(f"limit must be an integer from 1 to {_MAX_RESULTS}")

    return {
        "query": query.strip(),
        "limit": limit,
    }


def serialize_result(result: SearchResult) -> dict[str, object]:
    """Return only the metadata and passage fields needed by the UI."""
    return {
        "law_id": result["law_id"],
        "law_name": result["law_name"],
        "level": result["level"],
        "provision_id": result["provision_id"],
        "title": result["title"],
        "version_id": result["version_id"],
        "valid_from": result["valid_from"].isoformat(),
        "valid_to": result["valid_to"].isoformat() if result["valid_to"] else None,
        "source_url": result["source_url"],
        "rank": result["rank"],
        "text": result["text"],
    }


class SearchRequestHandler(BaseHTTPRequestHandler):
    server_version = "BaurechtSearch/1.0"

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path not in _STATIC_FILES:
            self._send_json({"error": {"code": "not_found", "message": "Not found"}}, 404)
            return

        filename, content_type = _STATIC_FILES[path]
        content = (_STATIC_DIR / filename).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self) -> None:
        if urlsplit(self.path).path != "/api/search":
            self._send_json({"error": {"code": "not_found", "message": "Not found"}}, 404)
            return

        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if origin is not None and origin != f"http://{host}":
            self._send_json(
                {"error": {"code": "forbidden", "message": "Cross-origin requests are not allowed"}},
                403,
            )
            return
        if self.headers.get_content_type() != "application/json":
            self._send_json(
                {"error": {"code": "invalid_content_type", "message": "Send JSON"}},
                415,
            )
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(
                {"error": {"code": "invalid_request", "message": "Invalid content length"}},
                400,
            )
            return
        if not 1 <= content_length <= _MAX_REQUEST_BYTES:
            self._send_json(
                {"error": {"code": "invalid_request", "message": "Request body is too large or empty"}},
                413,
            )
            return

        try:
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
            request = parse_search_request(payload)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            self._send_json(
                {"error": {"code": "invalid_request", "message": str(exc)}},
                400,
            )
            return

        try:
            results = search_law_hybrid(**request)
        except DenseSearchUnavailableError as exc:
            self._send_json(
                {"error": {"code": exc.code, "message": str(exc)}},
                503,
            )
            return
        except psycopg.Error:
            _LOG.exception("PostgreSQL search failed")
            self._send_json(
                {
                    "error": {
                        "code": "database_unavailable",
                        "message": "The local legal database could not complete the search.",
                    }
                },
                503,
            )
            return
        except ValueError as exc:
            self._send_json(
                {"error": {"code": "invalid_search", "message": str(exc)}},
                400,
            )
            return

        self._send_json(
            {
                "mode": "hybrid",
                "results": [serialize_result(result) for result in results],
            },
            200,
        )

    def _send_json(self, payload: dict[str, object], status: int) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local legal retrieval search UI.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        parser.error("The search UI must bind to loopback only")
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    server = ThreadingHTTPServer((args.host, args.port), SearchRequestHandler)
    _LOG.info("Search UI listening locally at http://%s:%s", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _LOG.info("Stopping search UI")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
