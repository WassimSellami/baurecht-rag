import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]


def test_preview_verifies_passau_statute_against_official_publication(tmp_path):
    consolidation = tmp_path / "statute.html"
    promulgation = tmp_path / "amtsblatt.html"
    body = '<div class="cont"><div class="paraheading"><div class="paranr">\u00a7 1</div></div><div class="paratext">Notwendige Stellpl\u00e4tze sind nachzuweisen.</div></div>'
    consolidation.write_text(
        '<div id="doc-metadata"><b>StplS</b> Text gilt ab: 01.05.2026</div>' + body,
        encoding="utf-8",
    )
    promulgation.write_text(
        '<div id="doc-metadata"><b>StplS</b></div>'
        + body
        + "<p>Diese Satzung tritt am 01.05.2026 in Kraft.</p>",
        encoding="utf-8",
    )
    url = "https://example.org/stpls.html"
    evidence_url = "https://example.org/amtsblatt.html"
    rights = {"acquire": True, "retain": True, "display": True}
    registry = tmp_path / "sources.json"
    registry.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "by-passau/stpls",
                        "url": url,
                        "source_abbreviation": "StplS",
                        "rights": rights,
                        "rights_basis": "fixture",
                        "extraction_method": "passau-statute-html",
                    },
                    {
                        "target": "by-passau/stpls",
                        "url": evidence_url,
                        "source_abbreviation": "StplS",
                        "rights": rights,
                        "rights_basis": "fixture",
                        "extraction_method": "passau-amtsblatt-html",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ingest.passau",
            "--dry-run",
            "--target",
            "by-passau/stpls",
            "--source-url",
            url,
            "--html",
            str(consolidation),
            "--promulgation-url",
            evidence_url,
            "--promulgation-html",
            str(promulgation),
            "--registry",
            str(registry),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    target = next(item for item in report["targets"] if item["id"] == "by-passau/stpls")
    assert target["status"] == "verified"
    assert target["valid_from"] == "2026-05-01"
    assert target["verified_provisions"] == ["\u00a7 1"]
    all_targets = subprocess.run(
        [sys.executable, "-m", "ingest.passau", "--dry-run", "--registry", str(registry)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert all_targets.returncode == 0, all_targets.stderr
    assert len(json.loads(all_targets.stdout)["targets"]) == 11

    promulgation.write_text(
        promulgation.read_text(encoding="utf-8").replace("01.05.2026", "02.05.2026"),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ingest.passau",
            "--dry-run",
            "--target",
            "by-passau/stpls",
            "--source-url",
            url,
            "--html",
            str(consolidation),
            "--promulgation-url",
            evidence_url,
            "--promulgation-html",
            str(promulgation),
            "--registry",
            str(registry),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "does not match" in result.stderr


def test_preview_reports_passau_source_and_rights_gaps(tmp_path):
    registry = tmp_path / "sources.json"
    registry.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "by-passau/stpls",
                        "url": "https://example.org/stpls",
                        "source_abbreviation": "StplS",
                        "rights": {},
                        "rights_basis": "",
                        "extraction_method": "passau-statute-html",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-m", "ingest.passau", "--dry-run", "--registry", str(registry)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    targets = json.loads(result.stdout)["targets"]
    assert len(targets) == 11
    parking = next(item for item in targets if item["id"] == "by-passau/stpls")
    assert parking["status"] == "rights_unknown"
    assert "rights need review" in parking["review_reason"]
    assert all(
        item["status"] == "source_unconfigured"
        for item in targets
        if item["id"] != "by-passau/stpls"
    )


def test_apply_rejects_catalogue_only_source_before_archiving(tmp_path):
    registry = tmp_path / "sources.json"
    url, evidence_url = "https://example.org/stpls", "https://example.org/amtsblatt"
    registry.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "by-passau/stpls",
                        "url": source_url,
                        "source_abbreviation": "StplS",
                        "rights": {},
                        "rights_basis": "",
                        "extraction_method": method,
                    }
                    for source_url, method in (
                        (url, "passau-statute-html"),
                        (evidence_url, "passau-amtsblatt-html"),
                    )
                ]
            }
        ),
        encoding="utf-8",
    )
    archive = tmp_path / "archive"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ingest.passau",
            "--apply",
            "--target",
            "by-passau/stpls",
            "--source-url",
            url,
            "--html",
            str(tmp_path / "missing.html"),
            "--promulgation-url",
            evidence_url,
            "--promulgation-html",
            str(tmp_path / "missing-amtsblatt.html"),
            "--registry",
            str(registry),
            "--archive-dir",
            str(archive),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Unapproved source rights" in result.stderr
    assert not archive.exists()


@pytest.mark.skipif(
    not os.environ.get("BAURECHT_PASSAU_TEST_DSN"),
    reason="requires an empty disposable PostgreSQL database",
)
def test_verified_statute_is_retrievable_only_in_its_municipality(tmp_path, monkeypatch):
    dsn = os.environ["BAURECHT_PASSAU_TEST_DSN"]
    role = "passau_test_" + uuid.uuid4().hex[:12]
    with psycopg.connect(dsn) as conn:
        for path in ("store/schema.sql", "store/seed_places_and_laws.sql", "store/provenance.sql"):
            conn.execute((ROOT / path).read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO places (id, name, level, parent_id) VALUES ('de-by-other', 'Other municipality', 'municipal', 'de-by')"
        )
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'test'").format(sql.Identifier(role)))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))
        conn.execute(
            sql.SQL(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}"
            ).format(sql.Identifier(role))
        )
        conn.execute(
            sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(
                sql.Identifier(role)
            )
        )
    writer_dsn = psycopg.conninfo.make_conninfo(dsn, user=role, password="test")
    monkeypatch.setenv("DATABASE_URL", writer_dsn)
    body = '<div class="cont"><div class="paraheading"><div class="paranr">\u00a7 1</div></div><div class="paratext">Besondere Stellplätze sind für den Neubau erforderlich.</div></div>'
    consolidation = tmp_path / "statute.html"
    promulgation = tmp_path / "amtsblatt.html"
    consolidation.write_text(
        '<div id="doc-metadata"><b>StplS</b> Text gilt ab: 01.05.2026</div>' + body,
        encoding="utf-8",
    )
    promulgation.write_text(
        '<div id="doc-metadata"><b>StplS</b></div>'
        + body
        + "<p>Diese Satzung tritt am 01.05.2026 in Kraft.</p>",
        encoding="utf-8",
    )
    url, evidence_url = "https://example.org/stpls", "https://example.org/amtsblatt"
    registry = tmp_path / "sources.json"
    registry.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "by-passau/stpls",
                        "url": source_url,
                        "source_abbreviation": "StplS",
                        "rights": {"acquire": True, "retain": True, "display": True},
                        "rights_basis": "fixture",
                        "extraction_method": method,
                    }
                    for source_url, method in (
                        (url, "passau-statute-html"),
                        (evidence_url, "passau-amtsblatt-html"),
                    )
                ]
            }
        ),
        encoding="utf-8",
    )
    env = os.environ | {"DATABASE_URL": writer_dsn, "HF_HUB_OFFLINE": "1", "OMP_NUM_THREADS": "2"}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ingest.passau",
            "--apply",
            "--target",
            "by-passau/stpls",
            "--source-url",
            url,
            "--html",
            str(consolidation),
            "--promulgation-url",
            evidence_url,
            "--promulgation-html",
            str(promulgation),
            "--registry",
            str(registry),
            "--archive-dir",
            str(tmp_path / "archive"),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    from store.queries import search_law

    assert search_law("Besondere Stellplätze", "2026-05-01", "de-by-passau")
    assert not search_law("Besondere Stellplätze", "2026-05-01", "de-by-other")
    with psycopg.connect(dsn) as conn:
        evidence = conn.execute(
            """SELECT d.source_url FROM provision_document_evidence e
            JOIN document_versions d ON d.id = e.document_version_id
            WHERE e.provision_version_id = 'by-passau/stpls/sec-1/2026-05-01'"""
        ).fetchall()
    assert {row[0] for row in evidence} == {url, evidence_url}
