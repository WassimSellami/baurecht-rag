# Database backups

The VM runs `baurechtrag-backup.timer` daily at 03:15 UTC. The service logs failures and successes to `journalctl -u baurechtrag-backup.service`. It writes PostgreSQL custom-format dumps to `/home/ubuntu/baurechtrag-backups` (directory 0700, files 0600). It reads every archive before publishing it, retains seven daily and four weekly files, and refuses to proceed unless there is room for eleven copies plus a 1 GiB reserve. Existing manual dumps are outside this directory and are not managed by the retention job. No off-host copy is configured.

To restore into an **empty, isolated** PostgreSQL database with the pgvector extension available, use the PostgreSQL client corresponding to the server version:

```sh
pg_restore --no-owner --no-acl --exit-on-error -d "$ISOLATED_DATABASE_URL" /path/to/backup.dump
```

Check the target before running the command. The VM's 2026-12-23 dump was restored with this equivalent command inside a network-isolated temporary pgvector container; it contained 389 versions, 1,357 chunks, 1,357 embeddings and 1,048 graph edges. Archive readability checks do not replace periodic restore drills or off-host copies.

For a future database cutover, `BAURECHT_BACKUP_DB` selects the database to dump. Non-default databases use separate subdirectories, so their retention never deletes the original `baurecht` backups. The installed timer currently backs up only `baurecht`: before switching an application to another database, install the updated backup script, configure the service environment for the new name, run and restore-test a backup, and verify the timer. Changing the application connection alone does not change the backup target.
