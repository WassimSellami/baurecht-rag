"""Check the BauNVO operator workflow without invoking MCP."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/baunvo_synthetic.xml"


def command(mode, archive, registry, url="https://example.org/fixture.xml"):
    return [
        sys.executable,
        "-m",
        "ingest.update",
        mode,
        "--baunvo",
        "--xml",
        str(FIXTURE),
        "--source-url",
        url,
        "--valid-from",
        "2020-01-01",
        "--archive-dir",
        str(archive),
        "--registry",
        str(registry),
    ]


def fixture_registry(tmp_path):
    config = tmp_path / "sources.json"
    config.write_text(
        json.dumps(
            {
                "sources": [
                    {
                        "target": "de/baunvo",
                        "url": url,
                        "rights": {
                            "acquire": True,
                            "retain": True,
                            "display": True,
                            "external_processing": False,
                        },
                        "rights_basis": "synthetic test fixture",
                        "extraction_method": "gesetze-im-internet-xml",
                    }
                    for url in (
                        "https://example.org/fixture.xml",
                        "https://other.example/fixture.xml",
                    )
                ]
            }
        ),
        encoding="utf-8",
    )
    return config


def test_preview_does_not_create_archive(tmp_path):
    archive = tmp_path / "archive"
    result = subprocess.run(
        command("--dry-run", archive, fixture_registry(tmp_path)),
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "2" in result.stdout
    assert not archive.exists()


@pytest.mark.skipif(
    not os.environ.get("BAURECHT_FEDERAL_TEST_DSN"),
    reason="requires an empty disposable PostgreSQL database",
)
def test_apply_and_repeat_with_document_evidence(tmp_path):
    dsn = os.environ["BAURECHT_FEDERAL_TEST_DSN"]
    with psycopg.connect(dsn) as conn:
        conn.execute((ROOT / "store/schema.sql").read_text(encoding="utf-8"))
        conn.execute((ROOT / "store/seed_places_and_laws.sql").read_text(encoding="utf-8"))
        conn.execute((ROOT / "store/provenance.sql").read_text(encoding="utf-8"))
        conn.execute("CREATE ROLE federal_test_writer LOGIN PASSWORD 'test'")
        conn.execute("GRANT USAGE ON SCHEMA public TO federal_test_writer")
        conn.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO federal_test_writer"
        )
        conn.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO federal_test_writer")
    archive = tmp_path / "archive"
    registry = fixture_registry(tmp_path)
    env = os.environ | {
        "DATABASE_URL": psycopg.conninfo.make_conninfo(
            dsn, user="federal_test_writer", password="test"
        )
    }
    for mode in ("--dry-run", "--apply", "--apply"):
        result = subprocess.run(
            command(mode, archive, registry),
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        if mode == "--dry-run":
            with psycopg.connect(dsn) as conn:
                assert conn.execute("SELECT count(*) FROM provision_versions").fetchone()[0] == 0
            assert not archive.exists()
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM document_versions").fetchone()[0] == 1
        content_hash, source_url, retrieved_at, method, archive_path = conn.execute(
            "SELECT content_hash, source_url, retrieved_at, extraction_method, archive_path FROM document_versions"
        ).fetchone()
        assert content_hash == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
        assert source_url == "https://example.org/fixture.xml"
        assert retrieved_at is not None
        assert method == "gesetze-im-internet-xml"
        assert Path(archive_path).read_bytes() == FIXTURE.read_bytes()
        assert conn.execute("SELECT count(*) FROM provision_document_evidence").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM provision_versions").fetchone()[0] == 2
        assert (
            conn.execute("SELECT count(*) FROM graph_edges WHERE edge_type='refers_to'").fetchone()[
                0
            ]
            == 1
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM passage_embeddings WHERE model_id='BAAI/bge-m3'"
            ).fetchone()[0]
            == conn.execute("SELECT count(*) FROM provision_chunks").fetchone()[0]
            > 0
        )
        assert (
            conn.execute("SELECT text FROM provision_versions WHERE provision_id='de/baunvo/sec-1'")
            .fetchone()[0]
            .endswith("Zulässig sind Testgebäude.")
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM provision_chunks WHERE chunk_label='Abs. 2'"
            ).fetchone()[0]
            == 1
        )
    assert len(list(archive.iterdir())) == 1
    result = subprocess.run(
        command("--apply", archive, registry, "https://other.example/fixture.xml"),
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM document_versions").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM provision_document_evidence").fetchone()[0] == 4
        assert conn.execute("SELECT count(*) FROM provision_versions").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM source_observations").fetchone()[0] == 3
    assert len(list(archive.iterdir())) == 1
