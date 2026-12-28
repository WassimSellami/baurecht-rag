"""Exercise federal inventory and notice checks without invoking MCP."""

import io
import json
import os
import subprocess
import sys
import threading
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]


def test_federal_preview_reports_all_targets_and_gaps(tmp_path):
    # An empty registry represents unavailable sources, not an empty inventory.
    registry = tmp_path / "registry.json"
    registry.write_text('{"sources": []}', encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "ingest.federal", "--dry-run", "--registry", str(registry)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert len(output["targets"]) == 15
    assert all(item["status"] == "source_unconfigured" for item in output["targets"])


def test_preview_reports_annex_and_notice_without_writing(tmp_path):
    xml = b"""<dokumente>
      <norm><metadaten><jurabk>BGB</jurabk><standangabe><standkommentar>BGBl. 2025 I Nr. 99</standkommentar></standangabe></metadaten></norm>
      <norm><metadaten><jurabk>BGB</jurabk><enbez>\xc2\xa7 1</enbez></metadaten><textdaten><text><Content><P>(1) Fixture text.</P></Content></text></textdaten></norm>
      <norm><metadaten><jurabk>BGB</jurabk><enbez>Anlage 1</enbez></metadaten><textdaten><text><Content><P>Fixture annex.</P></Content></text></textdaten></norm>
    </dokumente>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("test.xml", xml)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(buf.getvalue())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/source.zip"
        config = {
            "sources": [
                {
                    "target": "de/bgb",
                    "url": url,
                    "source_abbreviation": "BGB",
                    "rights": {"acquire": True, "display": True},
                    "rights_basis": "fixture",
                    "extraction_method": "gesetze-im-internet-xml",
                },
                {
                    "target": "de/bgb",
                    "url": "https://www.gesetze-im-internet.de/aktuDienst-rss-feed.xml",
                    "rights": {"acquire": True, "display": True},
                    "rights_basis": "fixture",
                    "extraction_method": "federal-update-rss",
                },
            ]
        }
        registry = tmp_path / "sources.json"
        registry.write_text(json.dumps(config), encoding="utf-8")
        notices = tmp_path / "notices.xml"
        notices.write_text(
            "<rss><channel><item><title>BGBl. 2025 I Nr. 99</title><link>https://www.recht.bund.de/eli/bund/bgbl-1/2025/99</link></item></channel></rss>",
            encoding="utf-8",
        )
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "ingest.federal",
                "--dry-run",
                "--registry",
                str(registry),
                "--notice-feed",
                str(notices),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        item = next(t for t in json.loads(result.stdout)["targets"] if t["id"] == "de/bgb")
        assert item["status"] == "partial"
        assert item["sections"] == 1
        assert item["gaps"][0]["part"] == "Anlage 1"
        assert item["amendment_notices"] == ["BGBl. 2025 I Nr. 99"]
        assert item["matching_gazette_notices"] == [
            {
                "title": "BGBl. 2025 I Nr. 99",
                "url": "https://www.recht.bund.de/eli/bund/bgbl-1/2025/99",
            }
        ]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.mark.skipif(
    not os.environ.get("BAURECHT_COMPLETE_FEDERAL_DSN"),
    reason="requires an empty disposable PostgreSQL database",
)
def test_federal_section_import_builds_cross_topic_reference(tmp_path):
    dsn = os.environ["BAURECHT_COMPLETE_FEDERAL_DSN"]
    role = f"fed_writer_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(dsn) as conn:
        for path in ("store/schema.sql", "store/seed_places_and_laws.sql", "store/provenance.sql"):
            conn.execute((ROOT / path).read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO laws VALUES ('de/bnatschg', 'BNatSchG', 'Naturschutz', 'federal', 'Bund', 'de')"
        )
        conn.execute(
            "INSERT INTO provisions (id, law_id, article_number) VALUES ('de/bnatschg/sec-3', 'de/bnatschg', '3')"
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
    xml = b"""<dokumente>
      <norm><metadaten><jurabk>BGB</jurabk><langue>Testgesetz</langue><standangabe><standkommentar>BGBl. 2020 I Nr. 1</standkommentar></standangabe></metadaten></norm>
      <norm><metadaten><jurabk>BGB</jurabk><enbez>\xc2\xa7 1</enbez><titel>Testnorm</titel></metadaten><textdaten><text><Content><P>(1) Nach \xc2\xa7 3 BNatSchG gilt Naturschutz.</P><P>(2) Die Regel bleibt bestehen.</P></Content></text></textdaten></norm>
    </dokumente>"""

    def zipped(content):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("test.xml", content)
        return buffer.getvalue()

    state = {
        "document": zipped(xml),
        "feed": b"<rss><channel><item><title>BGBl. 2025 I Nr. 99</title><link>https://www.recht.bund.de/eli/bund/bgbl-1/2025/99</link></item></channel></rss>",
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(state["feed"] if self.path == "/notices" else state["document"])

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/source.zip"
        registry = tmp_path / "sources.json"
        notice_url = f"http://127.0.0.1:{server.server_port}/notices"
        registry.write_text(
            json.dumps(
                {
                    "sources": [
                        {
                            "target": "de/bgb",
                            "url": url,
                            "source_abbreviation": "BGB",
                            "rights": {"acquire": True, "retain": True, "display": True},
                            "rights_basis": "fixture",
                            "extraction_method": "gesetze-im-internet-xml",
                        },
                        {
                            "target": "de/bgb",
                            "url": notice_url,
                            "rights": {"acquire": True, "retain": True, "display": True},
                            "rights_basis": "fixture",
                            "extraction_method": "federal-update-rss",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        env = os.environ | {
            "DATABASE_URL": psycopg.conninfo.make_conninfo(dsn, user=role, password="test"),
            "HF_HUB_OFFLINE": "1",
            "OMP_NUM_THREADS": "2",
        }
        initial = [
            sys.executable,
            "-m",
            "ingest.federal",
            "--apply",
            "--target",
            "de/bgb",
            "--valid-from",
            "2020-01-01",
            "--registry",
            str(registry),
            "--archive-dir",
            str(tmp_path / "archive"),
        ]
        empty_cache = str(tmp_path / "empty-model-cache")
        no_model = env | {
            "HF_HOME": empty_cache,
            "HF_HUB_CACHE": empty_cache,
            "SENTENCE_TRANSFORMERS_HOME": empty_cache,
            "TRANSFORMERS_OFFLINE": "1",
        }
        failed = subprocess.run(
            initial, cwd=ROOT, env=no_model, capture_output=True, text=True, check=False
        )
        assert failed.returncode != 0
        with psycopg.connect(dsn) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM provision_versions WHERE provision_id='de/bgb/sec-1'"
                ).fetchone()[0]
                == 0
            )
            assert conn.execute("SELECT count(*) FROM document_versions").fetchone()[0] == 0
        result = subprocess.run(
            initial,
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        with psycopg.connect(dsn) as conn:
            assert (
                conn.execute(
                    "SELECT text FROM provision_versions WHERE provision_id='de/bgb/sec-1'"
                )
                .fetchone()[0]
                .endswith("Die Regel bleibt bestehen.")
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM provision_chunks WHERE chunk_label='Abs. 2'"
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT count(*) FROM graph_edges WHERE target_id='de/bnatschg/sec-3'"
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute("SELECT count(*) FROM provision_document_evidence").fetchone()[0] == 1
            )
        state["document"] = zipped(
            xml.replace(b"2020 I Nr. 1", b"2025 I Nr. 99").replace(
                b"Die Regel bleibt bestehen.", b"Die neue Regel gilt."
            )
        )
        notices = tmp_path / "notices.xml"
        notices.write_bytes(state["feed"])
        preview = subprocess.run(
            [
                sys.executable,
                "-m",
                "ingest.federal",
                "--dry-run",
                "--check-changes",
                "--notice-feed",
                str(notices),
                "--notice-url",
                notice_url,
                "--registry",
                str(registry),
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert preview.returncode == 0, preview.stderr
        candidate = next(
            item for item in json.loads(preview.stdout)["targets"] if item["id"] == "de/bgb"
        )
        assert candidate["change_status"] == "changed"
        assert candidate["matching_gazette_notices"][0]["title"] == "BGBl. 2025 I Nr. 99"
        changed = [
            sys.executable,
            "-m",
            "ingest.federal",
            "--apply",
            "--target",
            "de/bgb",
            "--valid-from",
            "2025-01-01",
            "--registry",
            str(registry),
            "--archive-dir",
            str(tmp_path / "archive"),
        ]
        rejected = subprocess.run(
            changed, cwd=ROOT, env=env, capture_output=True, text=True, check=False
        )
        assert rejected.returncode != 0
        with psycopg.connect(dsn) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM provision_versions WHERE provision_id='de/bgb/sec-1'"
                ).fetchone()[0]
                == 1
            )
        valid_feed = state["feed"]
        state["feed"] = valid_feed.replace(b"Nr. 99", b"Nr. 100")
        mismatched = subprocess.run(
            changed + ["--notice-url", notice_url],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert mismatched.returncode != 0
        assert "No gazette notice matches" in mismatched.stderr
        current_document = state["document"]
        state["document"] = zipped(
            xml.replace(b"Die Regel bleibt bestehen.", b"Die neue Regel gilt.")
        )
        state["feed"] = valid_feed.replace(b"2025 I Nr. 99", b"2020 I Nr. 1").replace(
            b"2025/99", b"2020/1"
        )
        stale_notice = subprocess.run(
            changed + ["--notice-url", notice_url],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert stale_notice.returncode != 0
        assert "New notice provenance needs review" in stale_notice.stderr
        state["document"] = current_document
        state["feed"] = valid_feed
        failed_update = subprocess.run(
            changed + ["--notice-url", notice_url],
            cwd=ROOT,
            env=no_model,
            capture_output=True,
            text=True,
            check=False,
        )
        assert failed_update.returncode != 0
        with psycopg.connect(dsn) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM provision_versions WHERE provision_id='de/bgb/sec-1'"
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute(
                    "SELECT valid_to FROM provision_versions WHERE provision_id='de/bgb/sec-1'"
                ).fetchone()[0]
                is None
            )
        updated = subprocess.run(
            changed + ["--notice-url", notice_url],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert updated.returncode == 0, updated.stderr
        with psycopg.connect(dsn) as conn:
            versions = conn.execute(
                "SELECT text, valid_from, valid_to FROM provision_versions WHERE provision_id='de/bgb/sec-1' ORDER BY valid_from"
            ).fetchall()
            assert len(versions) == 2
            assert str(versions[0][2]) == "2024-12-31"
            assert versions[1][0].endswith("Die neue Regel gilt.")
            assert (
                conn.execute(
                    "SELECT count(*) FROM provision_chunks WHERE text LIKE '%Die neue Regel gilt%'"
                ).fetchone()[0]
                == 1
            )
        unchanged = changed.copy()
        unchanged[unchanged.index("2025-01-01")] = "2026-01-01"
        result = subprocess.run(
            unchanged + ["--notice-url", notice_url],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        with psycopg.connect(dsn) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM provision_versions WHERE provision_id='de/bgb/sec-1'"
                ).fetchone()[0]
                == 2
            )
            conn.execute(
                "INSERT INTO provisions (id, law_id, article_number) VALUES ('de/bgb/sec-4', 'de/bgb', '4')"
            )
            conn.execute(
                "INSERT INTO provision_versions (version_id, provision_id, text, valid_from, effective_date_verified, content_hash, source_url) VALUES ('verified-fixture', 'de/bgb/sec-4', 'verified', '2020-01-01', true, 'hash', 'https://example.org')"
            )
        with (
            psycopg.connect(dsn) as conn,
            pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
        ):
            conn.execute(
                "UPDATE provision_versions SET valid_to='2024-12-31' WHERE version_id='verified-fixture'"
            )
        with (
            psycopg.connect(dsn) as conn,
            pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
        ):
            conn.execute(
                "UPDATE provision_versions SET text='mutated' WHERE provision_id='de/bgb/sec-1'"
            )
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
