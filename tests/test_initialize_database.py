"""Exercise replacement only on a dedicated, disposable PostgreSQL cluster."""

import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

ADMIN = os.environ.get("BAURECHT_INIT_TEST_DSN")


class TargetValidationTests(unittest.TestCase):
    def test_connection_string_is_not_accepted_as_database_name(self):
        target = "dbname=other"
        dsn = make_conninfo(dbname=target)
        command = [
            sys.executable,
            "scripts/initialize_database.py",
            "--target",
            target,
            "--confirm",
            target,
            "--reader",
            "reader",
            "--writer",
            "writer",
            "--backup",
            "unused.dump",
            "--provision",
            "fixture",
            "--date",
            "2021-01-01",
        ]
        result = subprocess.run(
            command,
            env=os.environ | {"DATABASE_URL": dsn},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid target", result.stderr)


@unittest.skipUnless(ADMIN, "Set BAURECHT_INIT_TEST_DSN to a disposable PostgreSQL cluster")
class InitializationTests(unittest.TestCase):
    def test_backup_restore_and_initialize(self):
        suffix = uuid.uuid4().hex[:12]
        target, other, reader, writer = (
            f"test_{kind}_{suffix}" for kind in ("corpus", "other", "reader", "writer")
        )
        params = conninfo_to_dict(ADMIN)
        target_dsn = make_conninfo(**(params | {"dbname": target}))
        root = Path(__file__).resolve().parents[1]
        with psycopg.connect(ADMIN, autocommit=True) as admin:
            try:
                for database in (target, other):
                    admin.execute(sql.SQL("CREATE DATABASE {} ").format(sql.Identifier(database)))
                for role in (reader, writer):
                    admin.execute(
                        sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'test'").format(sql.Identifier(role))
                    )
                with psycopg.connect(target_dsn) as conn:
                    conn.execute((root / "store/schema.sql").read_text(encoding="utf-8"))
                    conn.execute(
                        (root / "store/seed_places_and_laws.sql").read_text(encoding="utf-8")
                    )
                    conn.execute(
                        "INSERT INTO provisions (id, law_id, article_number) VALUES ('fixture', 'by/baybo', '57')"
                    )
                    conn.execute(
                        "INSERT INTO provision_versions (version_id, provision_id, text, valid_from, content_hash, source_url) VALUES ('fixture-v1', 'fixture', 'dated wording', '2020-01-01', 'hash', 'https://example.org')"
                    )
                with tempfile.TemporaryDirectory() as directory:
                    backup = Path(directory) / "backup.dump"
                    command = [
                        sys.executable,
                        "scripts/initialize_database.py",
                        "--target",
                        target,
                        "--confirm",
                        target,
                        "--reader",
                        reader,
                        "--writer",
                        writer,
                        "--backup",
                        str(backup),
                        "--provision",
                        "fixture",
                        "--date",
                        "2021-01-01",
                    ]
                    env = os.environ | {"DATABASE_URL": target_dsn}
                    mismatch = subprocess.run(
                        command[:5] + ["wrong"] + command[6:],
                        cwd=root,
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(mismatch.returncode, 0)
                    backup.write_bytes(b"existing backup")
                    failed_backup = subprocess.run(
                        command, cwd=root, env=env, capture_output=True, text=True, check=False
                    )
                    self.assertNotEqual(failed_backup.returncode, 0)
                    self.assertEqual(backup.read_bytes(), b"existing backup")
                    backup.unlink()
                    failed = subprocess.run(
                        command[:-1] + ["not-a-date"],
                        cwd=root,
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(failed.returncode, 0)
                    with psycopg.connect(target_dsn) as conn:
                        self.assertEqual(
                            conn.execute("SELECT text FROM provision_versions").fetchone()[0],
                            "dated wording",
                        )
                    result = subprocess.run(
                        command, cwd=root, env=env, capture_output=True, text=True, check=False
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(backup.stat().st_size)
                    with psycopg.connect(target_dsn) as conn:
                        self.assertEqual(conn.execute("SELECT count(*) FROM laws").fetchone()[0], 5)
                        self.assertEqual(
                            conn.execute("SELECT count(*) FROM provision_versions").fetchone()[0], 0
                        )
                        self.assertTrue(
                            conn.execute(
                                "SELECT has_table_privilege(%s, 'laws', 'SELECT')", (reader,)
                            ).fetchone()[0]
                        )
                        self.assertFalse(
                            conn.execute(
                                "SELECT has_table_privilege(%s, 'laws', 'INSERT')", (reader,)
                            ).fetchone()[0]
                        )
                        self.assertTrue(
                            conn.execute(
                                "SELECT has_table_privilege(%s, 'laws', 'INSERT')", (writer,)
                            ).fetchone()[0]
                        )
                    reader_dsn = make_conninfo(target_dsn, user=reader, password="test")
                    with psycopg.connect(reader_dsn) as conn:
                        self.assertEqual(conn.execute("SELECT count(*) FROM laws").fetchone()[0], 5)
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                            conn.execute("DELETE FROM laws")
                    writer_dsn = make_conninfo(target_dsn, user=writer, password="test")
                    with psycopg.connect(writer_dsn) as conn:
                        conn.execute("UPDATE laws SET title = title WHERE id = 'by/baybo'")
                    self.assertIsNotNone(
                        admin.execute(
                            "SELECT 1 FROM pg_database WHERE datname = %s", (other,)
                        ).fetchone()
                    )
            finally:
                for database in (target, other):
                    admin.execute(
                        sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                            sql.Identifier(database)
                        )
                    )
                for role in (reader, writer):
                    admin.execute(sql.SQL("DROP ROLE IF EXISTS {} ").format(sql.Identifier(role)))
