"""Operator-facing checks for the curated source registry."""

import json
import os
import subprocess
import sys
import threading
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg import sql

from ingest import registry

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/baunvo_synthetic.xml"


def test_source_download_retries_transient_connection_failure(monkeypatch):
    attempts, delays = [], []

    class Response:
        def raise_for_status(self):
            pass

        def iter_bytes(self):
            yield b"document"

    @contextmanager
    def stream(method, url, **kwargs):
        attempts.append((method, url))
        if len(attempts) == 1:
            raise httpx.ConnectError("temporary failure", request=httpx.Request(method, url))
        yield Response()

    monkeypatch.setattr(registry.httpx, "stream", stream)
    monkeypatch.setattr(registry.time, "sleep", delays.append)

    assert registry.fetch_original("https://example.org/source.pdf") == b"document"
    assert len(attempts) == 2
    assert delays == [0.25]


def run_registry(*args, env=None):
    return subprocess.run(
        [sys.executable, "-m", "ingest.registry", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_preview_lists_all_curated_targets_without_creating_data(tmp_path):
    result = run_registry("--dry-run", "--archive-dir", str(tmp_path / "archive"))
    assert result.returncode == 0, result.stderr
    preview = json.loads(result.stdout)
    assert [
        sum(t["jurisdiction"] == name for t in preview["targets"])
        for name in ("federal", "bavarian", "passau")
    ] == [15, 13, 11]
    assert all(t["boundary"] and t["status"] for t in preview["targets"])
    assert any(t["status"] == "unconfigured" for t in preview["targets"])
    assert not (tmp_path / "archive").exists()


@pytest.mark.parametrize("rights", [{}, {"acquire": True, "retain": True, "display": False}])
def test_unknown_rights_block_import_before_archive_or_database(tmp_path, rights):
    config = tmp_path / "sources.json"
    config.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "de/baunvo",
                        "url": "https://example.org/fixture.xml",
                        "rights": rights,
                        "rights_basis": "fixture permissions",
                        "extraction_method": "fixture",
                    }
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
            "ingest.update",
            "--apply",
            "--baunvo",
            "--xml",
            str(FIXTURE),
            "--source-url",
            "https://example.org/fixture.xml",
            "--valid-from",
            "2020-01-01",
            "--registry",
            str(config),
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


def test_external_citation_cannot_enroll_an_unselected_target(tmp_path):
    config = tmp_path / "sources.json"
    config.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "de/not-selected",
                        "url": "https://example.org/cited.xml",
                        "rights": {},
                        "rights_basis": "",
                        "extraction_method": "fixture",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = run_registry("--dry-run", "--registry", str(config))
    assert result.returncode != 0
    assert "Unknown target" in result.stderr


@pytest.mark.skipif(
    not os.environ.get("BAURECHT_REGISTRY_TEST_DSN"),
    reason="requires an empty disposable PostgreSQL database",
)
def test_registered_sources_detect_changes_and_reuse_originals(tmp_path):
    dsn = os.environ["BAURECHT_REGISTRY_TEST_DSN"]
    writer = f"registry_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(dsn) as conn:
        for path in ("store/schema.sql", "store/seed_places_and_laws.sql", "store/provenance.sql"):
            conn.execute((ROOT / path).read_text(encoding="utf-8"))
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'test'").format(sql.Identifier(writer)))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(writer)))
        conn.execute(
            sql.SQL(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}"
            ).format(sql.Identifier(writer))
        )
        conn.execute(
            sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(
                sql.Identifier(writer)
            )
        )
    contents = {"/a": b"same bytes", "/b": b"same bytes", "/unknown": b"private"}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(contents[self.path])

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        rights = {"acquire": True, "retain": True, "display": True, "external_processing": False}
        sources = [
            {
                "target": "de/baunvo",
                "url": base + suffix,
                "rights": rights,
                "rights_basis": "fixture",
                "extraction_method": "fixture",
            }
            for suffix in ("/a", "/b")
        ]
        sources.append(
            {
                "target": "de/bgb",
                "url": base + "/unknown",
                "rights": {},
                "rights_basis": "",
                "extraction_method": "fixture",
            }
        )
        config = tmp_path / "sources.json"
        config.write_text(json.dumps({"sources": sources}), encoding="utf-8")
        archive = tmp_path / "originals"
        common = ("--check", "--registry", str(config), "--archive-dir", str(archive))
        env = os.environ | {
            "DATABASE_URL": psycopg.conninfo.make_conninfo(dsn, user=writer, password="test")
        }
        result = run_registry("--dry-run", *common, env=env)
        assert result.returncode == 0, result.stderr
        assert [x["state"] for x in json.loads(result.stdout)["checks"]] == [
            "new",
            "new",
            "rights_unknown",
        ]
        assert not archive.exists()
        assert "/unknown" not in requests
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT count(*) FROM source_observations").fetchone()[0] == 0
            assert conn.execute("SELECT count(*) FROM document_versions").fetchone()[0] == 0
        for expected in (
            ("new", "new", "rights_unknown"),
            ("unchanged", "unchanged", "rights_unknown"),
        ):
            result = run_registry("--apply", *common, env=env)
            assert result.returncode == 0, result.stderr
            assert tuple(x["state"] for x in json.loads(result.stdout)["checks"]) == expected
        assert len(list(archive.iterdir())) == 1
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT count(*) FROM document_versions").fetchone()[0] == 2
            assert (
                conn.execute(
                    "SELECT count(DISTINCT content_hash) FROM document_versions"
                ).fetchone()[0]
                == 1
            )
        contents["/a"] = b"changed document"
        result = run_registry("--apply", *common, env=env)
        assert result.returncode == 0, result.stderr
        assert [x["state"] for x in json.loads(result.stdout)["checks"]] == [
            "changed",
            "unchanged",
            "rights_unknown",
        ]
        assert len(list(archive.iterdir())) == 2
        with psycopg.connect(dsn) as conn:
            assert conn.execute("SELECT count(*) FROM document_versions").fetchone()[0] == 3
        contents["/a"] = b"same bytes"
        result = run_registry("--apply", *common, env=env)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["checks"][0]["state"] == "changed"
        assert len(list(archive.iterdir())) == 2
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
