"""Production ASGI entry point for the public UI and authenticated MCP transport."""

from __future__ import annotations

import hmac
import json
import logging
import os
import threading
import time
from collections import deque
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
from mcp_server.server import mcp
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from agent.cli import (
    DraftOutputError,
    ProviderUnavailableError,
    answer_question,
)
from search_ui.server import (
    _MAX_REQUEST_BYTES,
    _STATIC_FILES,
    _STATIC_DIR,
    SearchRequest,
    parse_search_request,
    search_with_citations,
    serialize_result,
)
from store.embeddings import encode_texts
from store.queries import database_conninfo

_LOG = logging.getLogger(__name__)
_MAX_QUESTION_LENGTH = 2_000
_RATE_LIMIT_REQUESTS = 12
_RATE_LIMIT_WINDOW_SECONDS = 60
_MAX_RATE_LIMIT_CLIENTS = 2_000
_REQUEST_SLOTS = threading.BoundedSemaphore(2)
_RATE_LIMIT_LOCK = threading.Lock()
_REQUESTS_BY_CLIENT: dict[str, deque[float]] = {}
_READY = False
_REQUIRED_TABLES = {
    "places",
    "laws",
    "provisions",
    "provision_versions",
    "provision_chunks",
    "passage_embeddings",
    "graph_edges",
}


def _mcp_http_enabled() -> bool:
    value = os.environ.get("MCP_HTTP_ENABLED", "false").strip().casefold()
    if value not in {"true", "false"}:
        raise RuntimeError("MCP_HTTP_ENABLED must be true or false.")
    return value == "true"


_MCP_HTTP_ENABLED = _mcp_http_enabled()


@asynccontextmanager
async def _lifespan(_: Starlette):
    global _READY
    token = os.environ.get("MCP_BEARER_TOKEN", "")
    if _MCP_HTTP_ENABLED and len(token) < 32:
        raise RuntimeError("MCP_BEARER_TOKEN must contain at least 32 characters.")

    encode_texts(["BaurechtRAG readiness warmup"])
    with psycopg.connect(database_conninfo(), connect_timeout=5) as connection:
        connection.execute("SELECT 1")

    async with AsyncExitStack() as stack:
        if _MCP_HTTP_ENABLED:
            await stack.enter_async_context(mcp.session_manager.run())
        _READY = True
        try:
            yield
        finally:
            _READY = False


def _client_key(request: Request) -> str:
    if request.client is None:
        return "unknown"
    return request.client.host


def _rate_limited(client: str) -> bool:
    now = time.monotonic()
    cutoff = now - _RATE_LIMIT_WINDOW_SECONDS
    with _RATE_LIMIT_LOCK:
        if (
            client not in _REQUESTS_BY_CLIENT
            and len(_REQUESTS_BY_CLIENT) >= _MAX_RATE_LIMIT_CLIENTS
        ):
            expired = [
                key
                for key, timestamps in _REQUESTS_BY_CLIENT.items()
                if not timestamps or timestamps[-1] <= cutoff
            ]
            for key in expired:
                del _REQUESTS_BY_CLIENT[key]
            if len(_REQUESTS_BY_CLIENT) >= _MAX_RATE_LIMIT_CLIENTS:
                return True

        timestamps = _REQUESTS_BY_CLIENT.setdefault(client, deque())
        while timestamps and timestamps[0] <= cutoff:
            timestamps.popleft()
        if len(timestamps) >= _RATE_LIMIT_REQUESTS:
            return True
        timestamps.append(now)
        return False


async def _request_payload(request: Request) -> dict[str, Any]:
    content_type = (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    )
    if content_type != "application/json":
        raise ValueError("Send JSON")
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if not 1 <= int(content_length) <= _MAX_REQUEST_BYTES:
                raise ValueError("Request body is too large or empty")
        except ValueError as exc:
            raise ValueError("Request body is too large or invalid") from exc

    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > _MAX_REQUEST_BYTES:
            raise ValueError("Request body is too large")
        chunks.append(chunk)
    if not size:
        raise ValueError("Request body is empty")
    try:
        payload = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Request body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("Request body must be a JSON object")
    query = payload.get("query")
    if isinstance(query, str) and len(query.strip()) > _MAX_QUESTION_LENGTH:
        raise ValueError(f"Question must be at most {_MAX_QUESTION_LENGTH} characters")
    return payload


def _origin_is_same_host(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return True
    origin_host = urlsplit(origin).netloc.casefold()
    request_host = request.headers.get("host", "").casefold()
    return bool(origin_host and request_host and origin_host == request_host)


def _passage_response(request: SearchRequest) -> dict[str, object]:
    return search_with_citations(request)


def _ask_response(request: SearchRequest) -> dict[str, object]:
    try:
        result = answer_question(
            request["query"],
            request["place"],
            request["as_of"],
        )
    except ProviderUnavailableError as exc:
        cause = type(exc.__cause__).__name__ if exc.__cause__ else "configuration"
        _LOG.warning("Draft provider unavailable (%s)", cause)
        response = _passage_response(request)
        response.update(
            {
                "answer": None,
                "conditions": [],
                "citations": [],
                "answer_notice": (
                    "Automatic answer generation is unavailable. The retrieved "
                    "passages are shown below."
                ),
            }
        )
        return response

    evidence = result["evidence"]
    answer_notice = result.get("reason", "")
    llm_provider = result.get("llm_provider", "")
    
    # Prefix answer_notice with provider info if provider is present
    if llm_provider:
        llm_prefix = f"{llm_provider.capitalize()}: "
        if "Gemini" in answer_notice and "Groq" in answer_notice:
            answer_notice = f"{llm_prefix}Neither Gemini nor Groq could generate an answer. Gemini and Groq both failed."
        elif "Gemini" in answer_notice:
            answer_notice = f"{llm_prefix}Gemini: {answer_notice}"
        elif "Groq" in answer_notice:
            answer_notice = f"{llm_prefix}Groq: {answer_notice}"
        elif not answer_notice.startswith(tuple(f"{p}:" for p in ["Gemini", "Groq"])):
            # Add provider prefix if not already present
            answer_notice = f"{llm_prefix}{answer_notice}"
    
    # If answer is None, also ensure notice reflects the failure
    if result.get("answer") is None and not answer_notice.startswith(tuple(f"{p}:" for p in ["Gemini", "Groq"])):
        answer_notice = f"{llm_provider.capitalize() if llm_provider else ''}: Neither Gemini nor Groq could generate an answer."

    response: dict[str, object] = {
        "mode": "hybrid",
        "results": [serialize_result(passage) for passage in evidence],
        "state": "results" if evidence else "no_relevant_passage",
        "effective_as_of": request["as_of"].isoformat(),
        "as_of_source": request["as_of_source"],
        "place": request["place"],
        "event_period": (
            {
                "start": request["event_period"][0].isoformat(),
                "end": request["event_period"][1].isoformat(),
            }
            if request["event_period"]
            else None
        ),
        "notice": request["date_notice"],
        "answer": result["answer"],
        "conditions": result["conditions"],
        "citations": result["citations"],
        "answer_notice": answer_notice,
        "llm_provider": llm_provider,
    }
    return response


async def readiness(_: Request) -> Response:
    if not _READY:
        return JSONResponse({"status": "starting"}, status_code=503)
    try:
        corpus = await run_in_threadpool(_corpus_presence)
    except psycopg.Error:
        return JSONResponse({"status": "corpus_unavailable"}, status_code=503)
    if not corpus:
        return JSONResponse({"status": "corpus_not_restored"}, status_code=503)
    return JSONResponse({"status": "ready"})


def _corpus_presence() -> bool:
    with psycopg.connect(database_conninfo(), connect_timeout=3) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = current_schema()
                """
            ).fetchall()
        }
        if not _REQUIRED_TABLES.issubset(tables):
            return False
        corpus = connection.execute(
            """
            SELECT
                EXISTS (SELECT 1 FROM provision_versions),
                EXISTS (SELECT 1 FROM provision_chunks),
                EXISTS (SELECT 1 FROM passage_embeddings),
                EXISTS (SELECT 1 FROM graph_edges),
                EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector'),
                EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'btree_gist')
            """
        ).fetchone()
    return corpus is not None and all(corpus)


async def static_file(request: Request) -> Response:
    entry = _STATIC_FILES.get(request.url.path)
    if entry is None:
        return JSONResponse({"error": {"code": "not_found", "message": "Not found"}}, 404)
    filename, content_type = entry
    content = (_STATIC_DIR / filename).read_bytes()
    return Response(
        content,
        media_type=content_type.split(";", 1)[0],
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                "default-src 'self'; script-src 'self'; style-src 'self'; "
                "connect-src 'self'; base-uri 'none'; form-action 'self'; "
                "frame-ancestors 'none'"
            ),
        },
    )


async def search(request: Request) -> Response:
    if not _origin_is_same_host(request):
        return JSONResponse(
            {
                "error": {
                    "code": "forbidden",
                    "message": "Cross-origin requests are not allowed",
                }
            },
            403,
        )
    if _rate_limited(_client_key(request)):
        return JSONResponse(
            {"error": {"code": "rate_limited", "message": "Try again later"}},
            429,
            headers={"Retry-After": str(_RATE_LIMIT_WINDOW_SECONDS)},
        )
    try:
        payload = await _request_payload(request)
        parsed = parse_search_request(payload)
    except (TypeError, ValueError) as exc:
        return JSONResponse(
            {"error": {"code": "invalid_request", "message": str(exc)}},
            400,
        )
    if not _REQUEST_SLOTS.acquire(blocking=False):
        return JSONResponse(
            {"error": {"code": "busy", "message": "The search service is busy"}},
            503,
            headers={"Retry-After": "5"},
        )
    try:
        response = await run_in_threadpool(_ask_response, parsed)
    except psycopg.Error:
        _LOG.exception("PostgreSQL search failed")
        return JSONResponse(
            {
                "error": {
                    "code": "database_unavailable",
                    "message": "The legal database is unavailable",
                }
            },
            503,
        )
    except (DraftOutputError, ProviderUnavailableError):
        _LOG.exception("The legal answer could not be generated")
        return JSONResponse(
            {
                "error": {
                    "code": "answer_unavailable",
                    "message": "The answer could not be generated; retry or search passages later.",
                }
            },
            502,
        )
    except ValueError as exc:
        return JSONResponse(
            {"error": {"code": "invalid_search", "message": str(exc)}},
            400,
        )
    finally:
        _REQUEST_SLOTS.release()
    return JSONResponse(response)


class MCPBearerAuth:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if _MCP_HTTP_ENABLED and scope.get("type") == "http" and (
            path == "/mcp" or path.startswith("/mcp/")
        ):
            expected = os.environ.get("MCP_BEARER_TOKEN", "").encode("utf-8")
            headers = dict(scope.get("headers", []))
            authorization = headers.get(b"authorization", b"").decode("latin-1")
            supplied = (
                authorization[7:].encode("utf-8")
                if authorization[:7].casefold() == "bearer "
                else b""
            )
            if not expected:
                response = JSONResponse(
                    {"error": "MCP authentication is not configured"},
                    503,
                )
                await response(scope, receive, send)
                return
            if not hmac.compare_digest(supplied, expected):
                response = JSONResponse(
                    {"error": "Unauthorized"},
                    401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


routes = [
    Route("/readyz", readiness, methods=["GET"]),
    Route("/api/search", search, methods=["POST"]),
    Route("/", static_file, methods=["GET"]),
    Route("/app.js", static_file, methods=["GET"]),
    Route("/styles.css", static_file, methods=["GET"]),
]
if _MCP_HTTP_ENABLED:
    mcp.settings.streamable_http_path = "/"
    routes.append(Mount("/mcp", app=mcp.streamable_http_app()))
app = MCPBearerAuth(Starlette(routes=routes, lifespan=_lifespan))
