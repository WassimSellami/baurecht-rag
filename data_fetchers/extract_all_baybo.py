import argparse
import io
import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

if __package__:
    from .law_extractor_common import (
        compute_content_hash as hash_text,
        load_existing_metadata,
        merge_article_record,
        print_summary,
        save_metadata,
    )
else:
    from law_extractor_common import (
        compute_content_hash as hash_text,
        load_existing_metadata,
        merge_article_record,
        print_summary,
        save_metadata,
    )

LAW_ID = "baybo"
METADATA_PATH = "data/metadata/baybo_articles_metadata.json"
SNAPSHOT_METADATA_PATH = "data/metadata/baybo_snapshots_metadata.json"
SNAPSHOT_DIFFS_PATH = "data/metadata/baybo_snapshot_diffs.json"
HTML_OUTPUT_DIR = f"data/{LAW_ID}"
RAW_SNAPSHOT_DIR = os.path.join(HTML_OUTPUT_DIR, "snapshots")

BASE_URL = "https://www.gesetze-bayern.de"
STMB_INDEX_URL = (
    "https://www.stmb.bayern.de/buw/baurechtundtechnik/"
    "bauordnungsrecht/bauordnungundvollzug/index.php"
)
ROOT_SUFFIX = "BayBO"
ARTICLE_SUFFIX_RE = re.compile(r"^BayBO(?:-\d+[a-z]?)?$")
ARTICLE_HEADER_RE = re.compile(r"(?m)^\s*Art\.\s*(\d+[a-z]?)\b")
ARTICLE_BODY_SELECTORS = (
    "div.docLayoutText",
    "div.cont",
    "div#content",
    "article",
    "main",
)

SNAPSHOT_SPECS = [
    {
        "snapshot_date": "2025-01-01",
        "valid_from": "2025-01-01",
        "valid_to": "2025-07-31",
        "effective_date_verified": True,
        "amendment_act": "1. und 2. Modernisierungsgesetz Bayern (GVBl. 2024 S. 605, 619)",
        "match_tokens": ("januar 2025", "2025-01", "01.01.2025", "jan_2025"),
    },
    {
        "snapshot_date": "2025-08-01",
        "valid_from": "2025-08-01",
        "valid_to": "2025-09-30",
        "effective_date_verified": True,
        "amendment_act": "3. Modernisierungsgesetz Bayern (GVBl. 2025 S. 215, 254)",
        "match_tokens": ("august 2025", "2025-08", "01.08.2025", "aug_2025"),
    },
    {
        "snapshot_date": "2025-10-01",
        "valid_from": "2025-10-01",
        "valid_to": "2025-12-31",
        "effective_date_verified": True,
        "amendment_act": "1. Modernisierungsgesetz Bayern (Stellplatz-/Spielplatz-/Satzungsrecht)",
        "match_tokens": ("oktober 2025", "2025-10", "01.10.2025", "okt_2025"),
    },
    {
        "snapshot_date": "2026-01-01",
        "valid_from": "2026-01-01",
        "valid_to": "2026-03-31",
        "effective_date_verified": True,
        "amendment_act": "Gesetz zur Änderung des BayStrWG u. w. Rechtsvorschriften (23.12.2025)",
        "match_tokens": ("januar 2026", "2026-01", "01.01.2026", "jan_2026"),
    },
    {
        "snapshot_date": "2026-04-01",
        "valid_from": "2026-04-01",
        "valid_to": "2026-04-30",  # Superseded 2026-05-01 by GVBl. 2026 S. 190
        "effective_date_verified": True,
        "amendment_act": "4. Modernisierungsgesetz Bayern (GVBl. 2026 S. 75, 76)",
        "match_tokens": ("april 2026", "2026-04", "01.04.2026", "apr_2026"),
    },
]


# ---------------------------------------------------------------------------
# Current BayBO (BAYERN.RECHT HTML) helpers
# ---------------------------------------------------------------------------
def extract_next_suffix(html: str) -> str | None:
    patterns = [
        r'<a[^>]+href="/Content/Document/(BayBO[^"?#]*)"[^>]*title="Nächstes Dokument"',
        r'<a[^>]+title="Nächstes Dokument"[^>]*href="/Content/Document/(BayBO[^"?#]*)"',
        r'<a[^>]+href="/Content/Document/(BayBO[^"?#]*)"[^>]*>[^<]*Nächstes Dokument',
    ]
    for pattern in patterns:
        match = re.search(pattern, html, re.IGNORECASE | re.DOTALL)
        if match:
            return match.group(1).strip()
    return None


def extract_deterministic_text(html: str) -> str:
    """Extract normalized legal text from the article body, ignoring page chrome."""
    soup = BeautifulSoup(html, "html.parser")
    container = None
    for selector in ARTICLE_BODY_SELECTORS:
        container = soup.select_one(selector)
        if container is not None:
            break
    if container is None:
        container = soup.body or soup

    for tag in container.select(
        "script, style, nav, header, footer, noscript, input, form"
    ):
        tag.decompose()

    return re.sub(r"\s+", " ", container.get_text(separator=" ")).strip()


def compute_content_hash(html: str) -> str:
    """Hash normalized legal article text rather than the full HTML response."""
    return hash_text(extract_deterministic_text(html))


def extract_current_baybo(client: httpx.Client) -> None:
    _, existing_by_suffix = load_existing_metadata(METADATA_PATH)
    os.makedirs(HTML_OUTPUT_DIR, exist_ok=True)

    final_articles: list[dict] = []
    new_articles: list[dict] = []
    updated_articles: list[dict] = []
    unchanged_count = 0
    html_saved_count = 0
    errors: list[str] = []
    visited: set[str] = set()

    print(
        f"Extracting {LAW_ID} dynamically from {ROOT_SUFFIX} (known: {len(existing_by_suffix)})...\n"
    )
    current_suffix: str | None = ROOT_SUFFIX

    while current_suffix and current_suffix not in visited:
        visited.add(current_suffix)
        url = f"{BASE_URL}/Content/Document/{current_suffix}"

        try:
            resp = client.get(url, timeout=30)
            resp.raise_for_status()
        except Exception as exc:
            print(f"  Processing {current_suffix}: ERROR ({exc})")
            errors.append(current_suffix)
            break

        next_suffix = extract_next_suffix(resp.text)
        if not ARTICLE_SUFFIX_RE.match(current_suffix):
            current_suffix = next_suffix
            continue

        print(f"  Processing {current_suffix}: ", end="")

        html_path = os.path.join(HTML_OUTPUT_DIR, f"{current_suffix}.html")
        existing_html = None
        if os.path.exists(html_path):
            with open(html_path, "rb") as f:
                existing_html = f.read()
        if existing_html != resp.content:
            with open(html_path, "wb") as f:
                f.write(resp.content)
            html_saved_count += 1

        title_match = re.search(r"<title>(.*?)</title>", resp.text, re.S)
        title = title_match.group(1).strip() if title_match else ""

        gvbl_match = re.search(r"GVBl\.\s*S\.\s*\d+", resp.text)
        source_published_on = gvbl_match.group(0) if gvbl_match else None

        existing = existing_by_suffix.get(current_suffix)

        meta, status = merge_article_record(
            law_id=LAW_ID,
            suffix=current_suffix,
            url=url,
            title=title,
            content_hash=compute_content_hash(resp.text),
            source_published_on=source_published_on,
            http_status=resp.status_code,
            raw_file=html_path,
            html_etag=resp.headers.get("ETag"),
            html_last_modified=resp.headers.get("Last-Modified"),
            extraction_note="Discovered dynamically via BAYERN.RECHT navigation chain with local HTML snapshot.",
            existing=existing,
        )
        print(status)

        if status == "NEW":
            new_articles.append(meta)
        elif status == "UPDATED":
            updated_articles.append(meta)
        else:
            unchanged_count += 1

        final_articles.append(meta)
        current_suffix = next_suffix

    save_metadata(METADATA_PATH, final_articles)
    print_summary(
        law_id=LAW_ID,
        metadata_path=METADATA_PATH,
        html_dir=HTML_OUTPUT_DIR,
        total=len(final_articles),
        new_items=new_articles,
        updated_items=updated_articles,
        unchanged_count=unchanged_count,
        html_saved_count=html_saved_count,
        errors=errors,
    )


# ---------------------------------------------------------------------------
# Historical BayBO snapshots (StMB PDFs) & article-level diffs
# ---------------------------------------------------------------------------
def normalize_pdf_text(text: str) -> str:
    text = re.sub(r"-\s*\n\s*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def split_into_articles(full_text: str) -> dict[str, str]:
    """Split consolidated BayBO text into {article_number: normalized_text}."""
    matches = list(ARTICLE_HEADER_RE.finditer(full_text))
    articles: dict[str, str] = {}
    for idx, match in enumerate(matches):
        art_num = match.group(1)
        start = match.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(full_text)
        body = normalize_pdf_text(full_text[start:end])
        if art_num not in articles or len(body) > len(articles[art_num]):
            articles[art_num] = body
    return articles


def build_provision_versions(
    spec: dict,
    articles: dict[str, str],
    source_url: str,
    raw_file: str,
    fetched_at: str,
) -> list[dict]:
    """Build immutable provision-version records (metadata & hashes only, no raw text)."""
    versions = []
    for art_num, norm_text in sorted(
        articles.items(), key=lambda kv: (int(re.match(r"\d+", kv[0]).group()), kv[0])
    ):
        versions.append(
            {
                "provision_id": f"{LAW_ID}:art-{art_num}@{spec['snapshot_date']}",
                "law_id": LAW_ID,
                "article_number": art_num,
                "snapshot_date": spec["snapshot_date"],
                "valid_from": spec["valid_from"],
                "valid_to": spec["valid_to"],
                "effective_date_verified": spec["effective_date_verified"],
                "amendment_act": spec["amendment_act"],
                "content_hash": hash_text(norm_text),
                "char_length": len(norm_text),
                "source_url": source_url,
                "raw_file": raw_file,
                "fetched_at": fetched_at,
                "immutable": True,
            }
        )
    return versions


def compute_snapshot_diff(
    from_date: str,
    to_date: str,
    prev_versions: list[dict],
    curr_versions: list[dict],
) -> dict:
    """Compute article-level diff between two consecutive snapshots."""
    prev_map = {v["article_number"]: v for v in prev_versions}
    curr_map = {v["article_number"]: v for v in curr_versions}

    added = sorted(set(curr_map) - set(prev_map))
    removed = sorted(set(prev_map) - set(curr_map))
    modified = []
    unchanged = 0

    for art in sorted(set(prev_map) & set(curr_map)):
        if prev_map[art]["content_hash"] != curr_map[art]["content_hash"]:
            modified.append(
                {
                    "article_number": art,
                    "from_hash": prev_map[art]["content_hash"],
                    "to_hash": curr_map[art]["content_hash"],
                    "from_provision_id": prev_map[art]["provision_id"],
                    "to_provision_id": curr_map[art]["provision_id"],
                }
            )
        else:
            unchanged += 1

    return {
        "from_snapshot": from_date,
        "to_snapshot": to_date,
        "added_articles": added,
        "removed_articles": removed,
        "modified_articles": modified,
        "unchanged_count": unchanged,
    }


def discover_stmb_pdfs(client: httpx.Client) -> list[tuple[str, str]]:
    resp = client.get(STMB_INDEX_URL, timeout=60)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    links = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        label = " ".join(a.get_text(" ", strip=True).split())
        if href.lower().endswith(".pdf") and "baybo" in f"{href} {label}".lower():
            links.append((urljoin(STMB_INDEX_URL, href), label))
    return links


def build_historical_snapshots(client: httpx.Client) -> None:
    os.makedirs(RAW_SNAPSHOT_DIR, exist_ok=True)
    pdf_links = discover_stmb_pdfs(client)
    print(
        f"\nBuilding BayBO point-in-time snapshots (StMB PDFs found: {len(pdf_links)})..."
    )

    snapshots_out: list[dict] = []
    versions_by_date: dict[str, list[dict]] = {}

    for spec in SNAPSHOT_SPECS:
        snap_date = spec["snapshot_date"]
        raw_path = os.path.join(RAW_SNAPSHOT_DIR, f"baybo_{snap_date}.pdf")
        source_url = next(
            (
                url
                for url, label in pdf_links
                if any(tok in f"{url} {label}".lower() for tok in spec["match_tokens"])
            ),
            None,
        )
        now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

        pdf_bytes: bytes | None = None
        if source_url:
            resp = client.get(source_url, timeout=120)
            resp.raise_for_status()
            pdf_bytes = resp.content
            with open(raw_path, "wb") as f:
                f.write(pdf_bytes)
        elif os.path.exists(raw_path):
            with open(raw_path, "rb") as f:
                pdf_bytes = f.read()
            source_url = "local-official-pdf"

        if pdf_bytes is None:
            print(
                f"  [{snap_date}] MISSING official PDF (drop official PDF at {raw_path})"
            )
            snapshots_out.append(
                {
                    "snapshot_date": snap_date,
                    "valid_from": spec["valid_from"],
                    "valid_to": spec["valid_to"],
                    "effective_date_verified": spec["effective_date_verified"],
                    "amendment_act": spec["amendment_act"],
                    "source_status": "missing_official_pdf",
                    "source_url": None,
                    "raw_file": raw_path,
                    "article_count": 0,
                    "provisions": [],
                }
            )
            continue

        reader = PdfReader(io.BytesIO(pdf_bytes))
        full_text = "\n".join((page.extract_text() or "") for page in reader.pages)
        articles = split_into_articles(full_text)
        provisions = build_provision_versions(
            spec, articles, source_url, raw_path, now_iso
        )
        versions_by_date[snap_date] = provisions

        print(f"  [{snap_date}] OK — {len(provisions)} immutable article versions")
        snapshots_out.append(
            {
                "snapshot_date": snap_date,
                "valid_from": spec["valid_from"],
                "valid_to": spec["valid_to"],
                "effective_date_verified": spec["effective_date_verified"],
                "amendment_act": spec["amendment_act"],
                "source_status": "ok",
                "source_url": source_url,
                "raw_file": raw_path,
                "article_count": len(provisions),
                "provisions": provisions,
            }
        )

    available = [
        s["snapshot_date"]
        for s in SNAPSHOT_SPECS
        if s["snapshot_date"] in versions_by_date
    ]
    diffs = [
        compute_snapshot_diff(
            available[i],
            available[i + 1],
            versions_by_date[available[i]],
            versions_by_date[available[i + 1]],
        )
        for i in range(len(available) - 1)
    ]

    os.makedirs(os.path.dirname(SNAPSHOT_METADATA_PATH), exist_ok=True)
    with open(SNAPSHOT_METADATA_PATH, "w", encoding="utf-8") as f:
        json.dump(
            {"law_id": LAW_ID, "snapshots": snapshots_out},
            f,
            ensure_ascii=False,
            indent=2,
        )
    with open(SNAPSHOT_DIFFS_PATH, "w", encoding="utf-8") as f:
        json.dump({"law_id": LAW_ID, "diffs": diffs}, f, ensure_ascii=False, indent=2)

    print(f"  - Snapshots metadata written: {SNAPSHOT_METADATA_PATH}")
    print(f"  - Article-level diffs written: {SNAPSHOT_DIFFS_PATH}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Extract current BayBO and historical snapshots."
    )
    parser.add_argument(
        "--current-only",
        action="store_true",
        help="Only crawl current BAYERN.RECHT articles",
    )
    parser.add_argument(
        "--snapshots-only",
        action="store_true",
        help="Only build historical snapshots and diffs",
    )
    args = parser.parse_args()

    with httpx.Client(follow_redirects=True) as client:
        if not args.snapshots_only:
            extract_current_baybo(client)
        if not args.current_only:
            build_historical_snapshots(client)
