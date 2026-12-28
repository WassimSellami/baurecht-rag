"""Validate and import a curated Passau plan catalogue export."""

import argparse
import hashlib
import io
import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import psycopg
from pypdf import PdfReader
from pypdf.errors import PdfReadError, PdfStreamError

from ingest.load_all import VersionRecord, apply_to_db, normalize_text, sha256_text
from ingest.registry import archive_original, fetch_original, read_sources
from store.queries import database_conninfo

PLAN_TYPES = {"bebauungsplan", "flaechennutzungsplan"}
DOCUMENT_TYPES = {"text", "map", "amendment", "annex"}
RIGHTS = ("acquire", "retain", "display")
ARCGIS_LINK_FIELDS = (
    "TEXTURL", "BEGRURL", "BESCHRURL", "GEOREFURL", "LIEGURL", "RECHTSURL", "LEGENDEURL"
)


def _target(plan_type: str) -> str:
    family = "bebauungsplaene" if plan_type == "bebauungsplan" else "flaechennutzungsplaene"
    return f"by-passau/{family}"


def _rights_status(source: dict) -> str:
    rights = source["rights"]
    if any(rights.get(right) is False for right in RIGHTS):
        return "denied"
    return "permitted" if all(rights.get(right) is True for right in RIGHTS) else "unknown"


def _discovered_documents(links: dict) -> list[dict]:
    documents, seen = [], set()
    for kind, field in (
        ("text", "texturl"),
        ("map", "georefurl"),
        ("map", "legendeurl"),
        ("annex", "begrurl"),
        ("annex", "beschrurl"),
    ):
        url = links.get(field)
        if not url or (kind, url) in seen:
            continue
        seen.add((kind, url))
        documents.append({
            "document_id": hashlib.sha256(f"{kind}\n{url}".encode()).hexdigest()[:24],
            "document_type": kind,
            "url": url,
        })
    return documents


def discover_collection(
    collection_url: str, plan_type: str, sources: list[dict], client=httpx
) -> list[dict]:
    """Discover plan identities and linked source URLs from a registered ArcGIS layer."""
    if plan_type not in PLAN_TYPES:
        raise ValueError(f"Invalid plan type: {plan_type}")
    target = _target(plan_type)
    if not any(
        source.get("collection") is True
        and source["target"] == target
        and source["url"] == collection_url
        for source in sources
    ):
        raise ValueError(f"Unregistered plan collection for {target}: {collection_url}")
    result, by_id, offset = [], {}, 0
    while True:
        response = client.get(
            f"{collection_url.rstrip('/')}/query",
            params={
                "where": "1=1",
                "outFields": ",".join(("PLANID", "NAME", *ARCGIS_LINK_FIELDS)),
                "orderByFields": "PLANID ASC",
                "returnGeometry": "false",
                "f": "json",
                "resultOffset": offset,
                "resultRecordCount": 1000,
            },
            timeout=120,
            follow_redirects=False,
        )
        response.raise_for_status()
        payload = response.json()
        if "error" in payload:
            raise ValueError(f"ArcGIS collection query failed: {payload['error']}")
        features = payload.get("features", [])
        for feature in features:
            attributes = feature.get("attributes", {})
            plan_id = str(attributes.get("PLANID") or "").strip()
            title = str(attributes.get("NAME") or "").strip()
            if not plan_id or not title:
                continue
            links = {
                field.lower(): str(attributes[field]).strip()
                for field in ARCGIS_LINK_FIELDS
                if attributes.get(field)
            }
            if plan_id in by_id:
                plan = by_id[plan_id]
                plan["discovery_links"].update(links)
                plan["documents"] = _discovered_documents(plan["discovery_links"])
                if plan["source_url"] == collection_url and links.get("texturl"):
                    plan["source_url"] = links["texturl"]
                continue
            plan = {
                "plan_id": plan_id,
                "plan_type": plan_type,
                "title": title,
                "source_url": links.get("texturl", collection_url),
                "documents": _discovered_documents(links),
                "provisions": [],
                "discovery_links": links,
            }
            by_id[plan_id] = plan
            result.append(plan)
        if not payload.get("exceededTransferLimit") and len(features) < 1000:
            break
        if not features:
            raise ValueError("ArcGIS collection reports more results but returned an empty page")
        offset += len(features)
    return result


def inspect_catalog(catalog: dict, sources: list[dict]) -> list[dict]:
    plans, seen = [], set()
    for item in catalog.get("plans", []):
        plan_id = str(item.get("plan_id", "")).strip()
        plan_type = item.get("plan_type")
        if not plan_id or plan_type not in PLAN_TYPES or plan_id in seen:
            raise ValueError(f"Missing, duplicate or invalid plan identity: {plan_id!r}")
        if not item.get("title") or not item.get("source_url"):
            raise ValueError(f"Plan {plan_id} needs a title and source URL")
        seen.add(plan_id)

        documents, document_ids = [], set()
        for document in item.get("documents", []):
            doc_id = document.get("document_id")
            kind = document.get("document_type")
            url = document.get("url")
            if not doc_id or doc_id in document_ids or kind not in DOCUMENT_TYPES or not url:
                raise ValueError(f"Invalid or duplicate document for plan {plan_id}")
            document_ids.add(doc_id)
            source = next(
                (s for s in sources if s["target"] == _target(plan_type) and s["url"] == url),
                None,
            )
            documents.append(
                {
                    **document,
                    "required": bool(document.get("required", False)),
                    "rights_status": _rights_status(source) if source else "unknown",
                }
            )

        maps = [doc for doc in documents if doc["document_type"] == "map"]
        permitted_maps = [doc for doc in maps if doc["rights_status"] == "permitted"]
        if permitted_maps:
            map_status = "available"
        elif maps and all(doc["rights_status"] == "denied" for doc in maps):
            map_status = "rights_denied"
        elif maps:
            map_status = "rights_unknown"
        else:
            map_status = "missing"

        text_documents = [doc for doc in documents if doc["document_type"] == "text"]
        source_is_permitted = any(
            doc["url"] == item["source_url"] and doc["rights_status"] == "permitted"
            for doc in text_documents
        )
        incomplete = any(
            doc["required"]
            and (
                doc["rights_status"] != "permitted"
                or (
                    doc["document_type"] == "annex"
                    and (
                        doc.get("complete") is False
                        or type(doc.get("page_count")) is not int
                        or doc["page_count"] < 1
                    )
                )
            )
            for doc in documents
        )
        provisions = []
        for provision in item.get("provisions", []):
            number = str(provision.get("number", "")).strip()
            text = normalize_text(provision.get("text", ""))
            if not number or not text:
                raise ValueError(f"Incomplete provision in plan {plan_id}")
            provisions.append({**provision, "number": number, "text": text})
        if incomplete or not source_is_permitted:
            provisions = []

        requested_map = item.get("original_map_url")
        original_map_url = next(
            (doc["url"] for doc in permitted_maps if not requested_map or doc["url"] == requested_map),
            None,
        )
        status = (
            "blocked_required_document"
            if incomplete
            else "blocked_source_rights"
            if item.get("provisions") and not source_is_permitted
            else "validated_text"
            if provisions
            else "metadata_only"
        )
        plans.append(
            {
                **item,
                "plan_id": plan_id,
                "plan_type": plan_type,
                "documents": documents,
                "original_map_url": original_map_url,
                "map_status": map_status,
                "provisions": provisions,
                "publication_status": status,
            }
        )
    return plans


def acquire_documents(plans: list[dict], sources: list[dict], archive_dir: Path) -> dict:
    """Download permitted plan documents, archive their bytes and verify required annex pages."""
    archived = {}
    for plan in plans:
        for document in plan["documents"]:
            if document["rights_status"] != "permitted":
                continue
            try:
                source = next(
                    s for s in sources
                    if s["target"] == _target(plan["plan_type"])
                    and s["url"] == document["url"]
                )
                if source["rights"].get("acquire") is not True or source["rights"].get("retain") is not True:
                    raise ValueError(f"Cannot acquire or retain plan document: {document['url']}")
                original = fetch_original(document["url"])
                if document["required"] and document["document_type"] == "annex":
                    if type(document.get("page_count")) is not int or document["page_count"] < 1:
                        raise ValueError(
                            f"Required annex page count is missing: {document['document_id']}"
                        )
                    try:
                        actual_pages = len(PdfReader(io.BytesIO(original)).pages)
                    except (PdfReadError, PdfStreamError, OSError, ValueError) as exc:
                        raise ValueError(
                            f"Cannot verify required annex pages: {document['url']}"
                        ) from exc
                    if actual_pages != document["page_count"]:
                        raise ValueError(
                            f"Required annex page count differs for {document['document_id']}: "
                            f"expected {document['page_count']}, found {actual_pages}"
                        )
                digest, path = archive_original(original, archive_dir)
                method = source["extraction_method"]
                doc_id = hashlib.sha256(
                    f"{digest}\n{document['url']}\n{method}".encode()
                ).hexdigest()
                archived[(_target(plan["plan_type"]), document["url"])] = (
                    doc_id, digest, document["url"], datetime.now(UTC), method, str(path)
                )
            except (httpx.HTTPError, OSError, ValueError) as exc:
                document["acquisition_error"] = str(exc)
                if document["url"] == plan["source_url"]:
                    plan["provisions"] = []
                    plan["publication_status"] = "blocked_source_unavailable"
                if document["required"] and document["document_type"] == "annex":
                    plan["provisions"] = []
                    plan["publication_status"] = "blocked_required_document"
                if document["document_type"] == "map":
                    plan["map_status"] = "missing"
                    plan["original_map_url"] = None
    return archived


def apply_catalog(plans: list[dict], conn, documents: dict | None = None) -> dict:
    counts = {"new": 0, "already_present": 0, "provisions": 0}
    documents = documents or {}
    for plan in plans:
        law_id = _target(plan["plan_type"])
        name = "Bebauungspläne" if plan["plan_type"] == "bebauungsplan" else "Flächennutzungspläne"
        conn.execute(
            """INSERT INTO laws (id, short_name, title, level, issuer, place_id)
            VALUES (%s, %s, %s, 'municipal', 'Stadt Passau', 'de-by-passau')
            ON CONFLICT (id) DO NOTHING""",
            (law_id, name, f"{name} der Stadt Passau"),
        )
        values = (
            plan["plan_type"], plan["title"], plan["source_url"],
            plan.get("original_map_url"), plan["map_status"],
        )
        existing = conn.execute(
            """SELECT plan_type, title, source_url, original_map_url, map_status
            FROM municipal_plans WHERE plan_id = %s""",
            (plan["plan_id"],),
        ).fetchone()
        if existing is not None and tuple(existing[:3]) != values[:3]:
            raise ValueError(f"Existing plan identity changed: {plan['plan_id']}")
        conn.execute(
            """INSERT INTO municipal_plans
            (plan_id, plan_type, title, source_url, original_map_url, map_status)
            VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (plan_id) DO UPDATE
            SET original_map_url = EXCLUDED.original_map_url,
                map_status = EXCLUDED.map_status""",
            (plan["plan_id"], *values),
        )
        counts["already_present" if existing else "new"] += 1
        for document in plan["documents"]:
            archived = documents.get((law_id, document["url"]))
            if archived is not None:
                conn.execute(
                    """INSERT INTO document_versions
                    (id, content_hash, source_url, retrieved_at, extraction_method, archive_path)
                    VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE
                    SET archive_path = EXCLUDED.archive_path""",
                    archived,
                )
        for doc in plan["documents"]:
            archived = documents.get((law_id, doc["url"]))
            existing_document = conn.execute(
                """SELECT document_type, source_url FROM municipal_plan_documents
                WHERE plan_id = %s AND document_id = %s""",
                (plan["plan_id"], doc["document_id"]),
            ).fetchone()
            if existing_document is not None and tuple(existing_document) != (
                doc["document_type"], doc["url"]
            ):
                raise ValueError(
                    f"Existing plan document identity changed: {plan['plan_id']}/"
                    f"{doc['document_id']}"
                )
            conn.execute(
                """INSERT INTO municipal_plan_documents
                (plan_id, document_id, document_type, source_url, required, rights_status,
                 document_version_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (plan_id, document_id) DO UPDATE
                SET required = EXCLUDED.required,
                    rights_status = EXCLUDED.rights_status,
                    document_version_id = COALESCE(
                        EXCLUDED.document_version_id, municipal_plan_documents.document_version_id
                    )""",
                (plan["plan_id"], doc["document_id"], doc["document_type"], doc["url"],
                 doc["required"], doc["rights_status"], archived[0] if archived else None),
            )
        records = []
        for provision in plan["provisions"]:
            provision_id = f"{law_id}/{plan['plan_id']}/{provision['number']}"
            start = date.fromisoformat(provision["valid_from"])
            records.append(
                VersionRecord(
                    law_id, provision_id, provision["number"], provision.get("title"),
                    f"{provision_id}/{start.isoformat()}", provision["text"], start, None,
                    None, bool(provision.get("effective_date_verified", False)),
                    sha256_text(provision["text"]), plan["source_url"], plan["plan_id"],
                )
            )
        if records:
            text_document = documents.get((law_id, plan["source_url"]))
            if text_document is None:
                raise ValueError(f"Archived plan text is missing: {plan['source_url']}")
            apply_to_db(
                records, database_conninfo(), document=text_document, connection=conn
            )
            counts["provisions"] += len(records)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--discover-url", help="Registered ArcGIS plan layer URL, without /query")
    parser.add_argument("--plan-type", choices=sorted(PLAN_TYPES))
    parser.add_argument("--registry", type=Path)
    parser.add_argument("--archive-dir", type=Path, default=Path("data/originals"))
    parser.add_argument("--output", type=Path, help="Write discovery JSON to this path")
    args = parser.parse_args()
    if bool(args.catalog) == bool(args.discover_url):
        parser.error("provide exactly one of --catalog or --discover-url")
    if args.discover_url and (not args.plan_type or args.apply):
        parser.error("--discover-url requires --plan-type and supports dry-run only")
    if args.discover_url:
        from ingest.registry import DEFAULT_REGISTRY

        sources = read_sources(args.registry or DEFAULT_REGISTRY)
        result = json.dumps(
            {"plans": discover_collection(args.discover_url, args.plan_type, sources)},
            ensure_ascii=True,
            indent=2,
        )
        if args.output:
            args.output.write_text(f"{result}\n", encoding="utf-8")
        else:
            print(result)
        return
    from ingest.registry import DEFAULT_REGISTRY

    sources = read_sources(args.registry or DEFAULT_REGISTRY)
    plans = inspect_catalog(json.loads(args.catalog.read_text(encoding="utf-8")), sources)
    counts = None
    if args.apply:
        documents = acquire_documents(plans, sources, args.archive_dir)
        with psycopg.connect(database_conninfo()) as conn:
            counts = apply_catalog(plans, conn, documents)
    print(json.dumps({"plans": plans, "counts": counts}, ensure_ascii=True))


if __name__ == "__main__":
    main()
