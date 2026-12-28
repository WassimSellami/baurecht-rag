"""Read-only SDK discovery and draft regression probes. Never save passage text."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from statistics import mean, median
from time import perf_counter

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

TOOLS = {
    "search_law",
    "get_norm",
    "list_versions",
    "diff_versions",
    "resolve_references",
    "applicable_law",
    "check_citation",
}
DATE = "2026-04-02"
TARGET = "by/baybo/art-57"
CASES = [
    ("permit", DATE, "Brauche ich für einen Carport in Passau eine Baugenehmigung?", TARGET),
    ("permit2", DATE, "Ist ein Carport genehmigungsfrei?", TARGET),
    ("garage", DATE, "Benötige ich für eine Garage eine Baugenehmigung?", TARGET),
    ("exact", DATE, "Art. 57 BayBO", TARGET),
    (
        "annex",
        DATE,
        "Wie viele Kfz-Stellplätze je Wohnung sind für ein Mehrfamilienhaus in Passau nach Anlage 1 der Stellplatzsatzung vorgesehen?",
        "by-passau/stpls/anlage-1",
    ),
    (
        "attic",
        "2025-08-28",
        "Muss ich für einen Dachgeschossausbau zu Wohnzwecken in Passau zusätzliche Stellplätze schaffen?",
        "by-passau/stpls/sec-2",
    ),
]


def metrics(rows):
    times = sorted(row["seconds"] for row in rows)
    return dict(
        errors=sum("error" in row for row in rows),
        empty=sum(row.get("hits") == [] for row in rows),
        mrr=mean(1 / r["rank"] if r.get("rank") else 0 for r in rows),
        p50=median(times),
        p95=times[(95 * len(times) - 1) // 100],
        **{f"hit@{k}": mean(1 <= (r.get("rank") or 99) <= k for r in rows) for k in (1, 3, 5)},
    )


async def check(url=None, run=False):
    transport = (
        streamablehttp_client(url)
        if url
        else stdio_client(
            StdioServerParameters(
                command=sys.executable,
                args=["-m", "mcp_server.server"],
                env={
                    key: os.environ[key]
                    for key in (
                        "DATABASE_URL",
                        "PGHOST",
                        "PGPORT",
                        "PGUSER",
                        "PGPASSWORD",
                        "PGDATABASE",
                        "PGOPTIONS",
                        "HF_HOME",
                        "HF_HUB_OFFLINE",
                        "OMP_NUM_THREADS",
                    )
                    if key in os.environ
                },
            )
        )
    )
    async with transport as streams, ClientSession(*streams[:2]) as session:
        info = await session.initialize()
        tools = (await session.list_tools()).tools
        names = {t.name for t in tools}
        if names != TOOLS or any(not t.description or not t.inputSchema for t in tools):
            raise ValueError(f"Unexpected discovery response {names}")
        report = {
            "server": info.serverInfo.model_dump(),
            "tools": sorted(names),
            "timestamp": datetime.now(UTC).isoformat(),
            "transport": "http" if url else "stdio",
        }
        if run:
            rows = []
            for key, day, question, target in CASES:
                args = {"question": question, "place_id": "passau", "as_of": day, "limit": 5}
                row = {"id": key, "args": args, "target": target}
                start = perf_counter()
                try:
                    reply = await asyncio.wait_for(session.call_tool("search_law", args), 60)
                    data = reply.structuredContent or json.loads(reply.content[0].text)
                    if reply.isError or "error" in data:
                        row["error"] = data.get("error", {}).get("code", "tool_error")
                    else:
                        hits = data["results"]
                        row.update(
                            status=data["retrieval_status"],
                            hits=[(h["passage_id"], h["citation"], len(h["text"])) for h in hits],
                            rank=next(
                                (i for i, h in enumerate(hits, 1) if h["provision_id"] == target),
                                None,
                            ),
                        )
                except Exception as exc:  # noqa: BLE001 - record each failed probe in the denominator
                    row["error"] = type(exc).__name__
                row["seconds"] = perf_counter() - start
                rows.append(row)
            report.update(dataset="draft-v1", rows=rows, metrics=metrics(rows))
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url")
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    result = asyncio.run(check(args.url, args.run))
    result["runner_commit"] = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True
    ).strip()
    result["dirty"] = bool(subprocess.check_output(["git", "status", "--porcelain"]))
    print(json.dumps(result, indent=2))
    sys.exit(bool(result.get("metrics", {}).get("errors")))
