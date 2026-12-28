"""Populate PostgreSQL with all 5 local laws from data/ and data/metadata/.

Zero network calls. Compatible with store/schema.sql (append-only + gist exclusion).

Run:
    python -m ingest.load_all --dry-run
    python -m ingest.load_all --apply
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import unicodedata
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path

from bs4 import BeautifulSoup
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
META_DIR = DATA_DIR / "metadata"

DEFAULT_DATABASE_URL = "postgresql://baurecht:baurecht@localhost:5432/baurecht"

# Verify the BauNVO date against the local source.
BAUNVO_VALID_FROM = date(2023, 7, 7)
# https://www.verkuendung-bayern.de/gvbl/2026-745/ § 1 takes effect on
# 2027-01-01 (§ 2). The cached
# pre-2027 consolidated text must not be served as the amended text.
BAYBO_2027_CHANGED = frozenset({
    "2", "4", "6", "26", "27", "28", "30", "32", "34", "37", "44a", "46",
    "57", "62b", "63", "69", "77", "79", "81", "83",
})

PLACES_SEED = [
    ("de", "Deutschland", "federal", None, None),
    ("de-by", "Bayern", "state", None, "de"),
    ("de-by-passau", "Stadt Passau", "municipal", "09262000", "de-by"),
]

LAWS_SEED = [
    ("de/baunvo", "BauNVO", "Baunutzungsverordnung", "federal", "Bund", "de"),
    (
        "by/baybo",
        "BayBO",
        "Bayerische Bauordnung",
        "state",
        "Freistaat Bayern",
        "de-by",
    ),
    (
        "by-passau/stpls",
        "StplS",
        "Stellplatzsatzung der Stadt Passau",
        "municipal",
        "Stadt Passau",
        "de-by-passau",
    ),
    (
        "by-passau/werbeanlagen",
        "Werbeanlagensatzung",
        "Werbeanlagensatzung der Stadt Passau",
        "municipal",
        "Stadt Passau",
        "de-by-passau",
    ),
    (
        "by-passau/stadtbild",
        "Stadtbildsatzung",
        "Satzung zum Schutz des Stadtbildes Passau",
        "municipal",
        "Stadt Passau",
        "de-by-passau",
    ),
]

HTML_BODY_SELECTORS = (
    "div.docLayoutText",
    "div.cont",
    "div#content",
    "div.jnhtml",
    "article",
    "main",
)

BAYBO_ART_RE = re.compile(r"(?m)^\s*Art\.\s*(\d+[a-z]?)(?:\[\d+\])?\b")
_BAYBO_UNALLOCATED = re.compile(
    r"^Art\.\s*(\d+[a-z]?)\s*\[aufgrund neuer Artikelfolge in nachfolgender Neufassung nicht mehr belegt\]",
    re.IGNORECASE,
)
SECTION_RE = re.compile(r"(?m)^\s*§\s*(\d+[a-z]?)\b")


@dataclass(frozen=True)
class VersionRecord:
    law_id: str
    provision_id: str
    article_number: str
    title: str | None
    version_id: str
    text: str
    valid_from: date
    valid_to: date | None
    source_published_on: date | None
    effective_date_verified: bool
    content_hash: str
    source_url: str
    plan_id: str | None = None


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"-\s*\n\s*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def parse_german_or_iso_date(raw: str | None) -> date | None:
    if not raw:
        return None
    raw = raw.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return date.fromisoformat(raw)
    m = re.fullmatch(r"(\d{2})\.(\d{2})\.(\d{4})", raw)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    return None


def extract_html_body(html_path: Path, required_selector: str | None = None) -> str:
    # Parse bytes so declared source encodings are honored instead of replacing umlauts.
    soup = BeautifulSoup(html_path.read_bytes(), "html.parser")
    container = None
    for sel in (required_selector,) if required_selector else HTML_BODY_SELECTORS:
        container = soup.select_one(sel)
        if container is not None:
            break
    if container is None:
        if required_selector:
            return ""
        container = soup.body or soup
    for tag in container.select(
        "script, style, nav, header, footer, noscript, input, form"
    ):
        tag.decompose()
    return normalize_text(container.get_text(separator=" "))


def baybo_html_start_date(html_path: Path) -> date:
    """Read the source's version boundary; never assign an assumed snapshot date."""
    soup = BeautifulSoup(html_path.read_text(encoding="utf-8", errors="replace"), "html.parser")
    metadata = soup.select_one("#doc-metadata")
    matches = re.findall(r"\bText gilt ab:\s*(\d{2}\.\d{2}\.\d{4})\b", metadata.get_text(" ") if metadata else "")
    if len(matches) != 1:
        raise ValueError(f"Missing or ambiguous BayBO version date in {html_path.name}")
    result = parse_german_or_iso_date(matches[0])
    if result is None:
        raise ValueError(f"Invalid BayBO version date in {html_path.name}")
    return result


def extract_pdf_text(pdf_path: Path) -> str:
    reader = PdfReader(str(pdf_path))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def resolve_local_path(raw_file: str) -> Path:
    return (ROOT / raw_file.replace("\\", "/")).resolve()


# ---------------------------------------------------------------------------
# Adapters (one per local source format)
# ---------------------------------------------------------------------------
def load_baunvo() -> list[VersionRecord]:
    meta_path = META_DIR / "bau_nvo_articles_metadata.json"
    if not meta_path.is_file():
        return []

    records: list[VersionRecord] = []
    for item in read_json(meta_path).get("articles", []):
        sec_num = str(item["suffix"]).strip()
        html_path = resolve_local_path(item["raw_file"])
        if not html_path.is_file():
            continue
        text = extract_html_body(html_path, required_selector="div.jnhtml")
        if not text:
            continue
        provision_id = f"de/baunvo/sec-{sec_num}"
        records.append(
            VersionRecord(
                law_id="de/baunvo",
                provision_id=provision_id,
                article_number=sec_num,
                title=item.get("title"),
                version_id=f"{provision_id}/{BAUNVO_VALID_FROM.isoformat()}",
                text=text,
                valid_from=BAUNVO_VALID_FROM,
                valid_to=None,
                source_published_on=parse_german_or_iso_date(
                    item.get("source_published_on")
                ),
                effective_date_verified=True,
                content_hash=sha256_text(text),
                source_url=item["url"],
            )
        )
    return records


def load_baybo_current() -> list[VersionRecord]:
    meta_path = META_DIR / "baybo_articles_metadata.json"
    if not meta_path.is_file():
        return []

    records: list[VersionRecord] = []
    for item in read_json(meta_path).get("articles", []):
        suffix = str(item["suffix"]).strip()
        if suffix == "BayBO" or not suffix.startswith("BayBO-"):
            continue
        art_num = suffix.removeprefix("BayBO-")
        html_path = resolve_local_path(item["raw_file"])
        if not html_path.is_file():
            continue
        valid_from = baybo_html_start_date(html_path)
        text = extract_html_body(html_path)
        if not text:
            continue
        provision_id = f"by/baybo/art-{art_num}"
        records.append(
            VersionRecord(
                law_id="by/baybo",
                provision_id=provision_id,
                article_number=art_num,
                title=item.get("title"),
                version_id=f"{provision_id}/{valid_from.isoformat()}",
                text=text,
                valid_from=valid_from,
                valid_to=(date(2026, 12, 31) if valid_from < date(2027, 1, 1)
                          and art_num.casefold() in BAYBO_2027_CHANGED else None),
                source_published_on=None,
                # BAYERN.RECHT gives a consolidated, non-official version date.
                # Independent verification against the relevant enactments is pending.
                effective_date_verified=False,
                content_hash=sha256_text(text),
                source_url=item["url"],
            )
        )
    return records


def load_baybo_snapshots() -> tuple[list[VersionRecord], list[str], list[tuple[str, str, str, str]]]:
    meta_path = META_DIR / "baybo_snapshots_metadata.json"
    if not meta_path.is_file():
        return [], [], []

    records: list[VersionRecord] = []
    markers: dict[tuple[str, str], tuple[str, str]] = {}
    skipped_snapshots: list[str] = []

    for snap in read_json(meta_path).get("snapshots", []):
        snap_date = snap["snapshot_date"]
        if snap.get("source_status") != "ok":
            skipped_snapshots.append(f"{snap_date} ({snap.get('source_status')})")
            continue

        pdf_path = DATA_DIR / "baybo" / "snapshots" / f"baybo_{snap_date}.pdf"
        if not pdf_path.is_file():
            skipped_snapshots.append(f"{snap_date} (pdf missing at {pdf_path.name})")
            continue

        full_text = extract_pdf_text(pdf_path)
        range_match = re.search(r"(?m)^\s*Art\.\s*(\d+[a-z]?)\s*[–-]\s*\d+[a-z]? aufgrund neuer Artikelfolge in nachfolgender Neufassung nicht mehr belegt\s*$", full_text, re.IGNORECASE)
        if range_match:
            full_text = full_text[:range_match.start()] + full_text[range_match.end():]
        matches = list(BAYBO_ART_RE.finditer(full_text))
        articles: dict[str, str] = {}
        for idx, m in enumerate(matches):
            art_num = m.group(1)
            base_num = int(re.match(r"\d+", art_num).group())
            if base_num < 1 or base_num > 84:
                continue
            start = m.start()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(full_text)
            body = normalize_text(full_text[start:end])
            marker = _BAYBO_UNALLOCATED.match(body)
            if marker:
                markers[(snap_date, marker.group(1))] = (body, snap.get("source_url") or f"local://{pdf_path.name}")
                continue
            if art_num not in articles or len(body) > len(articles[art_num]):
                articles[art_num] = body

        v_from = date.fromisoformat(snap["valid_from"])
        v_to = date.fromisoformat(snap["valid_to"]) if snap.get("valid_to") else None
        source_url = snap.get("source_url") or f"local://{pdf_path.name}"

        for art_num, body in articles.items():
            provision_id = f"by/baybo/art-{art_num}"
            records.append(
                VersionRecord(
                    law_id="by/baybo",
                    provision_id=provision_id,
                    article_number=art_num,
                    title=f"BayBO Art. {art_num}",
                    version_id=f"{provision_id}/{v_from.isoformat()}",
                    text=body,
                    valid_from=v_from,
                    valid_to=v_to,
                    source_published_on=None,
                    effective_date_verified=bool(
                        snap.get("effective_date_verified", False)
                    ),
                    content_hash=sha256_text(body),
                    source_url=source_url,
                )
            )
    return records, skipped_snapshots, [(version, article, text, url) for (version, article), (text, url) in markers.items()]


def parking_annex(pages: list[str]) -> str:
    """Read the four-column Richtzahlenliste, preserving wrapped cells across pages."""
    rows: dict[str, list[list[str]]] = {}
    headers = None
    for page in pages:
        lines = [line for line in page.splitlines() if line.strip()]
        if not lines:
            continue
        # Layout spacing varies per page. Repeated aligned starts identify columns.
        starts = Counter(m.start() for line in lines for m in re.finditer(r"(?<=   )\S", line))
        columns = sorted(i for i, count in starts.items() if count > 1)
        if len(columns) != 3:
            raise ValueError("Unexpected parking annex column layout")
        a, b, c = columns
        for line in lines:
            if line.strip().startswith("Anlage "):
                continue
            number = line[:a].strip()
            values = [line[a:b].strip(), line[b:c].strip(), line[c:].strip()]
            if number == "Nr.":
                if "Kfz" not in values[1] or "Fahrrad" not in values[2]:
                    raise ValueError("Unexpected parking annex headers")
                headers = values
                continue
            if number:
                if not re.fullmatch(r"\d+(?:\.\d+)*", number) or number in rows:
                    raise ValueError(f"Unexpected parking annex row {number!r}")
                cells = rows[number] = [[], [], []]
            elif not rows:
                raise ValueError("Parking annex starts with an orphaned cell")
            for cell, value in zip(cells, values):
                if value:
                    cell.append(value)
    if not headers or not rows:
        raise ValueError("Incomplete parking annex")
    output = []
    for number, cells in rows.items():
        fields = []
        for label, cell in zip(headers, cells):
            if cell:
                value = normalize_text("\n".join(cell))
                fields.append(f"{label}: {value}")
        output.append(f"Nr. {number} " + " | ".join(fields))
    return "\n".join(output)


def load_passau_statute(
    meta_filename: str, law_id: str
) -> tuple[list[VersionRecord], int]:
    meta_path = META_DIR / meta_filename
    if not meta_path.is_file():
        return [], 0

    records: list[VersionRecord] = []
    amtsblatt_skipped = 0

    for item in read_json(meta_path).get("articles", []):
        suffix = str(item["suffix"])
        if suffix.startswith("amtsblatt-"):
            amtsblatt_skipped += 1
            continue
        if suffix != "stadtrecht-current":
            continue

        pdf_path = resolve_local_path(item["raw_file"])
        if not pdf_path.is_file():
            continue

        pub_date = parse_german_or_iso_date(item.get("source_published_on"))
        v_from = pub_date or date.fromisoformat(item["fetched_at"][:10])

        annex = None
        if law_id == "by-passau/stpls":
            pages = PdfReader(str(pdf_path)).pages
            body_pages = []
            for first, page in enumerate(pages):
                text = page.extract_text() or ""
                if text.strip().startswith("Anlage 1 - Richtzahlenliste"):
                    break
                body_pages.append(text)
            else:
                raise ValueError("Missing or unsupported parking annex")
            annex = parking_annex([p.extract_text(extraction_mode="layout") for p in pages[first:]])
            full_text, *signature = re.split(
                r"(?m)^Passau,\s*\d{1,2}\.\d{1,2}\.\d{4}\s*$", "\n".join(body_pages), maxsplit=1
            )
            if not signature:
                raise ValueError("Missing parking statute signature boundary")
        else:
            full_text = extract_pdf_text(pdf_path)
        matches = list(SECTION_RE.finditer(full_text))
        sections: dict[str, str] = {}
        for idx, m in enumerate(matches):
            sec_num = m.group(1)
            start = m.start()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(full_text)
            body = normalize_text(full_text[start:end])
            if sec_num not in sections or len(body) > len(sections[sec_num]):
                sections[sec_num] = body

        if not sections:
            sections = {"full": normalize_text(full_text)}
        if annex:
            sections["Anlage 1"] = annex

        for sec_num, body in sections.items():
            if not body:
                continue
            provision_id = f"{law_id}/anlage-1" if sec_num == "Anlage 1" else f"{law_id}/sec-{sec_num}"
            records.append(
                VersionRecord(
                    law_id=law_id,
                    provision_id=provision_id,
                    article_number=sec_num,
                    title=item.get("title"),
                    version_id=f"{provision_id}/{v_from.isoformat()}",
                    text=body,
                    valid_from=v_from,
                    valid_to=None,
                    source_published_on=pub_date,
                    # Publication or fetch date is not proof of commencement.
                    effective_date_verified=False,
                    content_hash=sha256_text(body),
                    source_url=item["url"],
                )
            )
    return records, amtsblatt_skipped


# ---------------------------------------------------------------------------
# Database writer
# ---------------------------------------------------------------------------
def apply_to_db(records: list[VersionRecord], database_url: str, markers: list[tuple[str, str, str, str]] = (), document: tuple | None = None, law: tuple | None = None, notice: tuple | None = None, document_notices: tuple[str, ...] = (), matched_notices: tuple[str, ...] = (), connection=None) -> Counter:
    import psycopg

    if document is not None and len({r.law_id for r in records}) != 1:
        raise ValueError("A document must support records for exactly one law")
    if notice is not None and (not matched_notices or not set(matched_notices) <= set(document_notices)):
        raise ValueError("Notice does not match the consolidation")
    counts: Counter = Counter()
    with nullcontext(connection) if connection is not None else psycopg.connect(database_url) as conn:
        if conn.execute("SELECT to_regclass('public.historical_provision_markers')").fetchone()[0] is None:
            conn.execute("""CREATE TABLE IF NOT EXISTS historical_provision_markers (
            source_version TEXT NOT NULL,
            article_number TEXT NOT NULL,
            marker_text TEXT NOT NULL,
            source_url TEXT NOT NULL,
            PRIMARY KEY (source_version, article_number)
        )""")
        for place in PLACES_SEED:
            conn.execute(
                """INSERT INTO places (id, name, level, municipality_key, parent_id)
                   VALUES (%s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                place,
            )
        for seed_law in LAWS_SEED:
            conn.execute(
                """INSERT INTO laws (id, short_name, title, level, issuer, place_id)
                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                seed_law,
            )

        if law is not None:
            conn.execute(
                """INSERT INTO laws (id, short_name, title, level, issuer, place_id)
                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                law,
            )

        evidence_ids = []
        changed_ids = []
        for r in records:
            supersedes = None
            if notice is not None:
                previous = conn.execute("""SELECT version_id, valid_from, valid_to,
                    source_published_on, effective_date_verified, content_hash, source_url
                    FROM provision_versions WHERE provision_id = %s
                    ORDER BY valid_from DESC LIMIT 1 FOR UPDATE""", (r.provision_id,)).fetchone()
                if previous is not None:
                    previous_id, start, end, published, verified, content_hash, old_url = previous
                    stored_title = conn.execute("SELECT title FROM provisions WHERE id = %s", (r.provision_id,)).fetchone()[0]
                    if (stored_title or "") != (r.title or ""):
                        raise ValueError(f"Changed provision title needs review: {r.provision_id}")
                    if r.valid_from < start:
                        raise ValueError(f"Earlier version needs historical review: {r.provision_id}")
                    if content_hash == r.content_hash:
                        if end is not None:
                            raise ValueError(f"Closed version needs historical review: {r.provision_id}")
                        r = replace(r, version_id=previous_id, valid_from=start, valid_to=end,
                                    source_published_on=published, effective_date_verified=verified,
                                    source_url=old_url)
                    else:
                        if r.valid_from <= start or (end is not None and end >= r.valid_from):
                            raise ValueError(f"Conflicting version dates: {r.provision_id}")
                        previous_notices = {row[0] for row in conn.execute("""SELECT n.notice_id
                            FROM provision_document_evidence e JOIN federal_document_notices n
                            ON n.document_version_id = e.document_version_id
                            WHERE e.provision_version_id = %s""", (previous_id,))}
                        if not previous_notices or not set(matched_notices) - previous_notices:
                            raise ValueError(f"New notice provenance needs review: {r.provision_id}")
                        if end is None:
                            if verified:
                                raise ValueError(f"Closing a verified version needs review: {r.provision_id}")
                            conn.execute("UPDATE provision_versions SET valid_to = %s WHERE version_id = %s",
                                         (r.valid_from - timedelta(days=1), previous_id))
                        supersedes = previous_id
                        changed_ids.append(r.version_id)
            existing = conn.execute(
                """SELECT provision_id, valid_from, valid_to, source_published_on,
                          effective_date_verified, content_hash
                   FROM provision_versions WHERE version_id = %s""",
                (r.version_id,),
            ).fetchone()
            expected = (r.provision_id, r.valid_from, r.valid_to, r.source_published_on,
                        r.effective_date_verified, r.content_hash)
            if existing is not None and tuple(existing) != expected:
                raise ValueError(f"Existing version differs from source: {r.version_id}; review it before updating.")
            conn.execute(
                """INSERT INTO provisions (id, law_id, article_number, title, plan_id, geographically_restricted)
                   VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING""",
                (r.provision_id, r.law_id, r.article_number, r.title, r.plan_id, r.plan_id is not None),
            )
            inserted = conn.execute(
                """INSERT INTO provision_versions (
                       version_id, provision_id, text, valid_from, valid_to,
                       source_published_on, effective_date_verified, content_hash, source_url, supersedes_version_id
                   ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (version_id) DO NOTHING RETURNING version_id""",
                (
                    r.version_id,
                    r.provision_id,
                    r.text,
                    r.valid_from,
                    r.valid_to,
                    r.source_published_on,
                    r.effective_date_verified,
                    r.content_hash,
                    r.source_url,
                    supersedes,
                ),
            ).fetchone()
            counts["inserted" if inserted else "already_present"] += 1
            evidence_ids.append(r.version_id)

        if document is not None:
            conn.execute("""INSERT INTO document_versions
                (id, content_hash, source_url, retrieved_at, extraction_method, archive_path)
                VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE
                SET archive_path = EXCLUDED.archive_path""", document)
            for version_id in evidence_ids:
                conn.execute("""INSERT INTO provision_document_evidence
                    (provision_version_id, document_version_id) VALUES (%s, %s)
                    ON CONFLICT DO NOTHING""", (version_id, document[0]))
            for notice_id in document_notices:
                conn.execute("""INSERT INTO federal_document_notices (document_version_id, notice_id)
                    VALUES (%s, %s) ON CONFLICT DO NOTHING""", (document[0], notice_id))
            conn.execute("""INSERT INTO source_observations
                (target_id, source_url, content_hash, observed_at, document_version_id)
                VALUES (%s, %s, %s, %s, %s)""",
                (records[0].law_id, document[2], document[1], document[3], document[0]))
        if notice is not None and changed_ids:
            conn.execute("""INSERT INTO document_versions
                (id, content_hash, source_url, retrieved_at, extraction_method, archive_path)
                VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE
                SET archive_path = EXCLUDED.archive_path""", notice)
            for version_id in changed_ids:
                conn.execute("""INSERT INTO provision_document_evidence
                    (provision_version_id, document_version_id) VALUES (%s, %s)
                    ON CONFLICT DO NOTHING""", (version_id, notice[0]))

        for source_version, article_number, marker_text, source_url in markers:
            existing = conn.execute(
                "SELECT marker_text, source_url FROM historical_provision_markers WHERE source_version=%s AND article_number=%s",
                (source_version, article_number),
            ).fetchone()
            if existing is not None and tuple(existing) != (marker_text, source_url):
                raise ValueError(f"Existing historical marker differs from source: {source_version}/{article_number}")
            inserted = conn.execute("""INSERT INTO historical_provision_markers
                (source_version, article_number, marker_text, source_url) VALUES (%s,%s,%s,%s)
                ON CONFLICT DO NOTHING RETURNING article_number""",
                (source_version, article_number, marker_text, source_url)).fetchone()
            counts["marker_inserted" if inserted else "marker_already_present"] += 1

    return counts


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Load all 5 local laws into PostgreSQL."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse local files and report counts only",
    )
    mode.add_argument(
        "--apply", action="store_true", help="Seed places/laws and insert all versions"
    )
    args = parser.parse_args()

    baunvo = load_baunvo()
    baybo_curr = load_baybo_current()
    baybo_snaps, skipped_snaps, baybo_markers = load_baybo_snapshots()
    stpls, stpls_ab = load_passau_statute(
        "passau_stpls_articles_metadata.json", "by-passau/stpls"
    )
    werbe, werbe_ab = load_passau_statute(
        "passau_werbeanlagen_articles_metadata.json", "by-passau/werbeanlagen"
    )
    stadt, stadt_ab = load_passau_statute(
        "passau_stadtbild_articles_metadata.json", "by-passau/stadtbild"
    )

    all_records = baunvo + baybo_snaps + baybo_curr + stpls + werbe + stadt

    print("Local corpus parsed (zero network calls):")
    print(
        f"  - de/baunvo (HTML, from {BAUNVO_VALID_FROM}):          {len(baunvo)} versions"
    )
    baunvo_meta = META_DIR / "bau_nvo_articles_metadata.json"
    if baunvo_meta.is_file():
        expected = {str(item["suffix"]).strip() for item in read_json(baunvo_meta).get("articles", [])}
        missing = sorted(expected - {record.article_number for record in baunvo})
        if missing:
            print(f"  - BauNVO pages without an extractable body: {', '.join(missing)}")
    print(f"  - by/baybo (snapshots PDF):                {len(baybo_snaps)} versions")
    print(f"  - by/baybo historical nonoperative markers: {len(baybo_markers)}")
    print(
        f"  - by/baybo (current HTML, source dates):  {len(baybo_curr)} versions"
    )
    print(
        f"  - by-passau/stpls (PDF):                   {len(stpls)} versions (skipped {stpls_ab} Amtsblatt hits)"
    )
    print(
        f"  - by-passau/werbeanlagen (PDF):            {len(werbe)} versions (skipped {werbe_ab} Amtsblatt hits)"
    )
    print(
        f"  - by-passau/stadtbild (PDF):               {len(stadt)} versions (skipped {stadt_ab} Amtsblatt hits)"
    )
    if skipped_snaps:
        print(
            f"  - Missing BayBO snapshots:                 {', '.join(skipped_snaps)}"
        )
    print(f"  - Total versions ready:                    {len(all_records)}")

    if args.dry_run:
        print("\nDry run complete. PostgreSQL was not modified.")
        return

    if not all_records:
        raise SystemExit("No source records found; refusing to run an empty update.")

    from ingest.registry import DEFAULT_REGISTRY, read_sources, require_publication

    sources = read_sources(DEFAULT_REGISTRY)
    for record in all_records:
        require_publication(sources, record.law_id, record.source_url)
    for _, _, _, source_url in baybo_markers:
        require_publication(sources, "by/baybo", source_url)

    db_url = os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL)
    counts = apply_to_db(all_records, db_url, baybo_markers)
    print(f"\nPostgreSQL load complete: {dict(counts)}")


if __name__ == "__main__":
    main()
