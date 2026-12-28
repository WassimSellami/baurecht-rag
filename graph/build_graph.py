"""Build knowledge-graph edges from PostgreSQL provision_versions.

Run:
    python -m graph.build_graph --dry-run
    python -m graph.build_graph --apply
"""

from __future__ import annotations

import argparse
import os
import re
from collections import Counter, defaultdict
from contextlib import nullcontext

import psycopg

from store.federal_laws import FEDERAL

DEFAULT_DATABASE_URL = "postgresql://baurecht:baurecht@localhost:5432/baurecht"

# Matches e.g. "Art. 79 Abs. 1 Ziffer 8 BayBO", "Art. 6", "§ 12 Abs. 2 BauNVO", "§ 4"
LAW_NAMES = "|".join(re.escape(name) for name in sorted((*FEDERAL, "BayBO", "StplS", "Werbeanlagensatzung", "Stadtbildsatzung"), key=len, reverse=True))
CITATION_RE = re.compile(
    r"(?<![\w])(?:"
    rf"(?P<law_first>{LAW_NAMES})"
    r"\s+(?P<kind_first>Art\.|§)\s*(?P<num_first>\d+(?:[a-z](?![a-z]))?)"
    r"(?:\s*(?:Abs\.|Satz|Nr\.|Ziffer)\s*\d+[a-z]?)*"
    r"|(?P<kind>Art\.|§)\s*(?P<num>\d+(?:[a-z](?![a-z]))?)"
    r"(?:\s*(?:Abs\.|Satz|Nr\.|Ziffer)\s*\d+[a-z]?)*"
    rf"(?:\s+(?P<law>{LAW_NAMES}))?"
    r")\b",
    re.IGNORECASE,
)

LAW_NAME_TO_ID = {
    **{name: (f"de/{name.lower()}", "sec") for name in FEDERAL},
    "BayBO": ("by/baybo", "art"),
    "BauNVO": ("de/baunvo", "sec"),
    "StplS": ("by-passau/stpls", "sec"),
    "Werbeanlagensatzung": ("by-passau/werbeanlagen", "sec"),
    "Stadtbildsatzung": ("by-passau/stadtbild", "sec"),
}


def resolve_target(
    kind: str, num: str, explicit_law: str | None, source_law_id: str
) -> str | None:
    if explicit_law:
        law = next((name for name in LAW_NAME_TO_ID if name.casefold() == explicit_law.casefold()), None)
        if law is None:
            return None  # e.g. BauGB (out of v1 corpus)
        law_id, prefix = LAW_NAME_TO_ID[law]
        return f"{law_id}/{prefix}-{num.casefold()}"

    # Implicit same-law reference
    if kind.casefold() == "art." and source_law_id == "by/baybo":
        return f"by/baybo/art-{num.casefold()}"
    if kind == "§" and source_law_id != "by/baybo":
        return f"{source_law_id}/sec-{num.casefold()}"
    return None


def build_edges(database_url: str, apply: bool, review_unresolved: bool = False, connection=None) -> None:
    with nullcontext(connection) if connection is not None else psycopg.connect(database_url) as conn:
        valid_provisions = {
            row[0] for row in conn.execute("SELECT id FROM provisions").fetchall()
        }
        rows = conn.execute(
            """SELECT pv.version_id, pv.provision_id, p.law_id, pv.valid_from, pv.text
               FROM provision_versions pv
               JOIN provisions p ON p.id = pv.provision_id
               ORDER BY pv.provision_id, pv.valid_from"""
        ).fetchall()

        edges: set[tuple[str, str, str, str, str]] = set()
        by_provision: dict[str, list[str]] = defaultdict(list)
        out_of_corpus = 0

        for version_id, provision_id, law_id, _valid_from, text in rows:
            by_provision[provision_id].append(version_id)

            for m in CITATION_RE.finditer(text or ""):
                kind = m.group("kind_first") or m.group("kind")
                number = m.group("num_first") or m.group("num")
                explicit_law = m.group("law_first") or m.group("law")
                target = resolve_target(
                    kind, number, explicit_law, law_id
                )
                if not target or target not in valid_provisions:
                    out_of_corpus += 1
                    if review_unresolved:
                        print(f"Unresolved: {version_id} | {m.group(0).strip()}")
                    continue
                if target == provision_id:
                    continue  # skip self-citation

                raw = m.group(0).strip()
                edges.add((version_id, "refers_to", target, raw, "regex"))

        # Derive supersedes edges from chronological valid_from order
        for _pid, vids in by_provision.items():
            for prev_vid, next_vid in zip(vids, vids[1:]):
                edges.add((next_vid, "supersedes", prev_vid, "", "derived"))

        counts = Counter(e[1] for e in edges)
        print("Extracted graph edges:")
        for etype, cnt in sorted(counts.items()):
            print(f"  - {etype}: {cnt}")
        print(f"  - Skipped out-of-corpus citations: {out_of_corpus}")
        print(f"  - Total edges ready: {len(edges)}")

        if not apply:
            print("\nDry run complete. PostgreSQL was not modified.")
            return

        inserted = 0
        for source_id, edge_type, target_id, raw_citation, method in sorted(edges):
            res = conn.execute(
                """INSERT INTO graph_edges (source_id, edge_type, target_id, raw_citation, extraction_method)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (source_id, edge_type, target_id, raw_citation) DO NOTHING
                   RETURNING id""",
                (source_id, edge_type, target_id, raw_citation, method),
            ).fetchone()
            if res:
                inserted += 1

        print(
            f"\nPostgreSQL load complete: inserted={inserted}, already_present={len(edges) - inserted}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Populate graph_edges from PostgreSQL."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--review-unresolved", action="store_true", help="Print citations outside the current corpus for review")
    args = parser.parse_args()

    db_url = os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    build_edges(db_url, apply=args.apply, review_unresolved=args.review_unresolved)


if __name__ == "__main__":
    main()
