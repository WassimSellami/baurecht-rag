"""Public MCP transport and readiness endpoint."""

import time
from collections import deque
from contextlib import asynccontextmanager

import psycopg
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from mcp_server.server import mcp
from store.embeddings import encode_texts
from store.queries import database_conninfo


@asynccontextmanager
async def lifespan(app: Starlette):
    await run_in_threadpool(encode_texts, ["BaurechtRAG readiness warmup"])
    async with mcp.session_manager.run():
        yield


def corpus_ready() -> bool:
    with psycopg.connect(database_conninfo(), connect_timeout=3) as connection:
        return all(
            connection.execute("""
            SELECT EXISTS (SELECT 1 FROM provision_versions),
                   EXISTS (SELECT 1 FROM provision_chunks),
                   EXISTS (SELECT 1 FROM passage_embeddings)
        """).fetchone()
        )


async def readiness(request: Request) -> JSONResponse:
    try:
        ready = await run_in_threadpool(corpus_ready)
    except psycopg.Error:
        ready = False
    return JSONResponse(
        {"status": "ready" if ready else "corpus_unavailable"}, status_code=200 if ready else 503
    )


class RequestLimit:
    """Bound the aggregate MCP POST rate; the app is intentionally public."""

    def __init__(self, app: ASGIApp):
        self.app = app
        self.requests: deque[float] = deque()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("method") == "POST":
            now = time.monotonic()
            while self.requests and self.requests[0] <= now - 60:
                self.requests.popleft()
            if len(self.requests) >= 120:
                await JSONResponse(
                    {"error": "rate_limited"}, status_code=429, headers={"Retry-After": "60"}
                )(scope, receive, send)
                return
            self.requests.append(now)
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body.extend(message.get("body", b""))
                if len(body) > 65536:
                    await JSONResponse({"error": "request_too_large"}, status_code=413)(
                        scope, receive, send
                    )
                    return
                if not message.get("more_body", False):
                    break

            original_receive = receive
            sent = False

            async def replay() -> dict:
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await original_receive()

            receive = replay
        await self.app(scope, receive, send)


mcp.settings.streamable_http_path = "/"
app = RequestLimit(
    Starlette(
        routes=[Route("/readyz", readiness), Mount("/mcp", mcp.streamable_http_app())],
        lifespan=lifespan,
    )
)
