import io
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

import httpx

from law_extractor_common import (
    compute_content_hash,
    load_existing_metadata,
    merge_article_record,
    print_summary,
    refresh_html,
    save_metadata,
)

LAW_ID = "bau-nvo"
METADATA_PATH = "data/metadata/bau_nvo_articles_metadata.json"
HTML_OUTPUT_DIR = f"data/{LAW_ID}"
BAUNVO_IDENTIFIER = "baunvo"
BASE_URL = "https://www.gesetze-im-internet.de"


def download_bau_nvo_xml(client: httpx.Client) -> bytes:
    xml_url = f"{BASE_URL}/{BAUNVO_IDENTIFIER}/xml.zip"
    try:
        resp = client.get(xml_url, timeout=120)
        resp.raise_for_status()
        print(f"  Downloaded {len(resp.content)} bytes from {xml_url}")
    except Exception as exc:
        print(f"  ERROR: Could not download BauNVO XML from {xml_url}: {exc}")
        sys.exit(1)

    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        xml_names = [n for n in zf.namelist() if n.lower().endswith(".xml")]
        if not xml_names:
            print("  ERROR: No .xml file found inside xml.zip")
            sys.exit(1)
        return zf.read(xml_names[0])


def parse_bau_nvo_xml(xml_content: bytes) -> list[dict]:
    root = ET.fromstring(xml_content)
    sections: list[dict] = []

    for norm in root.findall(".//norm"):
        enbez = norm.findtext("./metadaten/enbez")
        if not enbez:
            continue

        match = re.match(r"^§\s*(\d+[a-z]?)$", enbez.strip())
        if not match:
            continue

        suffix = match.group(1)
        titel_elem = norm.find("./metadaten/titel")
        title = (
            " ".join("".join(titel_elem.itertext()).split())
            if titel_elem is not None
            else f"BauNVO § {suffix}"
        )

        text_elem = norm.find("./textdaten/text")
        text = (
            "\n".join(line.strip() for line in text_elem.itertext() if line.strip())
            if text_elem is not None
            else ""
        )

        sections.append({"suffix": suffix, "title": title, "text": text})

    return sections


if __name__ == "__main__":
    _, existing_by_suffix = load_existing_metadata(METADATA_PATH)
    os.makedirs(HTML_OUTPUT_DIR, exist_ok=True)

    final_articles: list[dict] = []
    new_articles: list[dict] = []
    updated_articles: list[dict] = []
    unchanged_count = 0
    html_saved_count = 0
    errors: list[str] = []
    seen_suffixes: set[str] = set()

    with httpx.Client(follow_redirects=True) as client:
        print(
            f"Extracting {LAW_ID} from official GII archive (known: {len(existing_by_suffix)})..."
        )
        xml_content = download_bau_nvo_xml(client)
        sections = parse_bau_nvo_xml(xml_content)
        print(f"  Extracted {len(sections)} articles from XML\n")

        for section in sections:
            suffix = section["suffix"]
            if suffix in seen_suffixes:
                continue
            seen_suffixes.add(suffix)

            section_url = f"{BASE_URL}/{BAUNVO_IDENTIFIER}/__{suffix}.html"
            html_path = os.path.join(HTML_OUTPUT_DIR, f"__{suffix}.html")
            existing = existing_by_suffix.get(suffix)

            print(f"  Processing § {suffix}: ", end="")
            http_status, saved_path, etag, last_mod, html_changed = refresh_html(
                client, section_url, html_path, existing
            )
            if html_changed:
                html_saved_count += 1
            if http_status == 0:
                errors.append(suffix)

            meta, status = merge_article_record(
                law_id=LAW_ID,
                suffix=suffix,
                url=section_url,
                title=section["title"],
                content_hash=compute_content_hash(section["text"]),
                source_published_on=None,
                http_status=http_status,
                raw_file=saved_path,
                html_etag=etag,
                html_last_modified=last_mod,
                extraction_note="Extracted from official GII XML archive with local HTML snapshot.",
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
