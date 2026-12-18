"""Simple fetcher demo: pull a page from Bayern Recht and output metadata.

This script demonstrates the ingestion pattern used by BaurechtRAG:
- Fetch a URL (here the BAYERN.RECHT search page, since direct BayBO links
  require POST-form navigation on the site).
- Compute a SHA-256 hash of the fetched HTML.
- Emit a JSON metadata record. The raw law text must NOT be committed
  (see .gitignore: data/raw/ is git-ignored). Only the metadata (hash, URL,
  fetch date) is committed to the repo.

Note: The BAYERN.RECHT website uses a POST-based search form. This demo
posts a search for "Bayere Bauordnung" and captures the resulting HTML
hash as a proxy for version metadata. A production fetcher would parse
articles, extract dates, compute hashes per version, etc.

Run:
    python experiments\fetch_demo.py
"""

import json
import hashlib
import sys
from datetime import datetime, timezone
from urllib.parse import urlencode

import httpx

SEARCH_URL = "https://www.gesetze-bayern.de/"
POST_SEARCH_ENDPOINT = "/Search"


def fetch_meta() -> dict:
    # Step 1: GET the landing page (needed for CSRF/session cookies)
    resp = httpx.get(SEARCH_URL, timeout=30)
    resp.raise_for_status()

    # Step 2: POST the search form for "Bayere Bauordnung"
    # The form on BAYERN.RECHT uses method="post" to /Search.
    # We submit a minimal query; exact field names may need adjustment
    # after manual inspection of the form.
    post_resp = httpx.post(
        SEARCH_URL,
        data={"s": "Bayere Bauordnung"},  # simplified: the site's search input name
        timeout=30,
        follow_redirects=True,
    )
    post_resp.raise_for_status()

    # Step 3: compute hash of the resulting HTML (as a proxy for version metadata)
    content = post_resp.text
    content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

    # Step 4: capture the final URL after redirects, appending the search
    # query for reproducibility. The site redirects to the landing page
    # (?/no query), so we add the query to preserve the search state.
    final_url_str = str(post_resp.url)
    if "?" not in final_url_str:
        # The final URL from httpx ends with '/' (the landing page).
        # Append '?query' directly — the result is e.g.
        # https://www.gesetze-bayern.de/?s=Bayere+Bauordnung
        final_url_str = final_url_str + "?" + urlencode({"s": "Bayere Bauordnung"})

    meta = {
        "url": SEARCH_URL,
        "search_query": "Bayere Bauordnung",
        "fetched_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "content_sha256": content_hash,
        "status_code": post_resp.status_code,
        "final_url": final_url_str,
        "content_length": len(content),
    }
    return meta


if __name__ == "__main__":
    try:
        meta = fetch_meta()
        print(json.dumps(meta, ensure_ascii=False, indent=2))
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)