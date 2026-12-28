"""Report Passau coverage gaps and publish only statutes verified against the Amtsblatt."""

import argparse
import hashlib
import json
import re
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from bs4 import BeautifulSoup

from ingest.load_all import (
    VersionRecord,
    apply_to_db,
    normalize_text,
    parse_german_or_iso_date,
    sha256_text,
)
from ingest.registry import (
    DEFAULT_REGISTRY,
    archive_original,
    read_sources,
    require_publication,
    targets,
)
from store.queries import database_conninfo

STATUTES = {
    "by-passau/stpls": ("StplS", "Stellplatzsatzung der Stadt Passau"),
    "by-passau/werbeanlagen": (
        "Werbeanlagensatzung",
        "Werbeanlagensatzung der Stadt Passau",
    ),
    "by-passau/stadtbild": (
        "Stadtbildsatzung",
        "Satzung zum Schutz des Stadtbildes Passau",
    ),
}
PROVISION = re.compile(r"§\s*(\d+[a-z]?)", re.IGNORECASE)


def inspect_html(original, source):
    soup = BeautifulSoup(original, "html.parser")
    metadata = soup.select("#doc-metadata")
    if len(metadata) != 1:
        raise ValueError("Source metadata is missing or ambiguous")
    meta_text = normalize_text(metadata[0].get_text(" "))
    abbreviation, _ = STATUTES[source["target"]]
    dates = re.findall(r"\bText gilt ab:\s*(\d{2}\.\d{2}\.\d{4})\b", meta_text)
    if len(dates) != 1 or meta_text != f"{abbreviation} Text gilt ab: {dates[0]}":
        raise ValueError("Source identity or commencement metadata is ambiguous")
    if source.get("source_abbreviation") != abbreviation:
        raise ValueError("Registered source identity does not match the Passau target")
    start = parse_german_or_iso_date(dates[0])
    if start is None:
        raise ValueError("Invalid source commencement date")
    provisions = {}
    for container in soup.select("div.cont"):
        number = container.select_one(".paraheading .paranr")
        if not number:
            raise ValueError("Unrecognized or incomplete provision structure")
        label = normalize_text(number.get_text(" "))
        match = PROVISION.fullmatch(label)
        body = container.select(".paratext")
        if not match or label in provisions or not body:
            raise ValueError(f"Invalid or duplicate provision: {label}")
        if container.select_one("img, table, object, svg, iframe, script, style"):
            raise ValueError(f"Unsupported provision structure: {label}")
        title = container.select_one(".paratitel")
        title_text = normalize_text(title.get_text(" ")) if title else None
        if title:
            title.decompose()
        heading = container.select_one(".paraheading")
        heading.decompose()
        text = normalize_text(container.get_text(" "))
        if not text:
            raise ValueError(f"Missing provision text: {label}")
        provisions[label] = (title_text, text)
    if not provisions:
        raise ValueError("No provisions found")
    for item in soup.select("#doc-metadata, div.cont"):
        item.decompose()
    if normalize_text(soup.get_text(" ")):
        raise ValueError("Unrecognized source text requires review")
    return start, provisions


def verify_promulgation(original, promulgation, source, evidence):
    start, consolidated = inspect_html(original, source)
    abbreviation, _ = STATUTES[source["target"]]
    if evidence.get("source_abbreviation") != abbreviation:
        raise ValueError("Registered Amtsblatt identity does not match the Passau target")
    soup = BeautifulSoup(promulgation, "html.parser")
    metadata = soup.select("#doc-metadata")
    if len(metadata) != 1 or normalize_text(metadata[0].get_text(" ")) != abbreviation:
        raise ValueError("Amtsblatt metadata is missing or ambiguous")
    remaining = BeautifulSoup(str(soup), "html.parser")
    for item in remaining.select("#doc-metadata, div.cont"):
        item.decompose()
    commencement = normalize_text(remaining.get_text(" "))
    match = re.fullmatch(r"Diese Satzung tritt am (\d{2}\.\d{2}\.\d{4}) in Kraft\.", commencement)
    if not match or parse_german_or_iso_date(match.group(1)) != start:
        raise ValueError("Amtsblatt commencement does not match the consolidation")
    published = {}
    for container in soup.select("div.cont"):
        number = container.select_one(".paraheading .paranr")
        if not number:
            raise ValueError("Unrecognized Amtsblatt provision structure")
        label = normalize_text(number.get_text(" "))
        if not PROVISION.fullmatch(label) or label in published:
            raise ValueError(f"Invalid or duplicate Amtsblatt provision: {label}")
        if container.select_one("img, table, object, svg, iframe, script, style"):
            raise ValueError(f"Unsupported Amtsblatt provision structure: {label}")
        title = container.select_one(".paratitel")
        title_text = normalize_text(title.get_text(" ")) if title else None
        if title:
            title.decompose()
        container.select_one(".paraheading").decompose()
        published[label] = (title_text, normalize_text(container.get_text(" ")))
    if published != consolidated:
        raise ValueError("Amtsblatt wording does not match the consolidation")
    return start, consolidated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--target")
    parser.add_argument("--source-url")
    parser.add_argument("--html", type=Path)
    parser.add_argument("--promulgation-url")
    parser.add_argument("--promulgation-html", type=Path)
    parser.add_argument("--archive-dir", type=Path, default=Path("data/originals"))
    args = parser.parse_args()
    if bool(args.html) != bool(args.source_url):
        parser.error("--html and --source-url must be provided together")
    if bool(args.promulgation_html) != bool(args.promulgation_url):
        parser.error("--promulgation-html and --promulgation-url must be provided together")
    if args.target and args.target not in STATUTES:
        parser.error("Passau publication currently supports only the three registered statutes")
    if args.apply and (not args.target or not args.html or not args.promulgation_html):
        parser.error("--apply requires --target, --html and --promulgation-html")

    sources = read_sources(args.registry)
    if args.apply:
        source = require_publication(sources, args.target, args.source_url)
        evidence = require_publication(sources, args.target, args.promulgation_url)
        if source["extraction_method"] != "passau-statute-html":
            raise ValueError("Source is not a Passau statute consolidation")
        if evidence["extraction_method"] != "passau-amtsblatt-html":
            raise ValueError("Source is not Passau Amtsblatt evidence")
        start, provisions = verify_promulgation(
            args.html.read_bytes(), args.promulgation_html.read_bytes(), source, evidence
        )
        short_name, title = STATUTES[args.target]
        records = []
        for label, (provision_title, text) in provisions.items():
            number = PROVISION.fullmatch(label).group(1).lower()
            provision_id = f"{args.target}/sec-{number}"
            records.append(
                VersionRecord(
                    args.target,
                    provision_id,
                    number,
                    provision_title,
                    f"{provision_id}/{start.isoformat()}",
                    text,
                    start,
                    None,
                    None,
                    True,
                    sha256_text(text),
                    args.source_url,
                )
            )
        documents = []
        for original, registered in (
            (args.html.read_bytes(), source),
            (args.promulgation_html.read_bytes(), evidence),
        ):
            digest, path = archive_original(original, args.archive_dir)
            method, url = registered["extraction_method"], registered["url"]
            doc_id = hashlib.sha256(f"{digest}\n{url}\n{method}".encode()).hexdigest()
            documents.append((doc_id, digest, url, datetime.now(UTC), method, str(path)))
        from graph.build_graph import build_edges
        from store.embed_provisions import embed_missing

        database_url = database_conninfo()
        with psycopg.connect(database_url) as conn:
            counts = apply_to_db(
                records,
                database_url,
                document=documents[0],
                law=(args.target, short_name, title, "municipal", "Stadt Passau", "de-by-passau"),
                connection=conn,
            )
            conn.execute(
                """INSERT INTO document_versions
                (id, content_hash, source_url, retrieved_at, extraction_method, archive_path)
                VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE
                SET archive_path = EXCLUDED.archive_path""",
                documents[1],
            )
            for record in records:
                conn.execute(
                    """INSERT INTO provision_document_evidence
                    (provision_version_id, document_version_id) VALUES (%s, %s)
                    ON CONFLICT DO NOTHING""",
                    (record.version_id, documents[1][0]),
                )
            with redirect_stdout(sys.stderr):
                build_edges(database_url, apply=True, connection=conn)
                embed_missing(database_url, apply=True, connection=conn)
        print(json.dumps({"target": args.target, "status": "published", "counts": dict(counts)}))
        return

    report = []
    for target in targets():
        if target["jurisdiction"] != "passau" or (args.target and target["id"] != args.target):
            continue
        matches = [source for source in sources if source["target"] == target["id"]]
        if not matches:
            status, reason = "source_unconfigured", "No source is registered for this target"
        elif any(
            source["rights"].get(key) is False
            for source in matches
            for key in ("acquire", "retain", "display")
        ):
            status, reason = "rights_denied", "Acquisition, retention or display is not permitted"
        elif any(
            any(source["rights"].get(key) is not True for key in ("acquire", "retain", "display"))
            for source in matches
        ):
            status, reason = (
                "rights_unknown",
                "Acquisition, retention and display rights need review",
            )
        else:
            status, reason = (
                "not_inspected",
                "Consolidation and Amtsblatt evidence need verification",
            )
        item = {**target, "status": status, "review_reason": reason, "sources": matches}
        if args.target and args.html and args.promulgation_html and status == "not_inspected":
            source = require_publication(sources, args.target, args.source_url)
            evidence = require_publication(sources, args.target, args.promulgation_url)
            if (
                source["extraction_method"] != "passau-statute-html"
                or evidence["extraction_method"] != "passau-amtsblatt-html"
            ):
                raise ValueError(
                    "Registered sources are not a Passau consolidation and Amtsblatt pair"
                )
            start, provisions = verify_promulgation(
                args.html.read_bytes(), args.promulgation_html.read_bytes(), source, evidence
            )
            item.update(
                status="verified",
                valid_from=start.isoformat(),
                verified_provisions=sorted(provisions),
                gaps=[],
            )
        report.append(item)
    print(json.dumps({"targets": report}, ensure_ascii=True))


if __name__ == "__main__":
    main()
