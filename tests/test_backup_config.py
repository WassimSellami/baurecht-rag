"""Backup target selection must never escape its private root."""
import os
import runpy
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
