import pytest

from ingest import plans as plan_ingest
from ingest.plans import inspect_catalog


def test_catalog_keeps_plan_identity_and_map_gap_separate_from_text():
    url = "https://example.org/plan.pdf"
    catalog = {"plans": [{
        "plan_id": "PA-42",
        "plan_type": "bebauungsplan",
        "title": "Am Fluss",
        "source_url": url,
        "documents": [{"document_id": "text-v1", "document_type": "text", "url": url}],
        "provisions": [{"number": "1", "text": "Wohnnutzung", "valid_from": "2020-01-01"}],
    }]}
    source = {"target": "by-passau/bebauungsplaene", "url": url,
              "rights": {"acquire": True, "retain": True, "display": True}}

    plan = inspect_catalog(catalog, [source])[0]

    assert plan["plan_id"] == "PA-42"
    assert plan["plan_type"] == "bebauungsplan"
    assert plan["map_status"] == "missing"
    assert plan["publication_status"] == "validated_text"
    assert plan["provisions"][0]["text"] == "Wohnnutzung"


def test_unpermitted_required_annex_blocks_plan_text_but_keeps_map_state():
    text_url, annex_url, map_url = ("https://example.org/plan.pdf", "https://example.org/annex.pdf", "https://example.org/map.pdf")
    catalog = {"plans": [{
        "plan_id": "PA-43", "plan_type": "bebauungsplan", "title": "Am Berg", "source_url": text_url,
        "documents": [
            {"document_id": "text", "document_type": "text", "url": text_url},
            {"document_id": "map", "document_type": "map", "url": map_url},
            {"document_id": "annex", "document_type": "annex", "url": annex_url, "required": True, "complete": False},
        ],
        "provisions": [{"number": "1", "text": "Text", "valid_from": "2020-01-01"}],
    }]}
    sources = [
        {"target": "by-passau/bebauungsplaene", "url": text_url, "rights": {"acquire": True, "retain": True, "display": True}},
        {"target": "by-passau/bebauungsplaene", "url": map_url, "rights": {"acquire": True, "retain": True, "display": True}},
        {"target": "by-passau/bebauungsplaene", "url": annex_url, "rights": {}},
    ]

    plan = inspect_catalog(catalog, sources)[0]

    assert plan["map_status"] == "available"
    assert plan["publication_status"] == "blocked_required_document"
    assert plan["provisions"] == []


def test_catalog_rejects_duplicate_plan_identifier():
    entry = {"plan_id": "PA-42", "plan_type": "bebauungsplan", "title": "Plan", "source_url": "https://example.org/p"}
    with pytest.raises(ValueError, match="duplicate"):
        inspect_catalog({"plans": [entry, entry]}, [])


def test_land_use_plan_uses_its_own_registered_target():
    url = "https://example.org/fnp.pdf"
    catalog = {"plans": [{"plan_id": "FNP-1", "plan_type": "flaechennutzungsplan",
        "title": "Flächennutzungsplan", "source_url": url,
        "documents": [{"document_id": "text", "document_type": "text", "url": url}],
        "provisions": [{"number": "1", "text": "Text", "valid_from": "2020-01-01"}]}]}

    plan = inspect_catalog(catalog, [{"target": "by-passau/flaechennutzungsplaene", "url": url,
        "rights": {"acquire": True, "retain": True, "display": True}}])[0]

    assert plan["publication_status"] == "validated_text"
    assert plan_ingest._target(plan["plan_type"]) == "by-passau/flaechennutzungsplaene"


class CatalogConnection:
    def __init__(self):
        self.plans = {}
        self.documents = set()

    def execute(self, query, params):
        if "SELECT plan_type" in query:
            return CatalogCursor(self.plans.get(params[0]))
        if "INSERT INTO municipal_plans" in query:
            self.plans.setdefault(params[0], tuple(params[1:]))
        if "INSERT INTO municipal_plan_documents" in query:
            self.documents.add((params[0], params[1]))
        return CatalogCursor(None)


class CatalogCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


def test_apply_catalog_discovers_a_plan_once(monkeypatch):
    url = "https://example.org/plan.pdf"
    plan = inspect_catalog({"plans": [{"plan_id": "PA-44", "plan_type": "bebauungsplan",
        "title": "Plan", "source_url": url,
        "documents": [{"document_id": "text-v1", "document_type": "text", "url": url}],
        "provisions": [{"number": "1", "text": "Text", "valid_from": "2020-01-01"}]}]},
        [{"target": "by-passau/bebauungsplaene", "url": url,
          "rights": {"acquire": True, "retain": True, "display": True}}])
    connection = CatalogConnection()
    calls = []
    monkeypatch.setattr(plan_ingest, "database_conninfo", lambda: "unused")
    monkeypatch.setattr(plan_ingest, "apply_to_db", lambda records, *args, **kwargs: calls.extend(records))

    first = plan_ingest.apply_catalog(plan, connection)
    second = plan_ingest.apply_catalog(plan, connection)

    assert first["new"] == 1
    assert second["already_present"] == 1
    assert len(connection.plans) == 1
    assert len(connection.documents) == 1
    assert len(calls) == 2
    assert all(record.plan_id == "PA-44" for record in calls)
