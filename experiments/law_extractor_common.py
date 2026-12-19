import hashlib
import json
import os
from datetime import datetime, timezone

import httpx


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def compute_content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_existing_metadata(metadata_path: str) -> tuple[dict, dict]:
    """Load existing metadata JSON and index articles by suffix."""
    if os.path.exists(metadata_path):
        try:
            with open(metadata_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if "articles" in data and isinstance(data["articles"], list):
                by_suffix = {a["suffix"]: a for a in data["articles"] if "suffix" in a}
                return data, by_suffix
        except (json.JSONDecodeError, KeyError, TypeError):
            pass
    return {"articles": []}, {}


def save_metadata(metadata_path: str, articles: list[dict]) -> None:
    os.makedirs(os.path.dirname(metadata_path), exist_ok=True)
    with open(metadata_path, "w", encoding="utf-8") as f:
        json.dump({"articles": articles}, f, ensure_ascii=False, indent=2)


def refresh_html(
    client: httpx.Client,
    url: str,
    dest_path: str,
    existing: dict | None,
    timeout: int = 60,
) -> tuple[int, str | None, str | None, str | None, bool]:
    """Download/refresh HTML using ETag/Last-Modified when a local file exists."""
    headers = {}
    if existing and os.path.exists(dest_path):
        if existing.get("html_etag"):
            headers["If-None-Match"] = existing["html_etag"]
        if existing.get("html_last_modified"):
            headers["If-Modified-Since"] = existing["html_last_modified"]

    try:
        resp = client.get(url, headers=headers, timeout=timeout)
        if resp.status_code == 304:
            return (
                304,
                dest_path,
                existing.get("html_etag"),
                existing.get("html_last_modified"),
                False,
            )

        resp.raise_for_status()
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        with open(dest_path, "wb") as f:
            f.write(resp.content)
        return (
            resp.status_code,
            dest_path,
            resp.headers.get("ETag"),
            resp.headers.get("Last-Modified"),
            True,
        )
    except Exception as exc:
        print(f"HTML ERROR ({exc}) ", end="")
        fallback_path = (
            dest_path
            if os.path.exists(dest_path)
            else (existing.get("raw_file") if existing else None)
        )
        return (
            0,
            fallback_path,
            existing.get("html_etag") if existing else None,
            existing.get("html_last_modified") if existing else None,
            False,
        )


def merge_article_record(
    *,
    law_id: str,
    suffix: str,
    url: str,
    title: str,
    content_hash: str,
    source_published_on: str | None,
    http_status: int,
    raw_file: str | None,
    html_etag: str | None,
    html_last_modified: str | None,
    extraction_note: str,
    existing: dict | None,
) -> tuple[dict, str]:
    """Return (metadata_record, status) where status is NEW, UNCHANGED, or UPDATED."""
    now_iso = utc_now_iso()
    normalized_raw = raw_file.replace("\\", "/") if raw_file else None

    if existing is None:
        return (
            {
                "law_id": law_id,
                "suffix": suffix,
                "url": url,
                "title": title,
                "content_hash": content_hash,
                "source_published_on": source_published_on,
                "fetched_at": now_iso,
                "http_status": http_status,
                "raw_file": normalized_raw,
                "html_etag": html_etag,
                "html_last_modified": html_last_modified,
                "extraction_note": extraction_note,
                "is_new": True,
            },
            "NEW",
        )

    if existing.get("content_hash") == content_hash:
        meta = dict(existing)
        meta["raw_file"] = normalized_raw
        meta["http_status"] = http_status
        meta["html_etag"] = html_etag
        meta["html_last_modified"] = html_last_modified
        return meta, "UNCHANGED"

    return (
        {
            "law_id": law_id,
            "suffix": suffix,
            "url": url,
            "title": title,
            "content_hash": content_hash,
            "source_published_on": source_published_on,
            "fetched_at": now_iso,
            "http_status": http_status,
            "raw_file": normalized_raw,
            "html_etag": html_etag,
            "html_last_modified": html_last_modified,
            "extraction_note": f"{extraction_note} Content updated since last run.",
            "is_new": False,
        },
        "UPDATED",
    )


def print_summary(
    *,
    law_id: str,
    metadata_path: str,
    html_dir: str,
    total: int,
    new_items: list[dict],
    updated_items: list[dict],
    unchanged_count: int,
    html_saved_count: int,
    errors: list[str],
) -> None:
    print(f"\n{'=' * 60}")
    print(f"Extraction complete ({law_id}):")
    print(f"  - Metadata written: {metadata_path}")
    print(f"  - HTML directory: {html_dir}")
    print(f"  - HTML files saved/refreshed: {html_saved_count}")
    print(f"  - Total articles: {total}")
    print(f"  - New articles: {len(new_items)}")
    print(f"  - Updated articles: {len(updated_items)}")
    print(f"  - Unchanged articles: {unchanged_count}")
    print(f"  - Errors: {len(errors)}")
    if new_items:
        preview = ", ".join(a["suffix"] for a in new_items[:5])
        suffix = "..." if len(new_items) > 5 else ""
        print(f"  - New suffixes: {preview}{suffix}")
    if errors:
        print(f"  - Error suffixes: {', '.join(errors)}")
    print(f"{'=' * 60}")
