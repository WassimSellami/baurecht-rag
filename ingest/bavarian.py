"""Report acquisition and rights gaps for the selected Bavarian instruments."""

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
from store.queries import _CITATION_ONLY_RE, citation_law_id, database_conninfo


def inspect_html(original, source):
    soup = BeautifulSoup(original, "html.parser")
    metadata = soup.select_one("#doc-metadata")
    text = metadata.get_text(" ", strip=True) if metadata else ""
    dates = re.findall(r"\bText gilt ab:\s*(\d{2}\.\d{2}\.\d{4})\b", text)
    if len(dates) != 1 or not metadata.select_one("b"):
        raise ValueError("Missing or ambiguous source identity or version date")
    if metadata.select_one("b").get_text(strip=True) != source["source_abbreviation"]:
        raise ValueError("Source identity does not match registered target")
    start = parse_german_or_iso_date(dates[0])
    if start is None:
        raise ValueError("Invalid source version date")
    ends = re.findall(r"\bGesamtvorschrift gilt bis:\s*(\d{2}\.\d{2}\.\d{4})\b", text)
    if len(ends) > 1 or ("Gesamtvorschrift gilt bis:" in text and not ends):
        raise ValueError("Missing or ambiguous source end date")
    end = parse_german_or_iso_date(ends[0]) if ends else None
    if end is not None and end < start:
        raise ValueError("Source end date precedes start date")
    provisions, gaps, seen = [], [], set()
    for container in soup.select("div.cont"):
        number = container.select_one(".paraheading .paranr")
        if number:
            label = number.get_text(" ", strip=True)
            match = re.fullmatch(r"(Art\.|§)\s*(\d+[a-z]?)", label, re.IGNORECASE)
            if not match or label in seen:
                raise ValueError(f"Invalid or duplicate provision: {label}")
            seen.add(label)
            body = container.select(".paratext")
            if not body or not any(normalize_text(part.get_text(" ")) for part in body):
                gaps.append({"part": label, "reason": "missing provision text"})
            else:
                if container.select_one("img, table, object, svg, iframe"):
                    gaps.append({"part": label, "reason": "unsupported provision structure"})
                    continue
                provisions.append(label)
        else:
            heading = container.find(re.compile(r"^h[1-6]$"))
            label = normalize_text(heading.get_text(" ")) if heading else ""
            if re.match(r"^(Anlage|Anhang)\b", label, re.IGNORECASE):
                gaps.append(
                    {"part": label, "reason": "annex requires separate rights and structure review"}
                )
            elif container.select_one(".paratext, .paraheading"):
                gaps.append(
                    {"part": label or "unknown", "reason": "unrecognized provision structure"}
                )
    if not provisions:
        raise ValueError(f"No provisions found: {gaps}")
    gaps.append({"part": "document", "reason": "completeness and commencement not verified"})
    return {
        "status": "partial",
        "valid_from": start.isoformat(),
        "valid_to": end.isoformat() if end else None,
        "effective_date_verified": False,
        "provisions": len(provisions),
        "gaps": gaps,
    }


def verify_promulgation(original, promulgation, source):
    info = inspect_html(original, source)
    if any(gap["part"] != "document" for gap in info["gaps"]):
        raise ValueError(f"Unsupported or incomplete source requires review: {info['gaps']}")
    consolidation_soup = BeautifulSoup(original, "html.parser")
    if len(consolidation_soup.select("#doc-metadata")) != 1:
        raise ValueError("Consolidation metadata is ambiguous")
    if any(
        not container.select_one(".paraheading .paranr")
        for container in consolidation_soup.select("div.cont")
    ):
        raise ValueError("Unrecognized source content requires review")
    if info["valid_to"] is not None:
        raise ValueError("Source end date requires separate promulgation review")
    metadata = consolidation_soup.select_one("#doc-metadata")
    source_start = parse_german_or_iso_date(info["valid_from"])
    if (
        normalize_text(metadata.get_text(" "))
        != f"{source['source_abbreviation']} Text gilt ab: {source_start:%d.%m.%Y}"
    ):
        raise ValueError("Consolidation metadata is ambiguous")
    for element in consolidation_soup.select("div.cont, #doc-metadata"):
        element.decompose()
    if normalize_text(consolidation_soup.get_text(" ")):
        raise ValueError("Unrecognized consolidation text requires review")
    soup = BeautifulSoup(promulgation, "html.parser")
    if len(soup.select("#doc-metadata")) != 1:
        raise ValueError("Promulgation metadata is ambiguous")
    identity = soup.select_one("#doc-metadata b")
    if not identity or identity.get_text(strip=True) != source["source_abbreviation"]:
        raise ValueError("Promulgation identity does not match the consolidation")
    if (
        normalize_text(soup.select_one("#doc-metadata").get_text(" "))
        != source["source_abbreviation"]
    ):
        raise ValueError("Promulgation metadata is ambiguous")
    if any(
        not container.select_one(".paraheading .paranr") for container in soup.select("div.cont")
    ):
        raise ValueError("Unrecognized promulgation content requires review")
    for element in soup.select("div.cont, #doc-metadata"):
        element.decompose()
    text = normalize_text(soup.get_text(" "))
    match = re.fullmatch(
        r"(?:Dieses Gesetz|Diese Verordnung) tritt am (\d{2}\.\d{2}\.\d{4}) in Kraft\.",
        text,
    )
    if not match:
        raise ValueError("Promulgation commencement is missing or ambiguous")
    start = parse_german_or_iso_date(match.group(1))
    if not start or start.isoformat() != info["valid_from"]:
        raise ValueError("Promulgation commencement does not match the consolidation")

    def provisions(document):
        result = {}
        for container in BeautifulSoup(document, "html.parser").select("div.cont"):
            heading = container.select_one(".paraheading")
            number = heading.select_one(".paranr") if heading else None
            if not number:
                continue
            label = number.get_text(" ", strip=True)
            if label in result or not re.fullmatch(
                r"(?:Art\.|§)\s*\d+[a-z]?", label, re.IGNORECASE
            ):
                raise ValueError("Ambiguous provision in source evidence")
            if container.select_one("img, table, object, svg, iframe, script, style"):
                raise ValueError("Unsupported provision structure in source evidence")
            title = heading.select_one(".paratitel")
            title_text = normalize_text(title.get_text(" ")) if title else None
            heading.decompose()
            result[label] = (title_text, normalize_text(container.get_text(" ")))
        return result

    consolidated = provisions(original)
    published = provisions(promulgation)
    if not consolidated or published != consolidated:
        raise ValueError("Promulgated wording does not match the consolidation")
    if any(
        re.search(
            r"\b(?:ab|bis|seit|erst|frühestens|spätestens|gilt|gelten|geltung|wirksam|inkrafttreten|in kraft|außer kraft|tritt|treten|anwendbar|anzuwenden|befristet)\b",
            f"{title or ''} {text}",
            re.IGNORECASE,
        )
        for title, text in consolidated.values()
    ):
        raise ValueError("Provision timing is ambiguous and requires review")
    for label in consolidated:
        citation = _CITATION_ONLY_RE.fullmatch(f"{source['source_abbreviation']} {label}")
        if citation is None or citation_law_id(citation) != source["target"]:
            raise ValueError("Provision marker does not match the registered instrument")
        if not match.group(0).startswith(
            "Dieses Gesetz" if label.casefold().startswith("art.") else "Diese Verordnung"
        ):
            raise ValueError("Promulgation instrument type does not match the provision")
    return {
        **info,
        "effective_date_verified": True,
        "verified_provisions": sorted(consolidated),
        "gaps": [{"part": "document", "reason": "completeness not verified"}],
    }, consolidated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--target")
    parser.add_argument("--html", type=Path)
    parser.add_argument("--source-url")
    parser.add_argument("--promulgation-url")
    parser.add_argument("--promulgation-html", type=Path)
    parser.add_argument("--archive-dir", type=Path, default=Path("data/originals"))
    args = parser.parse_args()
    if (args.html and not args.source_url) or (args.source_url and not args.target):
        parser.error("--html requires --source-url, and --source-url requires --target")
    if args.apply and (not args.target or not args.source_url):
        parser.error("--apply requires --target and --source-url")
    if bool(args.promulgation_url) != bool(args.promulgation_html) or (
        args.promulgation_url and not args.html
    ):
        parser.error("--promulgation-url and --promulgation-html require each other and --html")
    sources = read_sources(args.registry)
    if args.apply:
        source = require_publication(sources, args.target, args.source_url)
        if source["extraction_method"] != "bayern-recht-html":
            raise ValueError("Source is not a Bavarian consolidation")
        target = next(
            (t for t in targets() if t["id"] == args.target and t["jurisdiction"] == "bavarian"),
            None,
        )
        if target is None:
            raise ValueError("Target is not a Bavarian instrument")
        if not args.html or not args.promulgation_url:
            raise ValueError(
                "Publication is withheld until provision dates are verified against promulgation evidence"
            )
        evidence = require_publication(sources, args.target, args.promulgation_url)
        if evidence["extraction_method"] != "bavarian-promulgation-html":
            raise ValueError("Source is not a Bavarian promulgation")
        original, gazette = args.html.read_bytes(), args.promulgation_html.read_bytes()
        info, provisions = verify_promulgation(original, gazette, source)
        start = parse_german_or_iso_date(info["valid_from"])
        end = parse_german_or_iso_date(info["valid_to"])
        records = []
        for label, (title, text) in provisions.items():
            match = re.fullmatch(r"(Art\.|§)\s*(\d+[a-z]?)", label, re.IGNORECASE)
            number = match.group(2).lower()
            provision_id = (
                f"{args.target}/{'art' if match.group(1).lower() == 'art.' else 'sec'}-{number}"
            )
            records.append(
                VersionRecord(
                    args.target,
                    provision_id,
                    number,
                    title,
                    f"{provision_id}/{start.isoformat()}",
                    text,
                    start,
                    end,
                    None,
                    True,
                    sha256_text(text),
                    args.source_url,
                )
            )
        documents = []
        for contents, item in ((original, source), (gazette, evidence)):
            digest, path = archive_original(contents, args.archive_dir)
            method, url = item["extraction_method"], item["url"]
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
                law=(
                    args.target,
                    target["name"],
                    target["name"],
                    "state",
                    "Freistaat Bayern",
                    "de-by",
                ),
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
        print(
            json.dumps(
                {
                    **info,
                    "target": args.target,
                    "source_url": args.source_url,
                    "promulgation_url": args.promulgation_url,
                    "counts": dict(counts),
                },
                ensure_ascii=True,
            )
        )
        return
    report = []
    for target in targets():
        if target["jurisdiction"] != "bavarian":
            continue
        if args.target and target["id"] != args.target:
            continue
        matches = [source for source in sources if source["target"] == target["id"]]
        entries = []
        for source in matches:
            rights = source["rights"]
            decisions = [rights.get(key) for key in ("acquire", "retain", "display")]
            status = "rights_denied" if False in decisions else "rights_unknown"
            if all(value is True for value in decisions):
                status = "not_inspected"
            item = {"source_url": source["url"], "rights": rights, "status": status}
            if args.html and source["url"] == args.source_url and status == "not_inspected":
                if args.promulgation_url:
                    evidence = require_publication(sources, args.target, args.promulgation_url)
                    if evidence["extraction_method"] != "bavarian-promulgation-html":
                        raise ValueError("Source is not a Bavarian promulgation")
                    info, _ = verify_promulgation(
                        args.html.read_bytes(), args.promulgation_html.read_bytes(), source
                    )
                    item.update(info)
                else:
                    item.update(inspect_html(args.html.read_bytes(), source))
            entries.append(item)
        report.append(
            {
                **target,
                **(
                    entries[0]
                    if entries
                    else {"source_url": None, "rights": {}, "status": "source_unconfigured"}
                ),
                "additional_sources": entries[1:],
            }
        )
    if args.target and not report:
        parser.error("target is not a selected Bavarian instrument")
    if args.html and not any(
        s["url"] == args.source_url and s["target"] == args.target for s in sources
    ):
        parser.error("source URL is not registered for the target")
    print(json.dumps({"targets": report}, ensure_ascii=True))


if __name__ == "__main__":
    main()
