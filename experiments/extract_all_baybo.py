import os
import re

import httpx
from bs4 import BeautifulSoup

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
METADATA_PATH = "experiments/baybo_articles_metadata.json"
HTML_OUTPUT_DIR = f"data/{LAW_ID}"
BASE_URL = "https://www.gesetze-bayern.de"
ROOT_SUFFIX = "BayBO"
ARTICLE_SUFFIX_RE = re.compile(r"^BayBO(?:-\d+[a-z]?)?$")
ARTICLE_BODY_SELECTORS = (
    "div.docLayoutText",
    "div.cont",
    "div#content",
    "article",
    "main",
)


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

    for tag in container.select("script, style, nav, header, footer, noscript, input, form"):
        tag.decompose()

    return re.sub(r"\s+", " ", container.get_text(separator=" ")).strip()


def compute_content_hash(html: str) -> str:
    """Hash normalized legal article text rather than the full HTML response."""
    return hash_text(extract_deterministic_text(html))


if __name__ == "__main__":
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

    with httpx.Client(follow_redirects=True) as client:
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
