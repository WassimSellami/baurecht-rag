"""Extract all BayBO articles from BAYERN.RECHT and auto-detect new additions.

This script:
1. Fetches all 85 known BayBO articles (BayBO + BayBO-1 through BayBO-84)
2. Computes SHA-256 hash of each fetched HTML page
3. Saves raw HTML to data/baybo/ (gitignored per repo rule: law texts never committed)
4. Auto-detects new articles by comparing against the existing metadata JSON
5. Appends any new articles to the JSON metadata file

Run:
    python experiments\extract_all_baybo.py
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
METADATA_PATH = "experiments/baybo_articles_metadata.json"

# Known BayBO suffixes (BayBO root + BayBO-1 through BayBO-84)
KNOWN_SUFFIXES = [
    "BayBO",
] + [f"BayBO-{i}" for i in range(1, 85)]

BASE_URL = "https://www.gesetze-bayern.de"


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
# Helper: fetch a single article URL and return metadata
# ---------------------------------------------------------------------------
def fetch_article(suffix: str) -> dict:
    """Fetch a BayBO article and return its metadata dict."""
    url = f"{BASE_URL}/Content/Document/{suffix}"
    try:
        resp = httpx.get(url, timeout=30)
        resp.raise_for_status()
    except Exception as exc:
        return {
            "suffix": suffix,
            "url": url,
            "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "http_status": None,
            "content_hash": None,
            "title": "",
            "source_published_on": None,
            "law_id": "baybo",
            "extraction_note": f"fetch_error: {exc}",
            "raw_file": None,
            "is_new": False,
        }

    content = resp.text
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

    title_match = re.search(r"<title>(.*?)</title>", resp.text, re.S)
    title = title_match.group(1).strip() if title_match else ""

    source_published_on = None
    gvbl_match = re.search(r"GVBl\.\s*S\.\s*\d+", resp.text)
    if gvbl_match:
        source_published_on = gvbl_match.group(0)

    # Save raw HTML to data/baybo/ (gitignored – repo rule: law texts not committed)
    os.makedirs("data/baybo", exist_ok=True)
    # Organize by suffix: BayBO.html, BayBO-1.html, etc.
    raw_filename = f"{suffix}.html"
    raw_path = os.path.join("data/baybo", raw_filename)
    with open(raw_path, "w", encoding="utf-8") as f:
        f.write(content)

    meta = {
        "suffix": suffix,
        "url": url,
        "title": title,
        "content_hash": content_hash,
        "source_published_on": source_published_on,
        "law_id": "baybo",
        "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "http_status": resp.status_code,
        "raw_file": raw_filename,  # relative path inside data/baybo/
        "extraction_note":
            "HTML fetched and hash computed. Raw text in data/baybo/ (gitignored). "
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
    new_articles: list = []
    updated_articles: list = []
    errors: list = []

    print(f"Checking for new BayBO articles (known: {len(existing_suffixes)})...\n")

    for suffix in KNOWN_SUFFIXES:
        print(f"  Fetching {suffix} ...", end=" ")

        meta = fetch_article(suffix)

        if meta["suffix"] not in existing_suffixes:
            meta["is_new"] = True
            new_articles.append(meta)
            print("NEW", end=" ")
        else:
            meta["is_new"] = False
            existing_article = next(
                (a for a in existing_data["articles"] if a["suffix"] == meta["suffix"]),
                None,
            )
            if existing_article and existing_article.get("content_hash") == meta["content_hash"]:
                meta = existing_article
                updated_articles.append(meta)
                print("UNCHANGED", end=" ")
            else:
                updated_articles.append(meta)
                print("UPDATED", end=" ")

        results.append(meta)

    # Build final article list
    existing_by_suffix = {a["suffix"]: a for a in existing_data["articles"]}
    final_articles: list = []

    for suffix in KNOWN_SUFFIXES:
        new_article_next = next((a for a in new_articles if a["suffix"] == suffix), None)
        if new_article_next:
            final_articles.append(new_article_next)
        else:
            article = existing_by_suffix.get(suffix)
            if article is None:
                article = next(
                    (a for a in results if a["suffix"] == suffix and not a.get("is_new")),
                    None,
                )
            if article is not None:
                final_articles.append(article)

    output_data = {"articles": final_articles}
    with open(METADATA_PATH, "w", encoding="utf-8") as f:
        json.dump(output_data, f, ensure_ascii=False, indent=2)

    print(f"\n{'='*60}")
    print("Extraction complete:")
    print(f"  - Metadata written: {METADATA_PATH}")
    print(f"  - Total articles: {len(final_articles)}")
    print(f"  - New articles detected: {len(new_articles)}")
    print(f"  - Updated articles: {len(updated_articles)}")
    print(f"  - Errors: {len(errors)}")
    if new_articles:
        print(f"  - New suffixes: {', '.join(a['suffix'] for a in new_articles)}")
    if errors:
        print(f"  - Error suffixes: {', '.join(errors)}")
    print(f"  - Raw HTML files in: data/baybo/ (gitignored per repo rule)")
    print(f"{'='*60}")