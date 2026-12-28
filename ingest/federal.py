"""Inspect the selected federal consolidations and report explicit source gaps."""

import argparse
import hashlib
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psycopg

from ingest.load_all import VersionRecord, apply_to_db, normalize_text, sha256_text
from ingest.registry import (
    DEFAULT_REGISTRY,
    archive_original,
    read_sources,
    require_publication,
    source_change,
    targets,
)
from store.queries import database_conninfo

MAX_SOURCE_BYTES = 50 * 1024 * 1024
SECTION = re.compile(r"§\s*(\d+[a-z]?)", re.IGNORECASE)
SAFE_TAGS = {"text", "Content", "P", "DL", "DT", "DD", "LA", "BR"}
NOTICE_FEED = "https://www.gesetze-im-internet.de/aktuDienst-rss-feed.xml"
GAZETTE_ID = re.compile(r"\b(20\d{2})\s+I\s+Nr\.\s*(\d+[a-z]?)\b", re.IGNORECASE)


def match_notices(feed, comments):
    root = ET.fromstring(feed)
    requested = gazette_ids(comments)
    matches = []
    for item in root.findall("./channel/item"):
        title = item.findtext("title") or ""
        url = item.findtext("link") or ""
        identifier = GAZETTE_ID.search(title)
        parts = urlsplit(url)
        gazette_path = re.fullmatch(
            r"/eli/bund/bgbl[-_]1/(20\d{2})/(\d+[a-z]?)/?", parts.path, re.IGNORECASE
        )
        if (
            identifier
            and f"{identifier.group(1)}-1-{identifier.group(2).casefold()}" in requested
            and parts.scheme == "https"
            and parts.hostname in ("recht.bund.de", "www.recht.bund.de")
            and gazette_path
            and (gazette_path.group(1), gazette_path.group(2).casefold())
            == (identifier.group(1), identifier.group(2).casefold())
        ):
            matches.append({"title": title, "url": url})
    return matches


def gazette_ids(comments):
    return {
        f"{m.group(1)}-1-{m.group(2).casefold()}"
        for text in comments
        for m in GAZETTE_ID.finditer(text)
    }


def download(url):
    with httpx.stream("GET", url, timeout=120, follow_redirects=False) as response:
        response.raise_for_status()
        chunks, length = [], 0
        for chunk in response.iter_bytes():
            length += len(chunk)
            if length > MAX_SOURCE_BYTES:
                raise ValueError("Source exceeds 50 MiB")
            chunks.append(chunk)
    return b"".join(chunks)


def inspect(source, include_document=False):
    result = {"target": source["target"], "source_url": source["url"]}
    if any(source["rights"].get(right) is not True for right in ("acquire", "display")):
        return {**result, "status": "rights_unapproved"}
    try:
        original = download(source["url"])
        with zipfile.ZipFile(io.BytesIO(original)) as archive:
            xml = [entry for entry in archive.infolist() if entry.filename.lower().endswith(".xml")]
            if len(xml) != 1 or xml[0].file_size > MAX_SOURCE_BYTES:
                raise ValueError("Expected one reasonably sized XML document")
            root = ET.fromstring(archive.read(xml[0]))
            attachments = [
                entry.filename
                for entry in archive.infolist()
                if not entry.is_dir() and entry != xml[0]
            ]
        norms = root.findall("./norm")
        expected = source.get("source_abbreviation")
        identities = {n.findtext("./metadaten/jurabk") for n in norms}
        if not expected or identities != {expected}:
            raise ValueError("XML instrument identifier does not match registered target")
        sections, gaps, nonoperative, seen = [], [], [], set()
        for norm in norms:
            name = (norm.findtext("./metadaten/enbez") or "").strip()
            if not name:
                unnumbered = norm.find("./textdaten/text")
                if unnumbered is not None and " ".join(unnumbered.itertext()).strip():
                    gaps.append(
                        {
                            "part": norm.get("doknr") or "unnumbered text",
                            "reason": "unnumbered source text not indexed",
                        }
                    )
                continue
            if name == "Inhaltsübersicht":
                continue
            if name in ("Eingangsformel", "Schlussformel", "Schlußformel"):
                gaps.append({"part": name, "reason": "formal source text not indexed"})
                continue
            text = norm.find("./textdaten/text")
            title_element = norm.find("./metadaten/titel")
            title = "".join(title_element.itertext()) if title_element is not None else ""
            content = " ".join(text.itertext()).strip() if text is not None else ""
            section = SECTION.fullmatch(name)
            if section:
                number = section.group(1).casefold()
                if number in seen:
                    raise ValueError(f"Duplicate section: {name}")
                seen.add(number)
                unsupported = (
                    sorted({part.tag for part in text.iter() if part.tag not in SAFE_TAGS})
                    if text is not None
                    else []
                )
                if title_element is not None and len(title_element):
                    gaps.append({"part": name, "reason": "unsupported title structure"})
                elif unsupported:
                    gaps.append(
                        {
                            "part": name,
                            "reason": "unsupported text structure: " + ", ".join(unsupported),
                        }
                    )
                elif content:
                    sections.append(name)
                elif title.casefold() == "(weggefallen)":
                    nonoperative.append(name)
                else:
                    gaps.append({"part": name, "reason": "missing section text"})
            elif name.startswith(("Anlage", "Anhang")):
                gaps.append({"part": name, "reason": "annex structure not yet validated"})
            else:
                gaps.append({"part": name, "reason": "unhandled document part"})
        if not sections:
            raise ValueError("No operative sections found")
        notices = [
            " ".join(n.itertext()).strip() for n in root.findall(".//standangabe/standkommentar")
        ]
        info = {
            **result,
            "status": "partial" if gaps else "source_available",
            "sections": len(sections),
            "nonoperative": nonoperative,
            "gaps": gaps,
            "attachments": attachments,
            "amendment_notices": notices,
            "content_hash": hashlib.sha256(original).hexdigest(),
        }
        if include_document:
            info["_original"] = original
            info["_norms"] = norms
        return info
    except (httpx.HTTPError, OSError, ValueError, ET.ParseError, zipfile.BadZipFile) as exc:
        return {**result, "status": "source_unavailable", "reason": str(exc)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--target", help="Selected federal target to import")
    parser.add_argument("--source-url", help="Select one registered consolidation URL")
    parser.add_argument("--notice-url", help="Registered federal gazette notice RSS source")
    parser.add_argument("--valid-from", type=date.fromisoformat)
    parser.add_argument("--archive-dir", type=Path, default=Path("data/originals"))
    parser.add_argument(
        "--check-notices", action="store_true", help="Match recent federal gazette notices"
    )
    parser.add_argument(
        "--check-changes", action="store_true", help="Compare sources with recorded observations"
    )
    parser.add_argument("--notice-feed", type=Path, help="Use a local RSS notice feed")
    args = parser.parse_args()
    if args.source_url and not args.target:
        parser.error("--source-url requires --target")
    if args.dry_run and args.valid_from:
        parser.error("--valid-from is only used with --apply")
    if args.dry_run and args.notice_url and not (args.check_notices or args.notice_feed):
        parser.error("previewing --notice-url requires --check-notices or --notice-feed")
    sources = read_sources(args.registry)
    federal_targets = [target for target in targets() if target["jurisdiction"] == "federal"]
    if args.target:
        federal_targets = [target for target in federal_targets if target["id"] == args.target]
        if not federal_targets:
            parser.error("target is not a selected federal instrument")
    federal_sources = [
        source
        for source in sources
        if source["target"].startswith("de/")
        and source.get("extraction_method") == "gesetze-im-internet-xml"
        and (not args.target or source["target"] == args.target)
        and (not args.source_url or source["url"] == args.source_url)
    ]
    if args.apply:
        if args.check_notices or args.notice_feed or args.check_changes:
            parser.error("--check-notices, --check-changes and --notice-feed are preview-only")
        if not args.target or not args.valid_from:
            parser.error("--apply requires --target and --valid-from")
        candidates = [
            s
            for s in federal_sources
            if s["target"] == args.target and (not args.source_url or s["url"] == args.source_url)
        ]
        if len(candidates) != 1:
            parser.error("select exactly one configured consolidation using --source-url if needed")
        source = candidates[0]
        require_publication(sources, args.target, source["url"])
        result = inspect(source, include_document=True)
        if result["status"] not in ("partial", "source_available"):
            raise ValueError(f"Source cannot be imported: {result}")
        norms = result.pop("_norms")
        original = result.pop("_original")
        notice_original = None
        matching = []
        if args.notice_url:
            notice_source = require_publication(sources, args.target, args.notice_url)
            if notice_source["extraction_method"] != "federal-update-rss":
                raise ValueError("Notice source must be a registered federal-update-rss feed")
            notice_original = download(args.notice_url)
            matching = match_notices(notice_original, result["amendment_notices"])
            if not matching:
                raise ValueError("No gazette notice matches the consolidated source")
        excluded = {item["part"] for item in result["gaps"]}
        name = next(t["name"] for t in federal_targets if t["id"] == args.target)
        title = next(
            (n.findtext("./metadaten/langue") for n in norms if n.findtext("./metadaten/langue")),
            name,
        )
        records = []
        for norm in norms:
            label = (norm.findtext("./metadaten/enbez") or "").strip()
            match = SECTION.fullmatch(label)
            if not match or label in excluded or label in result["nonoperative"]:
                continue
            number = match.group(1).lower()
            text = normalize_text(" ".join(norm.find("./textdaten/text").itertext()))
            provision_id = f"{args.target}/sec-{number}"
            records.append(
                VersionRecord(
                    args.target,
                    provision_id,
                    number,
                    norm.findtext("./metadaten/titel"),
                    f"{provision_id}/{args.valid_from.isoformat()}",
                    text,
                    args.valid_from,
                    None,
                    None,
                    False,
                    sha256_text(text),
                    source["url"],
                )
            )
        digest, destination = archive_original(original, args.archive_dir)
        method = source["extraction_method"]
        doc_id = hashlib.sha256(f"{digest}\n{source['url']}\n{method}".encode()).hexdigest()
        document = (doc_id, digest, source["url"], datetime.now(UTC), method, str(destination))
        notice = None
        if notice_original is not None:
            notice_hash, notice_path = archive_original(notice_original, args.archive_dir)
            notice_method = "federal-update-rss"
            notice_id = hashlib.sha256(
                f"{notice_hash}\n{args.notice_url}\n{notice_method}".encode()
            ).hexdigest()
            notice = (
                notice_id,
                notice_hash,
                args.notice_url,
                datetime.now(UTC),
                notice_method,
                str(notice_path),
            )
        database_url = database_conninfo()
        from graph.build_graph import build_edges
        from store.embed_provisions import embed_missing

        try:
            with psycopg.connect(database_url) as conn:
                counts = apply_to_db(
                    records,
                    database_url,
                    document=document,
                    law=(args.target, name, title, "federal", "Bund", "de"),
                    notice=notice,
                    document_notices=tuple(sorted(gazette_ids(result["amendment_notices"]))),
                    matched_notices=tuple(
                        sorted(gazette_ids([item["title"] for item in matching]))
                    ),
                    connection=conn,
                )
                build_edges(database_url, apply=True, connection=conn)
                embed_missing(database_url, apply=True, connection=conn)
        except Exception:
            print("Federal import rolled back; no database changes published.", file=sys.stderr)
            raise
        print(
            json.dumps(
                {
                    "target": args.target,
                    "status": result["status"],
                    "counts": dict(counts),
                    "gaps": result["gaps"],
                    "source_url": source["url"],
                    "valid_from": args.valid_from.isoformat(),
                    "effective_date_verified": False,
                    "matching_gazette_notices": matching,
                },
                ensure_ascii=True,
            ),
            flush=True,
        )
        return
    with ThreadPoolExecutor(max_workers=4) as pool:
        checks = list(pool.map(inspect, federal_sources))
    if args.check_changes:
        with psycopg.connect(database_conninfo()) as conn:
            for check in checks:
                if "content_hash" in check:
                    check["change_status"] = source_change(
                        conn, check["target"], check["source_url"], check["content_hash"]
                    )
    report = []
    for target in federal_targets:
        found = [check for check in checks if check["target"] == target["id"]]
        item = {**target, **(found[0] if found else {"status": "source_unconfigured"})}
        if len(found) > 1:
            item["additional_sources"] = found[1:]
        report.append(item)
    if args.check_notices or args.notice_feed:
        notice_url = args.notice_url or NOTICE_FEED
        permitted = [
            s
            for s in sources
            if s["url"] == notice_url
            and s["extraction_method"] == "federal-update-rss"
            and s["rights"].get("acquire") is True
            and s["rights"].get("display") is True
        ]
        if not permitted:
            parser.error("notice feed has no registered acquisition and display rights")
        if args.notice_feed:
            feed = args.notice_feed.read_bytes()
        else:
            feed = download(notice_url)
        if len(feed) > MAX_SOURCE_BYTES:
            raise ValueError("Notice feed exceeds 50 MiB")
        for item in report:
            for candidate in [item, *item.get("additional_sources", [])]:
                candidate["matching_gazette_notices"] = match_notices(
                    feed, candidate.get("amendment_notices", [])
                )
    print(json.dumps({"targets": report}, ensure_ascii=True))


if __name__ == "__main__":
    main()
