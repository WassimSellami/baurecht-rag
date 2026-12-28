import hashlib
import io
import json
import subprocess
import sys

import pytest
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from ingest import ocr
from ingest.ocr import extract_pages


def test_native_pdf_uses_original_text_without_ocr(tmp_path):
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})
    })
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 100 Td (Paragraph 5 gilt.) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    path = tmp_path / "native.pdf"
    writer.write(path)

    pages = extract_pages(path)
    assert len(pages) == 1
    assert "Paragraph 5 gilt." in pages[0]["text"]
    assert pages[0]["method"] == "pdf-text"
    assert pages[0]["review_required"] is False


def test_image_page_with_text_overlay_requires_ocr_and_review(tmp_path, monkeypatch):
    image = Image.new("RGB", (40, 40), "white")
    image_pdf = io.BytesIO()
    image.save(image_pdf, format="PDF")
    writer = PdfWriter()
    writer.append(image_pdf)
    page = writer.pages[0]
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                             NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page["/Resources"][NameObject("/Font")] = DictionaryObject({
        NameObject("/F1"): writer._add_object(font)
    })
    overlay = DecodedStreamObject()
    overlay.set_data(b"BT /F1 8 Tf 1 1 Td (Page 1) Tj ET")
    original = page["/Contents"]
    from pypdf.generic import ArrayObject
    page[NameObject("/Contents")] = ArrayObject([original, writer._add_object(overlay)])
    path = tmp_path / "scan-with-overlay.pdf"
    writer.write(path)

    def run(command, **kwargs):
        output = b"Paragraph 5: 100 Euro" if command[0] == "tesseract" else b""
        return subprocess.CompletedProcess(command, 0, stdout=output, stderr=b"")

    monkeypatch.setattr(subprocess, "run", run)
    pages = extract_pages(path)
    assert pages[0]["text"] == "Paragraph 5: 100 Euro"
    assert pages[0]["method"] == "tesseract-deu"
    assert pages[0]["review_required"] is True


@pytest.mark.parametrize("text", ["Datum: ??.01.2020", "§ ?", "Gebühr: ? Euro"])
def test_unreadable_ocr_page_blocks_publication(tmp_path, monkeypatch, text):
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"synthetic original")
    url = "https://example.org/scan.pdf"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"sources": [{
        "target": "de/baunvo", "url": url, "extraction_method": "pdf",
        "rights": {"acquire": True, "retain": True, "display": True},
        "rights_basis": "synthetic fixture",
    }]}), encoding="utf-8")
    review = tmp_path / "review.json"
    review.write_text(json.dumps({
        "target": "de/baunvo", "source_url": url,
        "content_hash": hashlib.sha256(pdf.read_bytes()).hexdigest(),
        "pages": [{"page": 1, "text": text, "reviewed": False}],
    }), encoding="utf-8")
    monkeypatch.setattr(ocr, "extract_pages", lambda path: [
        {"page": 1, "text": text, "method": "tesseract-deu", "review_required": True}
    ])
    monkeypatch.setattr(sys, "argv", [
        "ocr", str(pdf), "--target", "de/baunvo", "--source-url", url,
        "--registry", str(registry), "--apply", "--article-number", "1",
        "--valid-from", "2020-01-01", "--review", str(review),
        "--archive-dir", str(tmp_path / "archive"),
    ])
    with pytest.raises(ValueError, match="Page 1 requires review"):
        ocr.main()
    assert not (tmp_path / "archive").exists()
