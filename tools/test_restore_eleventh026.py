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

    def test_fourteenth_modified_backup_manifest_is_not_offered(self):
        path = self.backup/'PACKAGE-MANIFEST.json'
        path.write_bytes(path.read_bytes()+b'\n')
        self.assertFalse(self.listing()['available'])
        with self.assertRaisesRegex(ValueError,'manifest checksum'):
            restore.read_receipt(self.root,self.identity)

    def test_fourteenth_receipt_version_mismatch_is_not_offered(self):
        path = self.root/'.portable-update/history'/(self.identity+'.json')
        data = json.loads(path.read_bytes())
        data['from_version'] = '0.2.5-t8.1'
        path.write_text(json.dumps(data),encoding='utf8')
        self.assertFalse(self.listing()['available'])
        with self.assertRaisesRegex(ValueError,'version differs'):
            restore.read_receipt(self.root,self.identity)

    def test_fourteenth_missing_current_manifest_keeps_history_but_disables_restore(self):
        path = self.root/'PACKAGE-MANIFEST.json'
        path.rename(path.with_suffix('.saved'))
        self.assertFalse(self.listing()['available'])
        self.assertTrue(self.backup.is_dir())

    def test_fourteenth_unpacked_source_without_history_returns_an_empty_list(self):
        source_checkout = self.base/'source-without-package'
        source_checkout.mkdir()
        self.assertEqual(restore.list_backups(source_checkout),{'backups':[]})

    def test_fourteenth_good_backup_listing_checks_metadata_not_payload_contents(self):
        from unittest import mock
        with mock.patch('portable_update.validate_manifest',side_effect=AssertionError('payload check ran in the history list')):
            self.assertTrue(self.listing()['available'])
        self.assertEqual(restore.read_receipt(self.root,self.identity)[1],self.backup)
