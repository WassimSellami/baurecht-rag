#!/usr/bin/env python3
"""Back up, restore-test, and explicitly replace one selected corpus database."""

import argparse
import os
import re
import shutil
import subprocess
import uuid
from datetime import date
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("target", "confirm", "reader", "writer", "backup", "provision", "date"):
        parser.add_argument("--" + option, required=True)
    args = parser.parse_args()
    day = date.fromisoformat(args.date)
    params = conninfo_to_dict(os.environ["DATABASE_URL"])
    if params.get("dbname") != args.target or args.confirm != args.target:
        raise ValueError("DATABASE_URL, --target and --confirm must name the same database")
    if (
        not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", args.target)
        or args.target in ("postgres", "template0", "template1")
        or args.reader == args.writer
    ):
        raise ValueError("Invalid target or roles")
    root = Path(__file__).resolve().parents[1]
    admin_dsn = make_conninfo(**(params | {"dbname": "postgres"}))
    target_dsn = make_conninfo(**params)
    env = os.environ.copy()
    for option in psycopg.pq.Conninfo.get_defaults():
        key = option.keyword.decode()
        if option.envvar and key in params:
            env[option.envvar.decode()] = params[key]
    backup = Path(args.backup).resolve()
    drill = "baurecht_restore_" + uuid.uuid4().hex
    frozen = False
    replaced = False
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        if not admin.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()[0]:
            raise ValueError("A PostgreSQL superuser is required")
        for role in (args.reader, args.writer):
            valid = admin.execute(
                """SELECT rolcanlogin AND NOT (rolsuper OR rolcreatedb OR
                rolcreaterole OR rolreplication OR rolbypassrls) AND NOT EXISTS
                (SELECT 1 FROM pg_auth_members WHERE member = pg_roles.oid)
                FROM pg_roles WHERE rolname = %s""",
                (role,),
            ).fetchone()
            if not valid or not valid[0]:
                raise ValueError(f"Role must be an unprivileged login without memberships: {role}")
        original = admin.execute(
            "SELECT datconnlimit FROM pg_database WHERE datname = %s AND datallowconn",
            (args.target,),
        ).fetchone()
        if original is None:
            raise ValueError("Target database does not exist or is unavailable")
        try:
            admin.execute(
                sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 0").format(sql.Identifier(args.target))
            )
            frozen = True
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (args.target,),
            )
            query = """SELECT version_id, text, valid_from, valid_to, content_hash, source_url
                       FROM provision_versions WHERE provision_id = %s AND valid_from <= %s
                       AND (valid_to IS NULL OR valid_to >= %s)"""
            with psycopg.connect(target_dsn) as source:
                expected = source.execute(query, (args.provision, day, day)).fetchone()
                if expected is None:
                    raise ValueError("No dated result found for the requested provision")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            descriptor = os.open(backup, flags, 0o600)
            with os.fdopen(descriptor, "wb") as output:
                subprocess.run(
                    [
                        shutil.which("pg_dump") or "pg_dump",
                        "--format=custom",
                        "--dbname",
                        args.target,
                    ],
                    stdout=output,
                    env=env,
                    check=True,
                )
                output.flush()
                os.fsync(output.fileno())
            admin.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(drill))
            )
            try:
                drill_dsn = make_conninfo(**(params | {"dbname": drill}))
                subprocess.run(
                    [
                        shutil.which("pg_restore") or "pg_restore",
                        "--no-owner",
                        "--no-acl",
                        "--exit-on-error",
                        "--dbname",
                        drill,
                        str(backup),
                    ],
                    env=env,
                    check=True,
                )
                with psycopg.connect(drill_dsn) as restored:
                    actual = restored.execute(query, (args.provision, day, day)).fetchone()
                if actual != expected:
                    raise ValueError("Restore drill did not recover the expected dated result")
            finally:
                admin.execute(
                    sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(drill))
                )
            admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(args.target))
            )
            replaced = True
            admin.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE template0 CONNECTION LIMIT 0").format(
                    sql.Identifier(args.target)
                )
            )
            admin.execute(
                sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(
                    sql.Identifier(args.target)
                )
            )
            for role in (args.reader, args.writer):
                admin.execute(
                    sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                        sql.Identifier(args.target), sql.Identifier(role)
                    )
                )
            with psycopg.connect(target_dsn) as target:
                target.execute((root / "store/schema.sql").read_text(encoding="utf-8"))
                target.execute(
                    (root / "store/seed_places_and_laws.sql").read_text(encoding="utf-8")
                )
                target.execute((root / "store/provenance.sql").read_text(encoding="utf-8"))
                target.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
                for role in (args.reader, args.writer):
                    target.execute(
                        sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role))
                    )
                target.execute(
                    sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(
                        sql.Identifier(args.reader)
                    )
                )
                target.execute(
                    sql.SQL(
                        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}"
                    ).format(sql.Identifier(args.writer))
                )
                target.execute(
                    sql.SQL("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {}").format(
                        sql.Identifier(args.writer)
                    )
                )
            admin.execute(
                sql.SQL("ALTER DATABASE {} CONNECTION LIMIT {}").format(
                    sql.Identifier(args.target), sql.Literal(original[0])
                )
            )
            frozen = False
            print(f"Initialized {args.target}; verified backup: {backup}")
        finally:
            if frozen and not replaced:
                admin.execute(
                    sql.SQL("ALTER DATABASE {} CONNECTION LIMIT {}").format(
                        sql.Identifier(args.target), sql.Literal(original[0])
                    )
                )
            if replaced and frozen:
                print(f"Initialization failed; restore {backup} before reopening {args.target}.")


if __name__ == "__main__":
    main()
