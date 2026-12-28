"""Exercise the Bavarian source inventory through its operator command."""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_preview_reports_every_target_and_rights_without_writes(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "ingest.bavarian", "--dry-run"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    targets = json.loads(result.stdout)["targets"]
    assert len(targets) == 13
    assert all(item["source_url"] and item["rights"] == {} for item in targets)
    assert all(item["status"] == "rights_unknown" for item in targets)


def test_preview_fixture_reports_dated_provision_and_annex_gap(tmp_path):
    url = "https://example.org/baybo.html"
    fixture = tmp_path / "baybo.html"
    fixture.write_text(
        """<div id="doc-metadata"><b>BayBO</b> Text gilt ab: 01.05.2026 Gesamtvorschrift gilt bis: 31.12.2028</div>
      <div class="cont"><div class="paraheading"><div class="paranr">Art. 1</div>
      <div class="paratitel">Anwendungsbereich</div></div><div class="paratext">(1) Eine Regel.</div></div>
      <div class="cont"><h2>Anlage 1</h2><p>Technische Anlage.</p></div>""",
        encoding="utf-8",
    )
    registry = tmp_path / "sources.json"
    registry.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "by/baybo",
                        "url": url,
                        "source_abbreviation": "BayBO",
                        "rights": {"acquire": True, "retain": True, "display": True},
                        "rights_basis": "synthetic fixture",
                        "extraction_method": "bayern-recht-html",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ingest.bavarian",
            "--dry-run",
            "--target",
            "by/baybo",
            "--html",
            str(fixture),
            "--source-url",
            url,
            "--registry",
            str(registry),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    target = json.loads(result.stdout)["targets"][0]
    assert target["valid_from"] == "2026-05-01"
    assert target["valid_to"] == "2028-12-31"
    assert target["provisions"] == 1
    assert target["gaps"][0]["part"] == "Anlage 1"


def test_apply_rejects_unknown_rights_before_reading_fixture(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ingest.bavarian",
            "--apply",
            "--target",
            "by/baybo",
            "--html",
            str(tmp_path / "missing.html"),
            "--source-url",
            "https://www.gesetze-bayern.de/Content/Document/BayBO/true",
            "--archive-dir",
            str(tmp_path / "archive"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Unapproved source rights" in result.stderr
    assert not (tmp_path / "archive").exists()


def test_apply_withholds_unverified_dates_even_when_rights_are_approved(tmp_path):
    url = "https://example.org/feuv.html"
    registry = tmp_path / "sources.json"
    registry.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "by/feuv",
                        "url": url,
                        "source_abbreviation": "FeuV",
                        "rights": {"acquire": True, "retain": True, "display": True},
                        "rights_basis": "fixture",
                        "extraction_method": "bayern-recht-html",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ingest.bavarian",
            "--apply",
            "--target",
            "by/feuv",
            "--source-url",
            url,
            "--registry",
            str(registry),
            "--archive-dir",
            str(tmp_path / "archive"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "withheld until provision dates are verified" in result.stderr
    assert not (tmp_path / "archive").exists()


def test_preview_does_not_hide_unrecognized_provision_layout(tmp_path):
    url = "https://example.org/vstaettv.html"
    fixture = tmp_path / "source.html"
    fixture.write_text(
        """<div id="doc-metadata"><b>VStättV</b> Text gilt ab: 01.05.2026</div>
      <div class="cont"><div class="paraheading"><div class="paranr">§ 1</div>
      </div><div class="paratext">Eine Vorschrift.</div></div>
      <div class="cont"><div class="paratext">Eine weitere Vorschrift in unbekanntem Format.</div></div>""",
        encoding="utf-8",
    )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "by/vstaettv",
                        "url": url,
                        "source_abbreviation": "VStättV",
                        "rights": {"acquire": True, "retain": True, "display": True},
                        "rights_basis": "fixture",
                        "extraction_method": "bayern-recht-html",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ingest.bavarian",
            "--dry-run",
            "--target",
            "by/vstaettv",
            "--source-url",
            url,
            "--html",
            str(fixture),
            "--registry",
            str(registry),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    target = json.loads(result.stdout)["targets"][0]
    assert target["status"] == "partial"
    assert any(gap["reason"] == "unrecognized provision structure" for gap in target["gaps"])
