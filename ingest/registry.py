"""List and monitor explicitly selected sources, without following citations."""

import argparse
import hashlib
import json
import os
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psycopg

from store.federal_laws import FEDERAL
from store.queries import database_conninfo

DEFAULT_REGISTRY = Path(__file__).with_name("sources.json")

# These are coverage targets, not claims that a usable source has been located.
BAVARIAN = (
    "BayBO",
    "BauVorlV",
    "GaStellV",
    "FeuV",
    "VStättV",
    "VkV",
    "BayDSchG",
    "BayNatSchG",
    "BayWG",
    "BayLplG",
    "BayStrWG",
    "BayVwVfG",
    "BayTB",
)
PASSAU = (
    ("stpls", "Stellplatzsatzung", "Complete statute and amendments"),
    ("werbeanlagen", "Werbeanlagensatzung", "Complete statute and amendments"),
    ("stadtbild", "Stadtbildsatzung", "Complete statute and amendments"),
    (
        "bebauungsplaene",
        "Bebauungspläne",
        "Plans registered for Passau, including maps and annexes",
    ),
    ("flaechennutzungsplaene", "Flächennutzungspläne", "Passau land-use plans and annexes"),
    (
        "sanierungssatzungen",
        "Redevelopment statutes",
        "Passau redevelopment statutes and amendments",
    ),
    (
        "erschliessungsbeitraege",
        "Infrastructure contribution statutes",
        "Passau contribution statutes and amendments",
    ),
    (
        "entwaesserung",
        "Drainage and wastewater regulations",
        "Passau drainage and wastewater regulations",
    ),
    ("sondernutzung", "Special-use regulations", "Passau special-use regulations"),
    (
        "umweltschutz",
        "Local environmental protection regulations",
        "Passau environmental protection regulations",
    ),
    (
        "aenderungen_und_anlagen",
        "Municipal amendments and annexes",
        "Amendments and annexes of registered Passau families",
    ),
)


def targets():
    result = []
    for jurisdiction, prefix, names in (("federal", "de", FEDERAL), ("bavarian", "by", BAVARIAN)):
        result.extend(
            {
                "id": f"{prefix}/{name.lower().replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue')}",
                "name": name,
                "jurisdiction": jurisdiction,
                "boundary": "Complete instrument, including amendments and annexes",
            }
            for name in names
        )
    result.extend(
        {"id": f"by-passau/{slug}", "name": name, "jurisdiction": "passau", "boundary": boundary}
        for slug, name, boundary in PASSAU
    )
    return result


def read_sources(path: Path):
    sources = json.loads(path.read_text(encoding="utf-8"))["sources"]
    target_ids = {target["id"] for target in targets()}
    seen = set()
    for source in sources:
        key = (source["target"], source["url"])
        if source["target"] not in target_ids or key in seen:
            raise ValueError(f"Unknown target or duplicate source: {key}")
        parts = urlsplit(source["url"])
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or parts.username
            or parts.password
        ):
            raise ValueError(f"Invalid source URL: {source['url']}")
        if not isinstance(source.get("rights"), dict) or not source.get("extraction_method"):
            raise ValueError(f"Missing source rights or extraction method: {key}")
        if any(value is True for value in source["rights"].values()) and not source.get(
            "rights_basis"
        ):
            raise ValueError(f"Permitted source needs a rights basis: {key}")
        seen.add(key)
    return sources


def require_publication(sources, target, url):
    source = next((s for s in sources if s["target"] == target and s["url"] == url), None)
    if source is None or any(
        source["rights"].get(right) is not True for right in ("acquire", "retain", "display")
    ):
        raise ValueError(f"Unapproved source rights for {target}: {url}")
    return source


def archive_original(original: bytes, archive_dir: Path):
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
    return digest, destination


def fetch_original(url: str) -> bytes:
    last_error = None
    for attempt in range(3):
        try:
            with httpx.stream("GET", url, timeout=120, follow_redirects=False) as response:
                response.raise_for_status()
                chunks, length = [], 0
                for chunk in response.iter_bytes():
                    length += len(chunk)
                    if length > 50 * 1024 * 1024:
                        raise ValueError("Source exceeds 50 MiB")
                    chunks.append(chunk)
                return b"".join(chunks)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 429 and exc.response.status_code < 500:
                raise
            last_error = exc
        except (httpx.TransportError, OSError) as exc:
            last_error = exc
        if attempt < 2:
            time.sleep(0.25 * (2**attempt))
    raise last_error


def source_change(conn, target, url, digest):
    latest = conn.execute(
        """SELECT content_hash FROM source_observations
        WHERE target_id = %s AND source_url = %s ORDER BY id DESC LIMIT 1""",
        (target, url),
    ).fetchone()
    if latest is None:
        latest = conn.execute(
            """SELECT content_hash FROM document_versions
            WHERE source_url = %s ORDER BY retrieved_at DESC LIMIT 1""",
            (url,),
        ).fetchone()
    return "new" if latest is None else "unchanged" if latest[0] == digest else "changed"


def check_source(conn, source, archive_dir, apply):
    rights = source["rights"]
    result = {"target": source["target"], "url": source["url"]}
    if rights.get("acquire") is not True or rights.get("retain") is not True:
        state = (
            "rights_denied"
            if rights.get("acquire") is False or rights.get("retain") is False
            else "rights_unknown"
        )
        return {**result, "state": state}
    try:
        original = fetch_original(source["url"])
    except (httpx.HTTPError, OSError, ValueError) as exc:
        return {**result, "state": "unavailable", "reason": str(exc)}
    digest = hashlib.sha256(original).hexdigest()
    state = source_change(conn, source["target"], source["url"], digest)
    if apply:
        digest, destination = archive_original(original, archive_dir)
        method = source["extraction_method"]
        doc_id = hashlib.sha256(f"{digest}\n{source['url']}\n{method}".encode()).hexdigest()
        now = datetime.now(UTC)
        conn.execute(
            """INSERT INTO document_versions
            (id, content_hash, source_url, retrieved_at, extraction_method, archive_path)
            VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE
            SET archive_path = EXCLUDED.archive_path""",
            (doc_id, digest, source["url"], now, method, str(destination)),
        )
        conn.execute(
            """INSERT INTO source_observations
            (target_id, source_url, content_hash, observed_at, document_version_id)
            VALUES (%s, %s, %s, %s, %s)""",
            (source["target"], source["url"], digest, now, doc_id),
        )
    return {**result, "state": state}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--check", action="store_true", help="Check explicitly registered source URLs"
    )
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--archive-dir", type=Path, default=Path("data/originals"))
    args = parser.parse_args()
    sources = read_sources(args.registry)
    configured = {s["target"] for s in sources}
    result = [
        {**target, "status": "configured" if target["id"] in configured else "unconfigured"}
        for target in targets()
    ]
    if args.apply and not args.check:
        parser.error("--apply requires --check")
    output = {"targets": result, "sources": sources}
    if args.check:
        with psycopg.connect(database_conninfo()) as conn:
            output["checks"] = [
                check_source(conn, source, args.archive_dir, args.apply) for source in sources
            ]
    print(json.dumps(output, ensure_ascii=True))


if __name__ == "__main__":
    main()
