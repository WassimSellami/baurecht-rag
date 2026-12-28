"""Report acquisition and rights gaps for the selected Bavarian instruments."""

import argparse
import json
import re
from pathlib import Path

from bs4 import BeautifulSoup

from ingest.load_all import (
    normalize_text,
    parse_german_or_iso_date,
)
from ingest.registry import (
    DEFAULT_REGISTRY,
    read_sources,
    require_publication,
    targets,
)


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
            if not body:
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
        raise ValueError("No provisions found")
    gaps.append({"part": "document", "reason": "completeness and commencement not verified"})
    return {
        "status": "partial",
        "valid_from": start.isoformat(),
        "valid_to": end.isoformat() if end else None,
        "effective_date_verified": False,
        "provisions": len(provisions),
        "gaps": gaps,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--target")
    parser.add_argument("--html", type=Path)
    parser.add_argument("--source-url")
    parser.add_argument("--archive-dir", type=Path, default=Path("data/originals"))
    args = parser.parse_args()
    if (args.html and not args.source_url) or (args.source_url and not args.target):
        parser.error("--html requires --source-url, and --source-url requires --target")
    if args.apply and (not args.target or not args.source_url):
        parser.error("--apply requires --target and --source-url")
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
        raise ValueError(
            "Publication is withheld until provision dates are verified against promulgation evidence"
        )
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
