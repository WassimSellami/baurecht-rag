# Database backups

## Explicit corpus replacement

Replacement is a separate, destructive maintenance operation; routine ingestion never calls it.
Schedule downtime and stop the app, ingestion, backup jobs and all other database clients,
including superusers. PostgreSQL's connection limit does not block superusers. Keep an
independent backup and verify that the server, port and database are the intended target.
The operator needs a PostgreSQL superuser, Python dependencies, and `pg_dump` and
`pg_restore` from PostgreSQL 16 on PATH. Create separate unprivileged login roles for the
reader and writer first; configure their passwords securely outside the command line.

Set `DATABASE_URL` to the exact database to replace. Pick a provision ID and date that
already return a known result, and a new backup file on a secure, durable filesystem. For
target names, use lowercase ASCII letters, digits and underscores, beginning with a letter
(at most 63 characters). For example, after setting the environment variable:

```sh
python scripts/initialize_database.py --target baurecht --confirm baurecht \
  --reader corpus_reader --writer corpus_writer --backup /secure/corpus-before.dump \
  --provision by/baybo/art-57 --date 2025-02-01
```

The command blocks ordinary new connections, disconnects existing sessions, dumps the
selected database and restores the entire dump into a temporary database on the same server.
It compares the dated result before replacing the target under the same name. The new
database receives the schema, extensions, seeds, and reader/writer grants. It is empty of
provision versions; ingest and index the corpus before returning the app to service. The
backup file is created exclusively and never overwrites an existing file. If the operation
fails before replacement, the old database remains and its original connection limit is
restored. A failed dump can leave an incomplete file; do not use it as a backup.

If initialization fails after replacement starts, keep clients stopped. Recreate an empty
target under its original name and restore the verified dump using `pg_restore --exit-on-error`
with a PostgreSQL 16 client. Restore ownership and grants as appropriate for the environment,
verify a known dated result and the app's read-only access, then resume service. The command
does not restore PostgreSQL cluster-wide roles or make off-host copies; back these up
separately. On Windows, restrict backup-directory access with filesystem ACLs.

The VM runs `baurechtrag-backup.timer` daily at 03:15 UTC. The service logs failures and successes to `journalctl -u baurechtrag-backup.service`. It writes PostgreSQL custom-format dumps to `/home/ubuntu/baurechtrag-backups` (directory 0700, files 0600). It reads every archive before publishing it, retains seven daily and four weekly files, and refuses to proceed unless there is room for eleven copies plus a 1 GiB reserve. Existing manual dumps are outside this directory and are not managed by the retention job. No off-host copy is configured.

To restore into an **empty, isolated** PostgreSQL database with the pgvector extension available, use the PostgreSQL client corresponding to the server version:

```sh
pg_restore --no-owner --no-acl --exit-on-error -d "$ISOLATED_DATABASE_URL" /path/to/backup.dump
```

Check the target before running the command. The VM's 2026-12-23 dump was restored with this equivalent command inside a network-isolated temporary pgvector container; it contained 389 versions, 1,357 chunks, 1,357 embeddings and 1,048 graph edges. Archive readability checks do not replace periodic restore drills or off-host copies.

For a future database cutover, `BAURECHT_BACKUP_DB` selects the database to dump. Non-default databases use separate subdirectories, so their retention never deletes the original `baurecht` backups. The installed timer currently backs up only `baurecht`: before switching an application to another database, install the updated backup script, configure the service environment for the new name, run and restore-test a backup, and verify the timer. Changing the application connection alone does not change the backup target.
