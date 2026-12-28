#!/usr/bin/env python3
"""Back up the production database locally; run as the VM's ubuntu user."""
import datetime as dt
import fcntl
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

DATABASE = os.environ.get('BAURECHT_BACKUP_DB', 'baurecht')
if not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', DATABASE):
    raise ValueError('Invalid backup database name')
BASE_ROOT = Path('/home/ubuntu/baurechtrag-backups')
ROOT = BASE_ROOT if DATABASE == 'baurecht' else BASE_ROOT / DATABASE
CONTAINER = 'baurechtrag-db-1'
RESERVE = 1024**3


def main():
    os.umask(0o077)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    ROOT.chmod(0o700)
    with (ROOT / '.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if shutil.disk_usage(ROOT).free < RESERVE:
            raise RuntimeError('Less than 1 GiB free; backup not attempted')
        fd, tmp_name = tempfile.mkstemp(prefix='.pending-', dir=ROOT)
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, 'wb') as out:
                subprocess.run(['docker', 'exec', CONTAINER, 'pg_dump', '-U', 'baurecht',
                                '-Fc', '-Z', '6', DATABASE], stdout=out, check=True)
                out.flush()
                os.fsync(out.fileno())
            if not tmp.stat().st_size:
                raise RuntimeError('Empty backup')
            # Decode every archive member, rather than only listing the table of contents.
            with tmp.open('rb') as source, open(os.devnull, 'wb') as sink:
                subprocess.run(['docker', 'exec', '-i', CONTAINER, 'pg_restore', '-f', '-'],
                               stdin=source, stdout=sink, check=True)
            if shutil.disk_usage(ROOT).free < RESERVE + 11 * tmp.stat().st_size:
                raise RuntimeError('Insufficient space for 11 backups plus 1 GiB reserve')
            now = dt.datetime.now(dt.UTC)
            daily = ROOT / f'daily-{now:%Y-%m-%d}.dump'
            os.replace(tmp, daily)
            weekly = ROOT / f'weekly-{now:%G-W%V}.dump'
            if not weekly.exists():
                # Atomic publication avoids retaining a partial weekly copy after interruption.
                shutil.copyfile(daily, tmp)
                tmp.chmod(0o600)
                os.replace(tmp, weekly)
            for pattern, keep in [('daily-????-??-??.dump', 7), ('weekly-????-W??.dump', 4)]:
                for old in sorted(ROOT.glob(pattern), reverse=True)[keep:]:
                    old.unlink()
            print(f'Backup verified: {daily}, {daily.stat().st_size} bytes', flush=True)
        finally:
            tmp.unlink(missing_ok=True)


if __name__ == '__main__':
    main()
