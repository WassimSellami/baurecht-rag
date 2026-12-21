"""Serve a loopback-only browser UI for hybrid legal search."""

from __future__ import annotations

import argparse
import json
import logging
import re
from calendar import monthrange
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Literal, TypedDict
from urllib.parse import urlsplit

import psycopg

from store.queries import HybridSearchDetails, SearchResult, search_law_hybrid_detailed

_LOG = logging.getLogger(__name__)
_STATIC_DIR = Path(__file__).resolve().parent
_MAX_REQUEST_BYTES = 16_384
_MAX_RESULTS = 25
_ISO_DATE_RE = re.compile(
    r"(?<!\d)(?P<year>(?:18|19|20|21)\d{2})-(?P<month>\d{1,2})-"
    r"(?P<day>\d{1,2})(?!\d)"
)
_GERMAN_DATE_RE = re.compile(
    r"(?<!\d)(?P<day>\d{1,2})\.(?P<month>\d{1,2})\."
    r"(?P<year>(?:18|19|20|21)\d{2})(?!\d)"
)
_MONTH_NUMBERS = {
    "januar": 1,
    "jan": 1,
    "februar": 2,
    "feb": 2,
    "märz": 3,
    "maerz": 3,
    "april": 4,
    "apr": 4,
    "mai": 5,
    "juni": 6,
    "jun": 6,
    "juli": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sept": 9,
    "sep": 9,
    "oktober": 10,
    "okt": 10,
    "november": 11,
    "nov": 11,
    "dezember": 12,
    "dez": 12,
}
_WRITTEN_GERMAN_DATE_RE = re.compile(
    r"(?<!\d)(?P<day>\d{1,2})\.?\s+"
    r"(?P<month>januar|jan|februar|feb|märz|maerz|april|apr|mai|"
    r"juni|jun|juli|jul|august|aug|september|sept|sep|oktober|okt|"
    r"november|nov|dezember|dez)\s+"
    r"(?P<year>(?:18|19|20|21)\d{2})(?!\d)",
    re.IGNORECASE,
)
_WRITTEN_GERMAN_MONTH_YEAR_RE = re.compile(
    r"(?<!\w)(?P<month>januar|jan|februar|feb|märz|maerz|april|apr|mai|"
    r"juni|jun|juli|jul|august|aug|september|sept|sep|oktober|okt|"
    r"november|nov|dezember|dez)\s+"
    r"(?P<year>(?:18|19|20|21)\d{2})(?!\d)",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"(?<!\d)(?P<year>(?:18|19|20|21)\d{2})(?!\d)")
_EVENT_ACTION_RE = re.compile(
    r"\b(?:eingereicht\w*|beantragt\w*|gestellt\w*|antragstellung|"
    r"eingetreten\w*|entstanden\w*|begonnen\w*|ausgeführt\w*|"
    r"abgeschlossen\w*|ereignet\w*|filed\w*|submitted\w*|"
    r"occurred\w*|happened\w*)\b",
    re.IGNORECASE,
)
_EFFECTIVE_DATE_CUE_RE = re.compile(
    r"(?:as\s+of|as\s+at|zum\s+stand(?:\s+vom)?|stand\s+vom|"
    r"gültig\s+am|zum\s+stichtag)\s*$",
    re.IGNORECASE,
)
_STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}


class SearchRequest(TypedDict):
    query: str
    limit: int
    as_of: date
    as_of_source: Literal["provided", "question", "today", "ambiguous_year"]
    place: str | None
    date_notice: str | None
    event_period: tuple[date, date] | None


def _date_matches(query: str) -> list[re.Match[str]]:
    return sorted(
        [
            match
            for pattern in (
                _ISO_DATE_RE,
                _GERMAN_DATE_RE,
                _WRITTEN_GERMAN_DATE_RE,
            )
            for match in pattern.finditer(query)
        ],
        key=lambda item: item.start(),
    )


def _date_from_match(match: re.Match[str]) -> date:
    month = match.group("month").casefold()
    return date(
        int(match.group("year")),
        int(month) if month.isdigit() else _MONTH_NUMBERS[month],
        int(match.group("day")),
    )


def _event_period(query: str) -> tuple[date, date] | None:
    event_cues = list(_EVENT_ACTION_RE.finditer(query))
    if not event_cues:
        return None

    candidates: list[tuple[int, int, date, date]] = []
    exact_matches = _date_matches(query)
    for match in exact_matches:
        try:
            event_date = _date_from_match(match)
        except ValueError:
            continue
        candidates.append((match.start(), match.end(), event_date, event_date))
    exact_spans = [(match.start(), match.end()) for match in exact_matches]
    for match in _WRITTEN_GERMAN_MONTH_YEAR_RE.finditer(query):
        if any(
            start <= match.start() and match.end() <= end
            for start, end in exact_spans
        ):
            continue
        year = int(match.group("year"))
        month = _MONTH_NUMBERS[match.group("month").casefold()]
        candidates.append(
            (
                match.start(),
                match.end(),
                date(year, month, 1),
                date(year, month, monthrange(year, month)[1]),
            )
        )
    if not candidates:
        return None

    start, end, period_start, period_end = min(
        candidates,
        key=lambda candidate: min(
            max(candidate[0] - cue.end(), cue.start() - candidate[1], 0)
            for cue in event_cues
        ),
    )
    distance = min(
        max(start - cue.end(), cue.start() - end, 0) for cue in event_cues
    )
    return (period_start, period_end) if distance <= 80 else None


def _temporal_spans(query: str) -> list[tuple[int, int]]:
    spans = [(match.start(), match.end()) for match in _date_matches(query)]
    spans.extend(
        (match.start(), match.end())
        for match in _WRITTEN_GERMAN_MONTH_YEAR_RE.finditer(query)
    )
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))

    expanded: list[tuple[int, int]] = []
    for start, end in merged:
        prefix = re.search(
            r"\b(?:am|im|in|ab|seit|zum)\s+$",
            query[:start],
            re.IGNORECASE,
        )
        expanded.append((prefix.start() if prefix else start, end))
    expanded.sort()
    merged_expanded: list[tuple[int, int]] = []
    for start, end in expanded:
        if merged_expanded and start <= merged_expanded[-1][1]:
            merged_expanded[-1] = (
                merged_expanded[-1][0],
                max(merged_expanded[-1][1], end),
            )
        else:
            merged_expanded.append((start, end))
    return merged_expanded


def _remove_spans(value: str, spans: list[tuple[int, int]]) -> str:
    for start, end in sorted(spans, reverse=True):
        value = value[:start] + " " + value[end:]
    return re.sub(r"\s+", " ", value).strip(" \t\r\n,;:-")


def _strip_temporal_terms(query: str) -> str:
    date_spans = _temporal_spans(query)
    year_spans = [
        (year.start(), year.end())
        for year in _YEAR_RE.finditer(query)
        if not any(start <= year.start() < end for start, end in date_spans)
    ]
    cleaned = _remove_spans(query, [*date_spans, *year_spans])
    date_cue = r"(?:as\s+of|zum\s+stand|stand\s+vom|gültig\s+am|im\s+jahr|in|am)"
    cleaned = re.sub(rf"^(?:{date_cue})\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        rf"\s+(?:{date_cue})[?.!,;:\s]*$",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    return cleaned.strip()


def _question_as_of(
    query: str,
) -> tuple[date, Literal["question", "today", "ambiguous_year"], str, str | None]:
    event_period = _event_period(query)
    date_matches = _date_matches(query)
    if event_period:
        effective_matches = [
            match
            for match in date_matches
            if _EFFECTIVE_DATE_CUE_RE.search(
                query[max(0, match.start() - 48) : match.start()]
            )
        ]
        if effective_matches:
            match = effective_matches[-1]
            try:
                effective_date = _date_from_match(match)
            except ValueError as exc:
                raise ValueError("The effective date in the question is invalid") from exc
            return effective_date, "question", _strip_temporal_terms(query), None
        return date.today(), "today", _strip_temporal_terms(query), None

    if date_matches:
        match = min(date_matches, key=lambda item: item.start())
        try:
            effective_date = _date_from_match(match)
        except ValueError as exc:
            raise ValueError("The date in the question is invalid") from exc
        return effective_date, "question", _strip_temporal_terms(query), None

    years = list(_YEAR_RE.finditer(query))
    if years:
        return (
            date.today(),
            "ambiguous_year",
            _remove_spans(query, [(item.start(), item.end()) for item in years]),
            "A bare year is not a specific effective date; using today's date. Select an exact date to search another point in time.",
        )
    return date.today(), "today", query.strip(), None


def parse_search_request(payload: object) -> SearchRequest:
    """Validate request data before it reaches the query layer."""
    if not isinstance(payload, dict):
        raise TypeError("Request body must be a JSON object")

    query = payload.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Enter a question or citation")
    event_period = _event_period(query)

    limit = payload.get("limit", 5)
    if type(limit) is not int or not 1 <= limit <= _MAX_RESULTS:
        raise ValueError(f"limit must be an integer from 1 to {_MAX_RESULTS}")

    explicit_date = payload.get("as_of")
    if explicit_date is not None:
        if not isinstance(explicit_date, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}", explicit_date
        ):
            raise ValueError("as_of must be a date in YYYY-MM-DD format")
        try:
            effective_date = date.fromisoformat(explicit_date)
        except ValueError as exc:
            raise ValueError("as_of is not a valid date") from exc
        search_query = _strip_temporal_terms(query)
        date_notice = None
        as_of_source: Literal["provided", "question", "today", "ambiguous_year"] = "provided"
    else:
        effective_date, as_of_source, search_query, date_notice = _question_as_of(query)

    place = payload.get("place")
    if place is not None:
        if not isinstance(place, str) or len(place.strip()) > 128:
            raise ValueError("place must be a place identifier no longer than 128 characters")
        place = place.strip() or None

    if not search_query:
        raise ValueError("Enter a question or citation after removing the date")

    return {
        "query": search_query,
        "limit": limit,
        "as_of": effective_date,
        "as_of_source": as_of_source,
        "place": place,
        "date_notice": date_notice,
        "event_period": event_period,
    }


def serialize_result(result: SearchResult) -> dict[str, object]:
    """Return only the metadata and passage fields needed by the UI."""
    return {
        "law_id": result["law_id"],
        "law_name": result["law_name"],
        "level": result["level"],
        "provision_id": result["provision_id"],
        "citation": result["citation"],
        "title": result["title"],
        "chunk_id": result["chunk_id"],
        "chunk_type": result["chunk_type"],
        "chunk_label": result["chunk_label"],
        "version_id": result["version_id"],
        "valid_from": result["valid_from"].isoformat(),
        "valid_to": result["valid_to"].isoformat() if result["valid_to"] else None,
        "source_url": result["source_url"],
        "rank": result["rank"],
        "text": result["text"],
        "parent_text": result["parent_text"],
        "originating_hit": result["originating_hit"],
        "edge_type": result["edge_type"],
        "citation_fallback": result.get("citation_fallback"),
    }


def search_with_citations(request: SearchRequest) -> dict[str, object]:
    """Run hybrid passage retrieval and return effective scope and search health."""
    details: HybridSearchDetails = search_law_hybrid_detailed(
        query=request["query"],
        as_of=request["as_of"],
        place=request["place"],
        limit=request["limit"],
        event_period=request["event_period"],
    )
    results = details["results"]
    notice = details["notice"] or request["date_notice"]
    if details["notice"] and request["date_notice"]:
        notice = f"{request['date_notice']} {details['notice']}"
    state = (
        "results"
        if results
        else "missing_corpus"
        if details["dense_status"] == "missing_corpus"
        else "no_relevant_passage"
    )

    return {
        "mode": (
            "citation_lookup"
            if details["dense_status"] == "citation_lookup"
            else "hybrid"
        ),
        "results": [serialize_result(result) for result in results],
        "state": state,
        "dense_status": details["dense_status"],
        "eligible_chunks": details["eligible_chunks"],
        "embedded_chunks": details["embedded_chunks"],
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
        "notice": notice,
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
            response = search_with_citations(request)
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

        self._send_json(response, 200)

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
