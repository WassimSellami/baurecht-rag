"""Backup target selection must never escape its private root."""
import os
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipIf(os.name == 'nt', 'backup scheduler runs on Linux')
class BackupConfigTests(unittest.TestCase):
    def load(self, name):
        with patch.dict(os.environ, {'BAURECHT_BACKUP_DB': name}):
            return runpy.run_path('scripts/backup_database.py')

    def test_database_backups_have_separate_paths(self):
        self.assertEqual(self.load('baurecht')['ROOT'], Path('/home/ubuntu/baurechtrag-backups'))
        self.assertEqual(self.load('baurecht_v2')['ROOT'], Path('/home/ubuntu/baurechtrag-backups/baurecht_v2'))
        with self.assertRaises(ValueError):
            self.load('../outside')

    def test_retention_and_failure_preserve_manual_backup(self):
        backup = self.load('baurecht_v2')
        main = backup['main']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            main.__globals__['ROOT'] = root
            main.__globals__['RESERVE'] = 0
            for i in range(1, 10):
                (root / f'daily-2000-01-{i:02}.dump').write_bytes(b'old')
            for i in range(1, 7):
                (root / f'weekly-2000-W{i:02}.dump').write_bytes(b'old')
            manual = root / 'manual.dump'
            manual.write_bytes(b'keep')

            def docker(args, **kwargs):
                if 'pg_dump' in args:
                    kwargs['stdout'].write(b'new')
                else:
                    self.assertEqual(kwargs['stdin'].read(), b'new')

            with patch('subprocess.run', side_effect=docker):
                main()
            self.assertEqual(len(list(root.glob('daily-*.dump'))), 7)
            self.assertEqual(len(list(root.glob('weekly-*.dump'))), 4)
            self.assertEqual(manual.read_bytes(), b'keep')
            before = {p.name: p.read_bytes() for p in root.glob('*.dump')}
            with (
                patch('subprocess.run', side_effect=subprocess.CalledProcessError(1, 'pg_dump')),
                self.assertRaises(subprocess.CalledProcessError),
            ):
                main()
            self.assertEqual({p.name: p.read_bytes() for p in root.glob('*.dump')}, before)
