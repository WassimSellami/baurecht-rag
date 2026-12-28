"""Run the existing local-source loader, graph builder and embedding steps."""

import argparse
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

from store.queries import database_conninfo


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--baunvo", action="store_true", help="Acquire BauNVO XML")
    parser.add_argument("--xml", type=Path, help="Use a local XML original instead of downloading")
    parser.add_argument("--source-url", help="Source URL of the supplied local XML")
    parser.add_argument(
        "--valid-from", type=date.fromisoformat, help="Reviewed start date for this edition"
    )
    parser.add_argument("--archive-dir", type=Path, default=Path("data/originals"))
    parser.add_argument("--registry", type=Path, help="Approved source registry")
    args = parser.parse_args()
    if not args.baunvo and (args.xml or args.source_url or args.valid_from):
        parser.error("--xml, --source-url and --valid-from require --baunvo")
    if args.baunvo:
        if not args.valid_from:
            parser.error("--baunvo requires --valid-from")
        if bool(args.xml) != bool(args.source_url):
            parser.error("--xml and --source-url must be supplied together")
        from ingest.baunvo import SOURCE_URL, acquire, apply, records_from_xml
        from ingest.registry import DEFAULT_REGISTRY, read_sources, require_publication

        source_url = args.source_url or SOURCE_URL
        require_publication(
            read_sources(args.registry or DEFAULT_REGISTRY), "de/baunvo", source_url
        )
        original = acquire(args.xml)
        records = records_from_xml(original, args.valid_from, source_url)
        print(f"BauNVO XML: {len(records)} sections; effective date unverified.")
        if args.dry_run:
            print("Dry run complete. Archive and PostgreSQL were not modified.")
            return
        apply(original, records, source_url, args.archive_dir, database_conninfo())
    env = os.environ.copy()
    env["DATABASE_URL"] = database_conninfo()
    flag = "--apply" if args.apply else "--dry-run"
    steps = [("graph.build_graph", ["--review-unresolved"]), ("store.embed_provisions", [])]
    if not args.baunvo:
        steps.insert(0, ("ingest.load_all", []))
    for module, extra in steps:
        print(f"Running {module} {flag}", flush=True)
        subprocess.run([sys.executable, "-m", module, flag, *extra], check=True, env=env)
    print("Review unresolved references and date coverage with python -m store.coverage.")


if __name__ == "__main__":
    main()
