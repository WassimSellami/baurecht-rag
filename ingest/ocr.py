"""Extract PDF pages locally, marking OCR output for source review.

Run ``python -m ingest.ocr document.pdf``. OCR requires Poppler's pdftoppm
and Tesseract with the German language data installed locally.
"""

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path

from pypdf import PdfReader


def extract_pages(path: Path) -> list[dict]:
    pages = []
    for number, page in enumerate(PdfReader(str(path)).pages, 1):
        text = page.extract_text() or ""
        # A scan can have a small text overlay. Any embedded image may carry
        # additional legal text, so require OCR and review for the whole page.
        if text.strip() and not page.images:
            pages.append({"page": number, "method": "pdf-text", "text": text, "review_required": False})
            continue
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory) / "page"
            try:
                subprocess.run(
                    ["pdftoppm", "-f", str(number), "-l", str(number), "-singlefile",
                     "-r", "300", "-png", str(path), str(prefix)],
                    check=True, capture_output=True,
                )
                result = subprocess.run(
                    ["tesseract", str(prefix.with_suffix('.png')), "stdout", "-l", "deu"],
                    check=True, capture_output=True,
                )
                text = result.stdout.decode("utf-8")
            except (OSError, subprocess.CalledProcessError, UnicodeError) as exc:
                raise ValueError(f"Page {number}: local German OCR failed: {exc}") from exc
        pages.append({"page": number, "method": "tesseract-deu", "text": text, "review_required": True})
    return pages


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--source-url", required=True, help="Registered URL of this original")
    parser.add_argument("--target", required=True, help="Registered law ID")
    parser.add_argument("--registry", type=Path)
    parser.add_argument("--review", type=Path, help="Reviewed extraction report")
    parser.add_argument("--article-number", help="Number of the provision in this PDF")
    parser.add_argument("--valid-from", type=date.fromisoformat)
    parser.add_argument("--archive-dir", type=Path, default=Path("data/originals"))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    from ingest.registry import DEFAULT_REGISTRY, read_sources, require_publication

    require_publication(read_sources(args.registry or DEFAULT_REGISTRY), args.target, args.source_url)
    original = args.pdf.read_bytes()
    digest = hashlib.sha256(original).hexdigest()
    report = {
        "source_url": args.source_url,
        "target": args.target,
        "content_hash": digest,
        "pages": extract_pages(args.pdf),
    }
    if not args.apply:
        print(json.dumps(report, ensure_ascii=True))
        return
    if not args.article_number or not args.valid_from:
        parser.error("--apply requires --article-number and --valid-from")
    if not re.fullmatch(r"[0-9]+[a-z]?", args.article_number):
        parser.error("--article-number must be a provision number")
    if not report["pages"]:
        raise ValueError("PDF has no pages")
    if any(page["review_required"] for page in report["pages"]):
        if not args.review:
            raise ValueError("OCR pages require review: " + ", ".join(
                str(page["page"]) for page in report["pages"] if page["review_required"]
            ))
        review = json.loads(args.review.read_text(encoding="utf-8"))
        if any(review.get(key) != report[key] for key in ("content_hash", "source_url", "target")):
            raise ValueError("Review does not match the source document")
        reviewed = {page["page"]: page for page in review.get("pages", [])}
        for page in report["pages"]:
            if page["review_required"]:
                checked = reviewed.get(page["page"], {})
                if (checked.get("reviewed") is not True
                        or not isinstance(checked.get("text"), str)
                        or not checked["text"].strip()):
                    raise ValueError(f"Page {page['page']} requires review")
                page["text"] = checked["text"]

    import psycopg

    from graph.build_graph import build_edges
    from ingest.load_all import VersionRecord, apply_to_db, normalize_text, sha256_text
    from ingest.registry import archive_original
    from store.embed_provisions import embed_missing
    from store.queries import database_conninfo

    text = normalize_text("\n".join(page["text"] for page in report["pages"]))
    if not text or "\ufffd" in text:
        raise ValueError("Extracted text is empty or contains unreadable characters")
    provision_id = f"{args.target}/sec-{args.article_number}"
    record = VersionRecord(args.target, provision_id, args.article_number, None,
                           f"{provision_id}/{args.valid_from.isoformat()}", text,
                           args.valid_from, None, None, False, sha256_text(text), args.source_url)
    _, destination = archive_original(original, args.archive_dir)
    method = "+".join(sorted({page["method"] for page in report["pages"]}))
    document_id = hashlib.sha256(f"{digest}\n{args.source_url}\n{method}".encode()).hexdigest()
    document = (document_id, digest, args.source_url, datetime.now(UTC), method, str(destination))
    database_url = database_conninfo()
    with psycopg.connect(database_url) as conn:
        apply_to_db([record], database_url, document=document, connection=conn)
        build_edges(database_url, apply=True, connection=conn)
        embed_missing(database_url, apply=True, connection=conn)
    print(json.dumps({"status": "published", "document_version_id": document_id}))


if __name__ == "__main__":
    main()
