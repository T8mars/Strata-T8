"""Offline restore receipts should not promise unavailable backups."""
import json
import unittest

from tools import portable_restore as restore
from tools import test_portable_restore_postrelease026 as fixture


class BackupAvailability(unittest.TestCase):
    setUp = fixture.PendingRestoreStages.setUp

    def listing(self):
        rows = restore.list_backups(self.root)['backups']
        self.assertEqual([row['id'] for row in rows], [self.identity])
        return rows[0]

    def test_alternate_receipt_path_is_listed_as_unavailable(self):
        receipt = self.root/'.portable-update/history'/(self.identity+'.json')
        data = json.loads(receipt.read_bytes())
        data['backup'] = str(self.backup.parent/'moved-backup')
        receipt.write_text(json.dumps(data), encoding='utf-8')
        self.assertFalse(self.listing()['available'])
        self.assertTrue(self.backup.is_dir())

    def test_backup_with_missing_manifest_is_not_offered(self):
        manifest = self.backup/'PACKAGE-MANIFEST.json'
        manifest.rename(manifest.with_suffix('.old'))
        self.assertFalse(self.listing()['available'])
        self.assertEqual((self.backup/'app.py').read_text(), 'previous')

    def test_matching_offline_backup_remains_available_and_verifiable(self):
        self.assertTrue(self.listing()['available'])
        receipt, directory, manifest = restore.read_receipt(self.root,self.identity)
        self.assertEqual(directory,self.backup)
        self.assertEqual(receipt['from_version'],manifest['version'])
