"""Validate and import a curated Passau plan catalogue export."""

import argparse
import json
from datetime import date
from pathlib import Path

import psycopg

from ingest.load_all import VersionRecord, apply_to_db, normalize_text, sha256_text
from ingest.registry import read_sources
from store.queries import database_conninfo

PLAN_TYPES = {"bebauungsplan", "flaechennutzungsplan"}
DOCUMENT_TYPES = {"text", "map", "amendment", "annex"}
RIGHTS = ("acquire", "retain", "display")


def _target(plan_type: str) -> str:
    family = "bebauungsplaene" if plan_type == "bebauungsplan" else "flaechennutzungsplaene"
    return f"by-passau/{family}"


def _rights_status(source: dict) -> str:
    rights = source["rights"]
    if any(rights.get(right) is False for right in RIGHTS):
        return "denied"
    return "permitted" if all(rights.get(right) is True for right in RIGHTS) else "unknown"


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
            if source is None:
                raise ValueError(f"Unregistered plan document for {plan_id}: {url}")
            documents.append(
                {
                    **document,
                    "required": bool(document.get("required", False)),
                    "rights_status": _rights_status(source),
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
                or (doc["document_type"] == "annex" and doc.get("complete") is not True)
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


def apply_catalog(plans: list[dict], conn) -> dict:
    counts = {"new": 0, "already_present": 0, "provisions": 0}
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
        if existing is not None and tuple(existing) != values:
            raise ValueError(f"Existing plan identity or map metadata changed: {plan['plan_id']}")
        conn.execute(
            """INSERT INTO municipal_plans
            (plan_id, plan_type, title, source_url, original_map_url, map_status)
            VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (plan_id) DO NOTHING""",
            (plan["plan_id"], *values),
        )
        counts["already_present" if existing else "new"] += 1
        for doc in plan["documents"]:
            conn.execute(
                """INSERT INTO municipal_plan_documents
                (plan_id, document_id, document_type, source_url, required, rights_status)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (plan_id, document_id) DO NOTHING""",
                (plan["plan_id"], doc["document_id"], doc["document_type"], doc["url"],
                 doc["required"], doc["rights_status"]),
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
            apply_to_db(records, database_conninfo(), connection=conn)
            counts["provisions"] += len(records)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--registry", type=Path)
    args = parser.parse_args()
    from ingest.registry import DEFAULT_REGISTRY

    sources = read_sources(args.registry or DEFAULT_REGISTRY)
    plans = inspect_catalog(json.loads(args.catalog.read_text(encoding="utf-8")), sources)
    counts = None
    if args.apply:
        with psycopg.connect(database_conninfo()) as conn:
            counts = apply_catalog(plans, conn)
    print(json.dumps({"plans": plans, "counts": counts}, ensure_ascii=True))


if __name__ == "__main__":
    main()
