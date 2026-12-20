from datetime import date

from graph import resolve_references as reference_module
from store import queries


class FakeResult:
    def __init__(self, *, row=None, rows=None):
        self.row = row
        self.rows = rows or []

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, results):
        self.results = iter(results)
        self.calls = []

    def __enter__(self):
        return self

    def __exit__(self, *_exc_info):
        return False

    def execute(self, sql, params=()):
        self.calls.append((sql, params))
        return next(self.results)


def version(version_id, text, valid_from):
    return {
        "version_id": version_id,
        "provision_id": "by/baybo/art-57",
        "text": text,
        "valid_from": date.fromisoformat(valid_from),
        "valid_to": None,
        "source_published_on": None,
        "effective_date_verified": True,
        "content_hash": "hash",
        "source_url": "https://example.test/law",
    }


def test_diff_versions_reports_word_and_paragraph_changes(monkeypatch):
    connection = FakeConnection(
        [
            FakeResult(row=version("v1", "(1) Parking is required.", "2025-01-01")),
            FakeResult(row=version("v2", "(1) Parking is not required.", "2026-01-01")),
        ]
    )
    monkeypatch.setattr(queries.psycopg, "connect", lambda *args, **kwargs: connection)

    result = queries.diff_versions(
        "by/baybo/art-57", "2025-06-01", date(2026, 2, 1)
    )

    assert result is not None
    assert result["version_a"]["version_id"] == "v1"
    assert result["version_b"]["version_id"] == "v2"
    assert {"operation": "added", "text": "not"} in result["word_changes"]
    assert {"operation": "added", "text": "(1) Parking is not required."} in result[
        "paragraph_changes"
    ]


def test_diff_versions_returns_none_if_a_date_has_no_version(monkeypatch):
    connection = FakeConnection(
        [
            FakeResult(row=version("v1", "Text", "2025-01-01")),
            FakeResult(),
        ]
    )
    monkeypatch.setattr(queries.psycopg, "connect", lambda *args, **kwargs: connection)

    assert queries.diff_versions("by/baybo/art-57", "2025-06-01", "2027-01-01") is None


def test_search_law_binds_place_and_query_parameters_in_sql_order(monkeypatch):
    connection = FakeConnection(
        [FakeResult(row=("de-by-passau",)), FakeResult(rows=[])]
    )
    monkeypatch.setattr(queries.psycopg, "connect", lambda *args, **kwargs: connection)

    results = queries.search_law(
        "parking", "2026-01-01", place="de-by-passau", level="municipal"
    )

    assert results == []
    assert tuple(connection.calls[1][1]) == (
        "de-by-passau",
        "parking",
        date(2026, 1, 1),
        date(2026, 1, 1),
        "parking",
        "municipal",
        10,
    )


def test_applicable_law_returns_topic_matches_with_enabling_edges(monkeypatch):
    row = {
        "law_id": "by-passau/stpls",
        "law_name": "StplS",
        "level": "municipal",
        "issuer": "Stadt Passau",
        "provision_id": "by-passau/stpls/sec-1",
        "article_number": "1",
        "title": "Scope",
        "version_id": "stpls-v1",
        "text": "Parking spaces are required.",
        "valid_from": date(2025, 1, 1),
        "valid_to": None,
        "source_url": "https://example.test/stpls",
        "rank": 0.5,
        "enabling_references": [
            {"target_id": "by/baybo/art-81", "citation": "Art. 81 BayBO"}
        ],
    }
    connection = FakeConnection(
        [FakeResult(row=("de-by-passau",)), FakeResult(rows=[row])]
    )
    monkeypatch.setattr(queries.psycopg, "connect", lambda *args, **kwargs: connection)

    results = queries.applicable_law("parking", "de-by-passau", "2026-01-01")

    assert results[0]["law_id"] == "by-passau/stpls"
    assert results[0]["enabling_references"][0]["target_id"] == "by/baybo/art-81"
    assert tuple(connection.calls[1][1]) == (
        "de-by-passau",
        "parking",
        date(2026, 1, 1),
        date(2026, 1, 1),
        "parking",
        "parking",
        50,
    )


def test_check_citation_separates_temporal_check_from_semantic_support(monkeypatch):
    connection = FakeConnection(
        [
            FakeResult(row=version("v1", "Legal text", "2025-01-01")),
            FakeResult(rows=[]),
        ]
    )
    monkeypatch.setattr(queries.psycopg, "connect", lambda *args, **kwargs: connection)

    result = queries.check_citation("Claim", "by/baybo/art-57", "2025-06-01")

    assert result["valid_on_date"] is True
    assert result["changed_after"] is False
    assert result["claim_support_assessment"] == "not_assessed"


def test_resolve_references_returns_incoming_and_outgoing(monkeypatch):
    connection = FakeConnection(
        [
            FakeResult(row=(1,)),
            FakeResult(
                rows=[
                    (
                        "refers_to",
                        "Art. 6 BayBO",
                        "source-version",
                        "target-provision",
                        "target-version",
                        "Target text",
                    )
                ]
            ),
            FakeResult(
                rows=[
                    (
                        "refers_to",
                        "Art. 57 BayBO",
                        "incoming-version",
                        "requested-provision",
                        "incoming-version",
                        "Incoming text",
                    )
                ]
            ),
        ]
    )
    monkeypatch.setattr(
        reference_module.psycopg, "connect", lambda *args, **kwargs: connection
    )

    references = reference_module.resolve_references(
        "requested-provision", "2026-01-01"
    )

    assert [reference["direction"] for reference in references] == [
        "outgoing",
        "incoming",
    ]
    assert references[0]["text"] == "Target text"
    assert references[1]["text"] == "Incoming text"
