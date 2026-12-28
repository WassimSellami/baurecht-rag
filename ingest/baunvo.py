"""Acquire and parse a dated BauNVO XML source."""

import hashlib
import io
import os
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx

from ingest.load_all import VersionRecord, apply_to_db, normalize_text, sha256_text

SOURCE_URL = "https://www.gesetze-im-internet.de/baunvo/xml.zip"
METHOD = "gesetze-im-internet-xml"
MAX_XML_BYTES = 50 * 1024 * 1024


def acquire(path: Path | None) -> bytes:
    if path is not None:
        return path.read_bytes()
    with httpx.Client(follow_redirects=True, timeout=120) as client:
        response = client.get(SOURCE_URL)
        response.raise_for_status()
        return response.content


def records_from_xml(original: bytes, valid_from, source_url: str) -> list[VersionRecord]:
    if zipfile.is_zipfile(io.BytesIO(original)):
        with zipfile.ZipFile(io.BytesIO(original)) as archive:
            entries = [
                item for item in archive.infolist() if item.filename.lower().endswith(".xml")
            ]
            if len(entries) != 1 or entries[0].file_size > MAX_XML_BYTES:
                raise ValueError("Expected exactly one reasonably sized XML document")
            original = archive.read(entries[0])
    if len(original) > MAX_XML_BYTES:
        raise ValueError("XML document is too large")
    root = ET.fromstring(original)
    records = []
    seen = set()
    for norm in root.findall(".//norm"):
        number = (norm.findtext("./metadaten/enbez") or "").strip()
        match = re.fullmatch(r"§\s*(\d+[a-z]?)", number, re.IGNORECASE)
        if not match:
            if number and number != "Inhaltsübersicht":
                raise ValueError(f"Unsupported BauNVO document part: {number}")
            continue
        if norm.findtext("./metadaten/jurabk") != "BauNVO":
            raise ValueError("Source is not identified as BauNVO")
        section = match.group(1).lower()
        text_element = norm.find("./textdaten/text")
        text = normalize_text(" ".join(text_element.itertext())) if text_element is not None else ""
        title_element = norm.find("./metadaten/titel")
        title = (
            normalize_text(" ".join(title_element.itertext()))
            if title_element is not None
            else None
        )
        if not text and title and title.startswith("(") and title.endswith(")"):
            print(f"Skipping {number}: source has no provision text ({title}).")
            continue
        if not text or section in seen:
            raise ValueError(f"Missing or duplicate section: {number}")
        seen.add(section)
        provision_id = f"de/baunvo/sec-{section}"
        records.append(
            VersionRecord(
                law_id="de/baunvo",
                provision_id=provision_id,
                article_number=section,
                title=title,
                version_id=f"{provision_id}/{valid_from.isoformat()}",
                text=text,
                valid_from=valid_from,
                valid_to=None,
                source_published_on=None,
                effective_date_verified=False,
                content_hash=sha256_text(text),
                source_url=source_url,
            )
        )
    if not records:
        raise ValueError("No BauNVO sections found")
    return records


def apply(
    original: bytes,
    records: list[VersionRecord],
    source_url: str,
    archive_dir: Path,
    database_url: str,
) -> None:
    digest = hashlib.sha256(original).hexdigest()
    archive_dir.mkdir(parents=True, exist_ok=True)
    destination = (archive_dir / digest).resolve()
    if destination.exists():
        if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
            raise ValueError("Existing archived original has the wrong hash")
    else:
        fd, name = tempfile.mkstemp(dir=archive_dir, prefix=".pending-")
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(original)
                output.flush()
                os.fsync(output.fileno())
            os.replace(name, destination)
        finally:
            Path(name).unlink(missing_ok=True)
    document_id = hashlib.sha256(f"{digest}\n{source_url}\n{METHOD}".encode()).hexdigest()
    document = (document_id, digest, source_url, datetime.now(UTC), METHOD, str(destination))
    print(f"BauNVO load: {dict(apply_to_db(records, database_url, document=document))}")
