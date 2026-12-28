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


def test_required_annex_needs_a_declared_page_count_before_publication():
    text_url, annex_url = "https://example.org/plan.pdf", "https://example.org/annex.pdf"
    plan = inspect_catalog({"plans": [{
        "plan_id": "PA-45", "plan_type": "bebauungsplan", "title": "Plan", "source_url": text_url,
        "documents": [
            {"document_id": "text", "document_type": "text", "url": text_url},
            {"document_id": "annex", "document_type": "annex", "url": annex_url,
             "required": True, "complete": True, "page_count": True},
        ],
        "provisions": [{"number": "1", "text": "Text", "valid_from": "2020-01-01"}],
    }]}, [
        {"target": "by-passau/bebauungsplaene", "url": text_url,
         "rights": {"acquire": True, "retain": True, "display": True}},
        {"target": "by-passau/bebauungsplaene", "url": annex_url,
         "rights": {"acquire": True, "retain": True, "display": True}},
    ])[0]

    assert plan["publication_status"] == "blocked_required_document"
    assert plan["provisions"] == []


def test_catalog_rejects_duplicate_plan_identifier():
    entry = {"plan_id": "PA-42", "plan_type": "bebauungsplan", "title": "Plan", "source_url": "https://example.org/p"}
    with pytest.raises(ValueError, match="duplicate"):
        inspect_catalog({"plans": [entry, entry]}, [])


def test_collection_discovery_deduplicates_plan_and_keeps_related_links():
    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"features": [
                {"attributes": {"PLANID": "PA-46", "NAME": "Plan",
                                 "TEXTURL": "https://example.org/text.pdf"}},
                {"attributes": {"PLANID": "PA-46", "NAME": "Plan",
                                 "GEOREFURL": "https://example.org/map.zip",
                                 "LEGENDEURL": "https://example.org/map.zip",
                                 "BEGRURL": "https://example.org/reason.pdf"}},
            ]}

    class Client:
        def get(self, *args, **kwargs):
            return Response()

    collection_url = "https://example.org/layer"
    plans = plan_ingest.discover_collection(collection_url, "bebauungsplan", [{
        "target": "by-passau/bebauungsplaene", "url": collection_url, "collection": True,
    }], Client())

    assert len(plans) == 1
    assert plans[0]["plan_id"] == "PA-46"
    assert plans[0]["plan_type"] == "bebauungsplan"
    assert plans[0]["source_url"] == "https://example.org/text.pdf"
    assert plans[0]["discovery_links"]["georefurl"] == "https://example.org/map.zip"
    assert {doc["document_type"] for doc in plans[0]["documents"]} == {"text", "map", "annex"}
    assert len([doc for doc in plans[0]["documents"] if doc["url"] == "https://example.org/map.zip"]) == 1
    unreviewed = inspect_catalog({"plans": plans}, [
        {"target": "by-passau/bebauungsplaene", "url": collection_url,
         "collection": True, "rights": {}}
    ])[0]
    assert unreviewed["original_map_url"] is None
    assert all(doc["rights_status"] == "unknown" for doc in unreviewed["documents"])
    sources = [{"target": "by-passau/bebauungsplaene", "url": url,
                "rights": {"acquire": True, "retain": True, "display": True}}
               for url in (
                   "https://example.org/text.pdf",
                   "https://example.org/map.zip",
                   "https://example.org/reason.pdf",
               )]
    plan = inspect_catalog({"plans": plans}, sources)[0]
    assert plan["original_map_url"] == "https://example.org/map.zip"
    assert {doc["document_type"] for doc in plan["documents"]} == {"text", "map", "annex"}


def test_collection_discovery_follows_arcgis_transfer_limit_pages():
    responses = [
        {"features": [{"attributes": {"PLANID": "PA-1", "NAME": "One"}}],
         "exceededTransferLimit": True},
        {"features": [{"attributes": {"PLANID": "PA-2", "NAME": "Two"}}]},
    ]
    queries = []

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self.payload

    class Client:
        def get(self, *args, **kwargs):
            queries.append(kwargs["params"])
            return Response(responses.pop(0))

    url = "https://example.org/layer"
    plans = plan_ingest.discover_collection(url, "bebauungsplan", [
        {"target": "by-passau/bebauungsplaene", "url": url, "collection": True}
    ], Client())

    assert [plan["plan_id"] for plan in plans] == ["PA-1", "PA-2"]
    assert [query["resultOffset"] for query in queries] == [0, 1]
    assert all(query["orderByFields"] == "PLANID ASC" for query in queries)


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
        self.documents = {}
        self.evidence = []

    def execute(self, query, params):
        if "SELECT plan_type" in query:
            return CatalogCursor(self.plans.get(params[0]))
        if "SELECT document_type, source_url" in query:
            document = self.documents.get((params[0], params[1]))
            return CatalogCursor(document[:2] if document else None)
        if "INSERT INTO municipal_plans" in query:
            self.plans[params[0]] = tuple(params[1:])
        if "INSERT INTO municipal_plan_documents" in query:
            self.documents[(params[0], params[1])] = tuple(params[2:])
        if "INSERT INTO provision_document_evidence" in query:
            self.evidence.append(params)
        return CatalogCursor(None)


class CatalogCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


def test_apply_catalog_archives_a_plan_once(monkeypatch):
    url, map_url, annex_url = (
        "https://example.org/plan.pdf", "https://example.org/map.pdf", "https://example.org/annex.pdf"
    )
    plan = inspect_catalog({"plans": [{"plan_id": "PA-44", "plan_type": "bebauungsplan",
        "title": "Plan", "source_url": url,
        "documents": [
            {"document_id": "text-v1", "document_type": "text", "url": url},
            {"document_id": "map-v1", "document_type": "map", "url": map_url},
            {"document_id": "annex-v1", "document_type": "annex", "url": annex_url},
        ],
        "provisions": [{"number": "1", "text": "Text", "valid_from": "2020-01-01"}]}]},
        [{"target": "by-passau/bebauungsplaene", "url": source_url,
          "rights": {"acquire": True, "retain": True, "display": True}}
         for source_url in (url, map_url, annex_url)])
    connection = CatalogConnection()
    calls = []
    monkeypatch.setattr(plan_ingest, "database_conninfo", lambda: "unused")
    monkeypatch.setattr(
        plan_ingest, "apply_to_db",
        lambda records, *args, **kwargs: calls.append((records, kwargs)),
    )
    archived = ("doc-id", "hash", url, None, "pdf", "archive/path")
    archived_map = ("map-id", "map-hash", map_url, None, "pdf", "map/archive")
    archived_annex = ("annex-id", "annex-hash", annex_url, None, "pdf", "annex/archive")
    target = "by-passau/bebauungsplaene"
    documents = {
        (target, url): archived,
        (target, map_url): archived_map,
        (target, annex_url): archived_annex,
    }

    first = plan_ingest.apply_catalog(plan, connection, documents)
    second = plan_ingest.apply_catalog(plan, connection, documents)

    assert first["new"] == 1
    assert second["already_present"] == 1
    assert len(connection.plans) == 1
    assert len(connection.documents) == 3
    assert plan[0]["original_map_url"] == map_url
    assert len(calls) == 2
    assert all(record.plan_id == "PA-44" for records, _ in calls for record in records)
    assert all(kwargs["document"] == archived for _, kwargs in calls)
    assert connection.evidence == []
    assert connection.documents[("PA-44", "map-v1")][-1] == "map-id"
    assert connection.documents[("PA-44", "annex-v1")][-1] == "annex-id"


def test_apply_catalog_updates_map_status_after_rights_review():
    text_url, map_url = "https://example.org/text.pdf", "https://example.org/map.pdf"
    catalog = {"plans": [{
        "plan_id": "PA-49", "plan_type": "bebauungsplan", "title": "Plan",
        "source_url": text_url,
        "documents": [
            {"document_id": "text", "document_type": "text", "url": text_url},
            {"document_id": "map", "document_type": "map", "url": map_url},
        ],
    }]}
    text_source = {"target": "by-passau/bebauungsplaene", "url": text_url,
                   "rights": {"acquire": True, "retain": True, "display": True}}
    map_source = {"target": "by-passau/bebauungsplaene", "url": map_url, "rights": {}}
    connection = CatalogConnection()

    plan_ingest.apply_catalog(inspect_catalog(catalog, [text_source, map_source]), connection)
    plan_ingest.apply_catalog(
        inspect_catalog(catalog, [text_source, {**map_source,
            "rights": {"acquire": True, "retain": True, "display": True}}]),
        connection,
    )

    assert connection.plans["PA-49"][-2:] == (map_url, "available")
    assert connection.documents[("PA-49", "map")][-2:] == ("permitted", None)


def test_apply_catalog_rejects_reused_document_id_for_another_url():
    text_url = "https://example.org/text.pdf"
    first = inspect_catalog({"plans": [{
        "plan_id": "PA-50", "plan_type": "bebauungsplan", "title": "Plan",
        "source_url": text_url,
        "documents": [{"document_id": "map", "document_type": "map",
                       "url": "https://example.org/map-a.pdf"}],
    }]}, [])[0]
    changed = inspect_catalog({"plans": [{
        "plan_id": "PA-50", "plan_type": "bebauungsplan", "title": "Plan",
        "source_url": text_url,
        "documents": [{"document_id": "map", "document_type": "map",
                       "url": "https://example.org/map-b.pdf"}],
    }]}, [])[0]
    connection = CatalogConnection()
    plan_ingest.apply_catalog([first], connection)

    with pytest.raises(ValueError, match="Existing plan document identity changed"):
        plan_ingest.apply_catalog([changed], connection)


def test_acquire_documents_isolates_incomplete_annex_from_other_plans(monkeypatch, tmp_path):
    import io

    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    pdf = io.BytesIO()
    writer.write(pdf)
    annex_url, text_url = "https://example.org/annex.pdf", "https://example.org/text.pdf"

    monkeypatch.setattr(
        plan_ingest, "fetch_original",
        lambda url: pdf.getvalue() if url == annex_url else b"text",
    )
    plans = [
        {"plan_type": "bebauungsplan", "plan_id": "PA-47", "source_url": text_url,
         "provisions": [{"text": "held"}], "publication_status": "validated_text",
         "documents": [{"document_id": "annex", "document_type": "annex", "url": annex_url,
                        "required": True, "page_count": 2, "rights_status": "permitted"}]},
        {"plan_type": "bebauungsplan", "plan_id": "PA-48", "source_url": text_url,
         "provisions": [], "publication_status": "metadata_only",
         "documents": [{"document_id": "text", "document_type": "text", "url": text_url,
                        "required": False, "rights_status": "permitted"}]},
    ]
    sources = [{"target": "by-passau/bebauungsplaene", "url": url,
                "rights": {"acquire": True, "retain": True}, "extraction_method": "pdf"}
               for url in (annex_url, text_url)]

    archived = plan_ingest.acquire_documents(plans, sources, tmp_path)

    assert plans[0]["publication_status"] == "blocked_required_document"
    assert plans[0]["provisions"] == []
    assert "page count differs" in plans[0]["documents"][0]["acquisition_error"]
    assert ("by-passau/bebauungsplaene", text_url) in archived
