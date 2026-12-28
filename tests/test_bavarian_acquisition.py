"""Exercise the Bavarian source inventory through its operator command."""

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


@pytest.mark.skipif(
    not os.environ.get("BAURECHT_BAVARIAN_TEST_DSN"),
    reason="requires an empty disposable PostgreSQL database",
)
def test_apply_and_dated_mcp_retrieval(tmp_path, monkeypatch):
    dsn = os.environ["BAURECHT_BAVARIAN_TEST_DSN"]
    role = "bavarian_test_" + uuid.uuid4().hex[:12]
    with psycopg.connect(dsn) as conn:
        for path in ("store/schema.sql", "store/seed_places_and_laws.sql", "store/provenance.sql"):
            conn.execute((ROOT / path).read_text(encoding="utf-8"))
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
    url = "https://example.org/feuv.html"
    fixture = tmp_path / "feuv.html"
    fixture.write_text(
        """<div id="doc-metadata"><b>FeuV</b> Text gilt ab: 01.05.2026</div>
      <div class="cont"><div class="paraheading"><div class="paranr">§ 1</div>
      <div class="paratitel">Anwendung</div></div><div class="paratext">(1) Eine technische Regel.</div></div>""",
        encoding="utf-8",
    )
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
                        "rights_basis": "synthetic fixture",
                        "extraction_method": "bayern-recht-html",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    writer_dsn = psycopg.conninfo.make_conninfo(dsn, user=role, password="test")
    env = os.environ | {"DATABASE_URL": writer_dsn, "HF_HUB_OFFLINE": "1", "OMP_NUM_THREADS": "2"}
    cmd = [
        sys.executable,
        "-m",
        "ingest.bavarian",
        "--apply",
        "--target",
        "by/feuv",
        "--source-url",
        url,
        "--html",
        str(fixture),
        "--registry",
        str(registry),
        "--archive-dir",
        str(tmp_path / "archive"),
    ]
    result = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    monkeypatch.setenv("DATABASE_URL", writer_dsn)
    from mcp_server.server import get_norm

    assert get_norm("FeuV § 1", "2026-04-30")["version"] is None
    version = get_norm("FeuV § 1", "2026-05-01")["version"]
    assert version["text"] == "(1) Eine technische Regel."
    assert version["source_url"] == url
    assert version["effective_date_verified"] is False
    baybo_url = "https://example.org/baybo.html"
    fixture.write_text(
        """<div id="doc-metadata"><b>BayBO</b> Text gilt ab: 01.05.2026</div>
      <div class="cont"><div class="paraheading"><div class="paranr">Art. 1</div>
      <div class="paratitel">Anwendung</div></div><div class="paratext">(1) Eine Bauordnung.</div></div>""",
        encoding="utf-8",
    )
    registry.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "by/baybo",
                        "url": baybo_url,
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
    cmd[cmd.index("by/feuv")] = "by/baybo"
    cmd[cmd.index(url)] = baybo_url
    result = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert get_norm("BayBO Art. 1", "2026-04-30")["version"] is None
    assert get_norm("BayBO Art. 1", "2026-05-01")["version"]["source_url"] == baybo_url
