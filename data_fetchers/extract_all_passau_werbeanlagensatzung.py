"""Extract Passau's Werbeanlagensatzung DYNAMICALLY from Passau Stadtrecht
and track amendments via Passau's Amtsblatt archive.

- Current text: discovered from Passau Stadtrecht page
- Amendments: discovered from Passau Downloadcenter (Amtsblatt PDFs)
- Repo rule: raw PDFs saved under data/passau-werbeanlagen/ (gitignored);
  only metadata, SHA-256 hashes, and source URLs are written to JSON.

Run:
    python experiments\\extract_all_passau_werbeanlagensatzung.py
"""

import hashlib
import io
import json
import os
import re
from datetime import datetime, timezone
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

METADATA_PATH = "data/metadata/passau_werbeanlagen_articles_metadata.json"
RAW_DIR = "data/passau-werbeanlagen"
LAW_ID = "passau-werbeanlagen"

STADTRECHT_URL = "https://www.passau.de/rathaus-buergerservice/politik/stadtrecht-satzungen-verordnungen/"
DOWNLOADCENTER_URL = (
    "https://www.passau.de/rathaus-buergerservice/buergerservice/downloadcenter/"
)

# Matches "Werbeanlagensatzung" or the full official title phrasing
KEYWORD_RE = re.compile(
    r"werbeanlagensatzung|anlagen\s+zur\s+außenwerbung", re.IGNORECASE
)
AMTSBLATT_LINK_RE = re.compile(r"Amtsblatt[_-](\d{4})[_-](\d+)\.pdf", re.IGNORECASE)
AMTSBLATT_DATE_RE = re.compile(r"vom\s+(\d{2}\.\d{2}\.\d{4})")
HEADER_BEKANNTMACHUNG_RE = re.compile(
    r"Amtsblatt\s+Nr\.\s*\d+(?:/\d{4})?\s+vom\s+(\d{2}\.\d{2}\.\d{4})"
)


def load_existing_metadata() -> tuple[dict, dict, set[str]]:
    """Load existing metadata JSON, index entries by suffix, and load checked Amtsblätter."""
    if os.path.exists(METADATA_PATH):
        try:
            with open(METADATA_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            articles = data.get("articles", [])
            by_suffix = {a["suffix"]: a for a in articles if "suffix" in a}
            checked = set(data.get("checked_amtsblaetter", []))
            return data, by_suffix, checked
        except (json.JSONDecodeError, KeyError, TypeError):
            pass
    return {"articles": [], "checked_amtsblaetter": []}, {}, set()


def extract_pdf_text(pdf_bytes: bytes) -> str:
    """Extract normalized text from a PDF for deterministic hashing."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    chunks = [(page.extract_text() or "") for page in reader.pages]
    text = re.sub(r"-\s*\n\s*", "", "\n".join(chunks))
    return re.sub(r"\s+", " ", text).strip()


def compute_text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def discover_stadtrecht_pdf(client: httpx.Client) -> tuple[str, str]:
    """Find the current Werbeanlagensatzung PDF URL on Passau's Stadtrecht page."""
    resp = client.get(STADTRECHT_URL, timeout=60)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    for a in soup.find_all("a", href=True):
        href = a["href"]
        label = " ".join(a.get_text(" ", strip=True).split())
        if href.lower().endswith(".pdf") and (
            "werbeanlagensatzung" in href.lower()
            or "werbeanlagensatzung" in label.lower()
        ):
            return (
                urljoin(STADTRECHT_URL, href),
                label or "Werbeanlagensatzung (Stadtrecht)",
            )

    raise RuntimeError(
        f"Could not find Werbeanlagensatzung PDF link on {STADTRECHT_URL}"
    )


def discover_amtsblatt_pdfs(client: httpx.Client) -> list[dict]:
    """Find all Amtsblatt PDF links listed on Passau's Downloadcenter page."""
    resp = client.get(DOWNLOADCENTER_URL, timeout=60)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    found: dict[str, dict] = {}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        match = AMTSBLATT_LINK_RE.search(href)
        if not match:
            continue
        year, issue = match.group(1), match.group(2)
        suffix = f"amtsblatt-{year}-{issue}"
        label = " ".join(a.get_text(" ", strip=True).split())
        date_match = AMTSBLATT_DATE_RE.search(label)
        found[suffix] = {
            "suffix": suffix,
            "url": urljoin(DOWNLOADCENTER_URL, href),
            "title": label or f"Amtsblatt {year}-{issue}",
            "source_published_on": date_match.group(1) if date_match else None,
        }

    return sorted(found.values(), key=lambda x: x["suffix"], reverse=True)


def save_raw_if_changed(dest_path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    if os.path.exists(dest_path):
        with open(dest_path, "rb") as f:
            if f.read() == data:
                return
    with open(dest_path, "wb") as f:
        f.write(data)


def upsert_entry(
    existing_by_suffix: dict,
    entry: dict,
    new_list: list,
    updated_list: list,
) -> tuple[dict, str]:
    """Compare against existing metadata and classify as NEW, UPDATED, or UNCHANGED."""
    existing = existing_by_suffix.get(entry["suffix"])
    if existing is None:
        entry["is_new"] = True
        new_list.append(entry)
        return entry, "NEW"
    if existing.get("content_hash") == entry["content_hash"]:
        return existing, "UNCHANGED"
    entry["is_new"] = False
    updated_list.append(entry)
    return entry, "UPDATED"


if __name__ == "__main__":
    _, existing_by_suffix, checked_amtsblaetter = load_existing_metadata()
    os.makedirs(RAW_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(METADATA_PATH), exist_ok=True)

    final_articles: list[dict] = []
    new_articles: list[dict] = []
    updated_articles: list[dict] = []
    unchanged_count = 0
    errors: list[str] = []

    with httpx.Client(follow_redirects=True) as client:
        # 1. Current text from Passau Stadtrecht
        print("Discovering current Werbeanlagensatzung from Passau Stadtrecht...")
        try:
            pdf_url, pdf_title = discover_stadtrecht_pdf(client)
            resp = client.get(pdf_url, timeout=120)
            resp.raise_for_status()

            pdf_text = extract_pdf_text(resp.content)
            content_hash = compute_text_hash(pdf_text)
            raw_path = os.path.join(RAW_DIR, "stadtrecht-current.pdf")
            save_raw_if_changed(raw_path, resp.content)

            # Handles both "Amtsblatt Nr. 25/2013 vom 25.09.2013" and "Amtsblatt Nr. 20 vom 27.08.2025"
            dates = HEADER_BEKANNTMACHUNG_RE.findall(pdf_text)
            published_on = dates[-1] if dates else None

            entry = {
                "suffix": "stadtrecht-current",
                "url": pdf_url,
                "title": pdf_title,
                "content_hash": content_hash,
                "source_published_on": published_on,
                "law_id": LAW_ID,
                "fetched_at": datetime.now(timezone.utc)
                .isoformat()
                .replace("+00:00", "Z"),
                "http_status": resp.status_code,
                "raw_file": raw_path,
                "extraction_note": (
                    "Current Werbeanlagensatzung PDF from Passau Stadtrecht. "
                    "Raw PDF saved locally (gitignored); only metadata and hash committed."
                ),
            }
            meta, status = upsert_entry(
                existing_by_suffix, entry, new_articles, updated_articles
            )
            if status == "UNCHANGED":
                unchanged_count += 1
            print(f"  Processing stadtrecht-current: {status}")
            final_articles.append(meta)
        except Exception as exc:
            print(f"  ERROR fetching Stadtrecht PDF: {exc}")
            errors.append("stadtrecht-current")

        # 2. Scan Passau Amtsblätter for amendments
        print("Checking Passau Amtsblatt archive for Werbeanlagensatzung amendments...")
        try:
            amtsblaetter = discover_amtsblatt_pdfs(client)
            print(f"  Found {len(amtsblaetter)} Amtsblatt PDFs on Downloadcenter")

            for ab in amtsblaetter:
                suffix = ab["suffix"]

                if suffix in existing_by_suffix:
                    final_articles.append(existing_by_suffix[suffix])
                    unchanged_count += 1
                    print(f"  Processing {suffix}: UNCHANGED")
                    continue

                if suffix in checked_amtsblaetter:
                    continue

                try:
                    resp = client.get(ab["url"], timeout=60)
                    resp.raise_for_status()
                    text = extract_pdf_text(resp.content)
                    checked_amtsblaetter.add(suffix)

                    if not KEYWORD_RE.search(text):
                        continue

                    raw_path = os.path.join(RAW_DIR, f"{suffix}.pdf")
                    save_raw_if_changed(raw_path, resp.content)
                    entry = {
                        "suffix": suffix,
                        "url": ab["url"],
                        "title": ab["title"],
                        "content_hash": compute_text_hash(text),
                        "source_published_on": ab["source_published_on"],
                        "law_id": LAW_ID,
                        "fetched_at": datetime.now(timezone.utc)
                        .isoformat()
                        .replace("+00:00", "Z"),
                        "http_status": resp.status_code,
                        "raw_file": raw_path,
                        "extraction_note": (
                            "Official Passau Amtsblatt mentioning Werbeanlagensatzung. "
                            "Raw PDF saved locally (gitignored)."
                        ),
                    }
                    meta, status = upsert_entry(
                        existing_by_suffix, entry, new_articles, updated_articles
                    )
                    print(f"  Processing {suffix}: {status} (amendment match)")
                    final_articles.append(meta)
                except Exception as exc:
                    print(f"  ERROR checking {suffix}: {exc}")
                    errors.append(suffix)
        except Exception as exc:
            print(f"  ERROR listing Amtsblätter: {exc}")
            errors.append("amtsblatt-index")

    output_data = {
        "articles": final_articles,
        "checked_amtsblaetter": sorted(checked_amtsblaetter),
    }
    with open(METADATA_PATH, "w", encoding="utf-8") as f:
        json.dump(output_data, f, ensure_ascii=False, indent=2)

    print(f"\n{'=' * 60}")
    print("Extraction complete:")
    print(f"  - Metadata written: {METADATA_PATH}")
    print(f"  - Raw PDF directory: {RAW_DIR} (gitignored)")
    print(f"  - Total records: {len(final_articles)}")
    print(f"  - New records: {len(new_articles)}")
    print(f"  - Updated records: {len(updated_articles)}")
    print(f"  - Unchanged records: {unchanged_count}")
    print(f"  - Checked Amtsblätter: {len(checked_amtsblaetter)}")
    print(f"  - Errors: {len(errors)}")
    print(f"{'=' * 60}")
