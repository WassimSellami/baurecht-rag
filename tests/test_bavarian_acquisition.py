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


def test_preview_checks_commencement_and_matching_promulgated_wording(tmp_path):
    consolidation = tmp_path / "law.html"
    promulgation = tmp_path / "promulgation.html"
    body = '<div class="cont"><div class="paraheading"><div class="paranr">Art. 1</div></div><div class="paratext">(1) Eine Regel.</div></div>'
    consolidation.write_text(
        '<meta charset="utf-8"><div id="doc-metadata"><b>BayBO</b> Text gilt ab: 01.05.2026</div>'
        + body,
        encoding="utf-8",
    )
    promulgation.write_text(
        '<meta charset="utf-8"><div id="doc-metadata"><b>BayBO</b></div>'
        + body
        + "<p>Dieses Gesetz tritt am 01.05.2026 in Kraft.</p>",
        encoding="utf-8",
    )
    rights = {"acquire": True, "retain": True, "display": True}
    url = "https://example.org/baybo.html"
    evidence_url = "https://example.org/baybo-promulgation.html"
    registry = tmp_path / "sources.json"
    registry.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "by/baybo",
                        "url": url,
                        "source_abbreviation": "BayBO",
                        "rights": rights,
                        "rights_basis": "fixture",
                        "extraction_method": "bayern-recht-html",
                    },
                    {
                        "target": "by/baybo",
                        "url": evidence_url,
                        "source_abbreviation": "BayBO",
                        "rights": rights,
                        "rights_basis": "fixture",
                        "extraction_method": "bavarian-promulgation-html",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    args = [
        sys.executable,
        "-m",
        "ingest.bavarian",
        "--dry-run",
        "--target",
        "by/baybo",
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
    ]
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    target = json.loads(result.stdout)["targets"][0]
    assert target["verified_provisions"] == ["Art. 1"]
    assert target["valid_from"] == "2026-05-01"
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8").replace("Dieses Gesetz", "Diese Verordnung"),
        encoding="utf-8",
    )
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "instrument type" in result.stderr
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8").replace("Diese Verordnung", "Dieses Gesetz"),
        encoding="utf-8",
    )
    consolidation.write_text(
        consolidation.read_text(encoding="utf-8") + "<p>Art. 1 gilt erst ab 01.06.2026.</p>",
        encoding="utf-8",
    )
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "unrecognized consolidation text" in result.stderr.lower()
    consolidation.write_text(
        consolidation.read_text(encoding="utf-8").replace(
            "<p>Art. 1 gilt erst ab 01.06.2026.</p>", ""
        ),
        encoding="utf-8",
    )
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8").replace(
            "<b>BayBO</b></div>", "<b>BayBO</b><p>Art. 1 gilt erst ab 01.06.2026.</p></div>"
        ),
        encoding="utf-8",
    )
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "metadata" in result.stderr.lower()
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8").replace(
            "<b>BayBO</b><p>Art. 1 gilt erst ab 01.06.2026.</p></div>", "<b>BayBO</b></div>"
        ),
        encoding="utf-8",
    )
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8").replace("Eine Regel.", "Eine andere Regel."),
        encoding="utf-8",
    )
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "wording" in result.stderr
    apply_args = ["--apply" if arg == "--dry-run" else arg for arg in args]
    apply_args += ["--archive-dir", str(tmp_path / "archive")]
    result = subprocess.run(apply_args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "wording" in result.stderr
    assert not (tmp_path / "archive").exists()
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8")
        .replace("Eine andere Regel.", "Eine Regel.")
        .replace("01.05.2026", "02.05.2026"),
        encoding="utf-8",
    )
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "commencement does not match" in result.stderr
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8").replace("02.05.2026", "01.05.2026")
        + '<div class="cont"><div class="paraheading"><div class="paranr">Art. 2</div></div><div class="paratext">Art. 1 gilt erst ab 01.06.2026.</div></div>',
        encoding="utf-8",
    )
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "wording" in result.stderr
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8").replace(
            '<div class="cont"><div class="paraheading"><div class="paranr">Art. 2</div></div><div class="paratext">Art. 1 gilt erst ab 01.06.2026.</div></div>',
            "",
        ),
        encoding="utf-8",
    )
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8").replace("02.05.2026", "01.05.2026")
        + "<p>Art. 1 gilt erst ab 01.06.2026.</p>",
        encoding="utf-8",
    )
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "ambiguous" in result.stderr
    consolidation.write_text(
        consolidation.read_text(encoding="utf-8").replace(
            "Eine Regel.", "Die Regel gilt erst ab 01.06.2026."
        ),
        encoding="utf-8",
    )
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8")
        .replace("Eine Regel.", "Die Regel gilt erst ab 01.06.2026.")
        .replace("<p>Art. 1 gilt erst ab 01.06.2026.</p>", ""),
        encoding="utf-8",
    )
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "ambiguous" in result.stderr
    consolidation.write_text(
        consolidation.read_text(encoding="utf-8").replace(
            "Die Regel gilt erst ab 01.06.2026.", "Eine Regel."
        ),
        encoding="utf-8",
    )
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8").replace(
            "Die Regel gilt erst ab 01.06.2026.", "Eine Regel."
        ),
        encoding="utf-8",
    )
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8")
        + "<p>Dieses Gesetz tritt am 31.12.2026 außer Kraft.</p>",
        encoding="utf-8",
    )
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "ambiguous" in result.stderr
    consolidation.write_text(
        consolidation.read_text(encoding="utf-8").replace("(1) Eine Regel.", ""), encoding="utf-8"
    )
    promulgation.write_text(
        promulgation.read_text(encoding="utf-8")
        .replace("(1) Eine Regel.", "")
        .replace("<p>Dieses Gesetz tritt am 31.12.2026 außer Kraft.</p>", ""),
        encoding="utf-8",
    )
    result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "missing provision text" in result.stderr.lower()


@pytest.mark.skipif(
    not os.environ.get("BAURECHT_BAVARIAN_TEST_DSN"),
    reason="requires an empty disposable PostgreSQL database",
)
def test_evidence_backed_fixtures_are_retrievable_by_date(tmp_path, monkeypatch):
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
    writer_dsn = psycopg.conninfo.make_conninfo(dsn, user=role, password="test")
    env = os.environ | {"DATABASE_URL": writer_dsn, "HF_HUB_OFFLINE": "1", "OMP_NUM_THREADS": "2"}
    monkeypatch.setenv("DATABASE_URL", writer_dsn)
    from mcp_server.server import get_norm

    rights = {"acquire": True, "retain": True, "display": True}
    for target, abbreviation, label, citation in (
        ("by/baybo", "BayBO", "Art. 1", "BayBO Art. 1"),
        ("by/feuv", "FeuV", "§ 1", "FeuV § 1"),
    ):
        url, evidence_url = (
            "https://example.org/" + abbreviation,
            "https://example.org/" + abbreviation + "-gazette",
        )
        body = f'<div class="cont"><div class="paraheading"><div class="paranr">{label}</div><div class="paratitel">Anwendung</div></div><div class="paratext">(1) Eine technische Regel.</div></div>'
        source = tmp_path / (abbreviation + ".html")
        evidence = tmp_path / (abbreviation + "-gazette.html")
        source.write_text(
            f'<meta charset="utf-8"><div id="doc-metadata"><b>{abbreviation}</b> Text gilt ab: 01.05.2026</div>'
            + body,
            encoding="utf-8",
        )
        kind = "Dieses Gesetz" if abbreviation == "BayBO" else "Diese Verordnung"
        evidence.write_text(
            f'<meta charset="utf-8"><div id="doc-metadata"><b>{abbreviation}</b></div>'
            + body
            + f"<p>{kind} tritt am 01.05.2026 in Kraft.</p>",
            encoding="utf-8",
        )
        registry = tmp_path / (abbreviation + ".json")
        registry.write_text(
            json.dumps(
                {
                    "sources": [
                        {
                            "target": target,
                            "url": u,
                            "source_abbreviation": abbreviation,
                            "rights": rights,
                            "rights_basis": "fixture",
                            "extraction_method": method,
                        }
                        for u, method in (
                            (url, "bayern-recht-html"),
                            (evidence_url, "bavarian-promulgation-html"),
                        )
                    ]
                }
            ),
            encoding="utf-8",
        )
        cmd = [
            sys.executable,
            "-m",
            "ingest.bavarian",
            "--apply",
            "--target",
            target,
            "--source-url",
            url,
            "--html",
            str(source),
            "--promulgation-url",
            evidence_url,
            "--promulgation-html",
            str(evidence),
            "--registry",
            str(registry),
            "--archive-dir",
            str(tmp_path / "archive"),
        ]
        for _ in range(2):
            result = subprocess.run(
                cmd, cwd=ROOT, env=env, capture_output=True, text=True, check=False
            )
            assert result.returncode == 0, result.stderr
            assert json.loads(result.stdout)["target"] == target
        assert get_norm(citation, "2026-04-30")["version"] is None
        version = get_norm(citation, "2026-05-01")["version"]
        assert version["text"] == "(1) Eine technische Regel."
        assert version["source_url"] == url
        assert version["effective_date_verified"] is True
        with psycopg.connect(dsn) as conn:
            sources = conn.execute(
                "SELECT d.source_url FROM provision_document_evidence e JOIN document_versions d ON d.id=e.document_version_id WHERE e.provision_version_id=%s",
                (version["version_id"],),
            ).fetchall()
            assert {row[0] for row in sources} == {url, evidence_url}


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
