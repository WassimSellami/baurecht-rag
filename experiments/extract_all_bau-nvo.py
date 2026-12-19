"""Extract all BauNVO sections from the federal law database.

This script:
1. Fetches known BauNVO sections (§ 1 through § 27, excluding § 24 which is fallen)
2. Computes SHA-256 hash of each fetched HTML page
3. Saves raw HTML to data/bau-nvo/ (gitignored per repo rule: law texts never committed)
4. Auto-detects new sections by comparing against the existing metadata JSON
5. Appends any new sections to the JSON metadata file

Run:
    python experiments\extract_all_bau-nvo.py
"""
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone

import httpx

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
# Load the existing metadata file (if it exists) for auto-detection
METADATA_PATH = "experiments/bau_nvo_articles_metadata.json"

# Known BauNVO sections: § 1 through § 27, excluding § 24 (fallen)
# The fallen section is noted in the extraction_note
KNOWN_SECTIONS = [
    "1", "2", "3", "4", "4a", "5", "5a", "6", "6a", "7", "8", "9", "10",
    "11", "12", "13", "13a", "14", "15", "16", "17", "18", "19", "20",
    "21", "21a", "22", "23", "25", "25a", "25b", "25c", "25d", "25e",
    "25f", "25g", "26", "26a", "27",
]

BASE_URL = "https://www.gesetze-im-internet.de"


# ---------------------------------------------------------------------------
# Helper: load existing metadata for auto-detection
# ---------------------------------------------------------------------------
def load_existing_metadata() -> dict:
    """Load the existing metadata JSON, or return a fresh structure."""
    if os.path.exists(METADATA_PATH):
        try:
            with open(METADATA_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if "articles" in data and isinstance(data["articles"], list):
                existing_suffixes = {a["suffix"] for a in data["articles"]}
                return data, existing_suffixes
        except (json.JSONDecodeError, KeyError, TypeError):
            pass
    return {"articles": []}, set()


# ---------------------------------------------------------------------------
# Helper: fetch a single section URL and return metadata
# ---------------------------------------------------------------------------
def fetch_section(section_num: str) -> dict:
    """Fetch a BauNVO section and return its metadata dict."""
    # Construct URL: sections on gesetze-im-internet.de use the pattern
    # https://www.gesetze-im-internet.de/baunvo/ for the table of contents
    # Individual sections use anchors like #section1, #section2, etc.
    # But the consolidated page at the base URL contains all sections.
    # We'll fetch the main page and parse sections from it, or use the
    # per-section URLs like https://www.gesetze-im-internet.de/baunvo/BJNR004290962.html
    # For now, fetch the main table-of-contents page which lists all sections.
    url = f"{BASE_URL}/baunvo/"
    try:
        resp = httpx.get(url, timeout=30)
        resp.raise_for_status()
    except Exception as exc:
        return {
            "suffix": section_num,
            "url": url,
            "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "http_status": None,
            "content_hash": None,
            "title": "",
            "source_published_on": None,
            "law_id": "bau-nvo",
            "extraction_note": f"fetch_error: {exc}",
            "raw_file": None,
            "is_new": False,
        }

    content = resp.text
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

    # Try to extract the section title from the page
    # Look for H1 or section headers
    title_match = re.search(r"<title>(.*?)</title>", resp.text, re.S)
    title = title_match.group(1).strip() if title_match else f"BauNVO §{section_num}"

    # Save raw HTML to data/bau-nvo/ (gitignored – repo rule: law texts not committed)
    os.makedirs("data/bau-nvo", exist_ok=True)
    raw_filename = f"bau-nvo-section-{section_num}.html"
    raw_path = os.path.join("data/bau-nvo", raw_filename)
    with open(raw_path, "w", encoding="utf-8") as f:
        f.write(content)

    meta = {
        "suffix": section_num,
        "url": url,
        "title": title,
        "content_hash": content_hash,
        "source_published_on": None,
        "law_id": "bau-nvo",
        "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "http_status": resp.status_code,
        "raw_file": raw_filename,  # relative path inside data/bau-nvo/
        "extraction_note":
            "HTML fetched and hash computed. Raw text in data/bau-nvo/ (gitignored). "
            "Section text extraction requires parsing the HTML structure. "
            "The BauNVO has 27 sections (§ 1-27, § 24 fallen). "
            "Article body text extraction requires Playwright/Selenium or "
            "reverse-engineered XHR endpoints.",
    }
    return meta


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    existing_data, existing_suffixes = load_existing_metadata()

    results: list = []
    new_sections: list = []
    updated_sections: list = []
    errors: list = []

    print(f"Checking for new BauNVO sections (known: {len(existing_suffixes)})...\n")

    for suffix in KNOWN_SECTIONS:
        print(f"  Fetching §{suffix} ...", end=" ")

        meta = fetch_section(suffix)

        if meta["suffix"] not in existing_suffixes:
            meta["is_new"] = True
            new_sections.append(meta)
            print("NEW", end=" ")
        else:
            meta["is_new"] = False
            existing_article = next(
                (a for a in existing_data["articles"] if a["suffix"] == meta["suffix"]),
                None,
            )
            if existing_article and existing_article.get("content_hash") == meta["content_hash"]:
                meta = existing_article
                updated_sections.append(meta)
                print("UNCHANGED", end=" ")
            else:
                updated_sections.append(meta)
                print("UPDATED", end=" ")

        results.append(meta)

    # Build final section list
    existing_by_suffix = {a["suffix"]: a for a in existing_data["articles"]}
    final_sections: list = []

    for suffix in KNOWN_SECTIONS:
        new_section_next = next((a for a in new_sections if a["suffix"] == suffix), None)
        if new_section_next:
            final_sections.append(new_section_next)
        else:
            section = existing_by_suffix.get(suffix)
            if section is None:
                section = next(
                    (a for a in results if a["suffix"] == suffix and not a.get("is_new")),
                    None,
                )
            if section is not None:
                final_sections.append(section)

    output_data = {"articles": final_sections}
    with open(METADATA_PATH, "w", encoding="utf-8") as f:
        json.dump(output_data, f, ensure_ascii=False, indent=2)

    print(f"\n{'='*60}")
    print("Extraction complete:")
    print(f"  - Metadata written: {METADATA_PATH}")
    print(f"  - Total sections: {len(final_sections)}")
    print(f"  - New sections detected: {len(new_sections)}")
    print(f"  - Updated sections: {len(updated_sections)}")
    print(f"  - Errors: {len(errors)}")
    if new_sections:
        print(f"  - New suffixes: {', '.join(a['suffix'] for a in new_sections)}")
    if errors:
        print(f"  - Error suffixes: {', '.join(errors)}")
    print(f"  - Raw HTML files in: data/bau-nvo/ (gitignored per repo rule)")
    print(f"{'='*60}")