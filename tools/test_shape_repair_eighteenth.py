"""Optional engine repair without downloads, real model files or GPU work."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest import mock

from tools import portable_shape_component as component
import portable_feed_catalog as catalog

PAYLOAD = b'known-good engine fixture'
BAD = b'damaged engine fixture'


class OptionalEngineRepair(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='strata optional engine ')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.store = self.base/'optional-engines'
        self.archive = self.base/'engine.tar.gz'
        self.item = {'name':'strata-engine-fixture.tar.gz','shape':'engine','backend':'cuda','variant':'cuda13','format':'tar.gz',
                     'url':'https://github.com/fixture/fixture/releases/download/test/engine.tar.gz'}
        self.package(PAYLOAD)
        self.active = component.location(self.store,self.item)
        self.active.mkdir(parents=True)
        (self.active/'strata.exe').write_bytes(BAD)
        (self.active/'notes.txt').write_text('keep the prior directory',encoding='utf8')
        verification = mock.patch.object(component,'verify',side_effect=self.verify)
        self.verification = verification.start()
        self.addCleanup(verification.stop)

    def package(self, content):
        with tarfile.open(self.archive,'w:gz') as dst:
            member=tarfile.TarInfo('strata.exe')
            member.size=len(content)
            dst.addfile(member,io.BytesIO(content))
        raw=self.archive.read_bytes()
        self.item.update(sha256=hashlib.sha256(raw).hexdigest(),size=len(raw),installed_bytes=len(content))

    @staticmethod
    def verify(folder,item,*,full):
        assert full
        payload=folder/'strata.exe'
        if not payload.is_file() or payload.read_bytes() != PAYLOAD:
            raise ValueError('Engine fixture failed installed integrity check')

    def backups(self):
        return list(self.store.glob('.damaged-*/engine'))

    def intact(self):
        self.assertEqual((self.active/'strata.exe').read_bytes(),BAD)
        self.assertEqual((self.active/'notes.txt').read_text(encoding='utf8'),'keep the prior directory')
        self.assertEqual(self.backups(),[])
        self.assertFalse(list(self.store.glob('.install-*')))

    def invoke(self,action):
        stream=io.StringIO()
        args=['component',action,'--store',str(self.store),'--shape','engine','--backend','cuda','--variant','cuda13']
        with mock.patch('sys.argv',args),mock.patch.object(catalog,'frozen',return_value={('engine','cuda','cuda13'):self.item}),contextlib.redirect_stdout(stream):
            component.main()
        return json.loads(stream.getvalue().splitlines()[-1])

    def test_eighteenth_local_archive_repairs_and_preserves_damaged_directory(self):
        self.assertEqual(component.install(self.store,self.item,self.archive),self.active)
        self.assertEqual((self.active/'strata.exe').read_bytes(),PAYLOAD)
        backups=self.backups()
        self.assertEqual(len(backups),1)
        self.assertEqual((backups[0]/'strata.exe').read_bytes(),BAD)
        self.assertEqual((backups[0]/'notes.txt').read_text(encoding='utf8'),'keep the prior directory')
        self.assertFalse(list(self.store.glob('.install-*')))

    def test_eighteenth_user_download_action_may_repair_using_the_pinned_archive(self):
        raw=self.archive.read_bytes()
        def supply(url,path,size,digest,**options):
            self.assertEqual((url,size,digest),(self.item['url'],len(raw),self.item['sha256']))
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(raw)
        with mock.patch('portable_download.download',side_effect=supply) as download:
            self.assertEqual(self.invoke('download')['directory'],str(self.active))
        download.assert_called_once()
        self.assertEqual((self.active/'strata.exe').read_bytes(),PAYLOAD)
        self.assertEqual(len(self.backups()),1)

    def test_eighteenth_healthy_engine_is_reused_without_the_archive(self):
        (self.active/'strata.exe').write_bytes(PAYLOAD)
        self.archive.unlink()
        self.assertEqual(component.install(self.store,self.item,self.archive),self.active)
        self.assertEqual(self.backups(),[])
        self.assertTrue((self.active/'notes.txt').is_file())

    def test_eighteenth_archive_hash_mismatch_does_not_move_the_old_install(self):
        raw=self.archive.read_bytes()
        self.archive.write_bytes(bytes((raw[0]^1,))+raw[1:])
        with self.assertRaisesRegex(ValueError,'archive does not match signed feed'):
            component.install(self.store,self.item,self.archive)
        self.intact()

    def test_eighteenth_staged_verifier_failure_never_replaces_existing_files(self):
        seen=[]
        def staged(folder,item,*,full):
            seen.append(folder.name)
            raise ValueError('reject staged engine' if folder.name=='engine' else 'reject old engine')
        self.verification.side_effect=staged
        with self.assertRaisesRegex(ValueError,'reject staged engine'):
            component.install(self.store,self.item,self.archive)
        self.assertEqual(seen,[self.active.name,'engine'])
        self.intact()

    def test_eighteenth_failed_new_directory_publication_rolls_the_old_one_back(self):
        rename=Path.rename
        def block_stage(path,target):
            if path.name=='engine' and path.parent.name.startswith('.install-'):
                raise PermissionError('fixtures block publication')
            return rename(path,target)
        with mock.patch.object(Path,'rename',block_stage):
            with self.assertRaisesRegex(PermissionError,'block publication'):
                component.install(self.store,self.item,self.archive)
        self.intact()

    def test_eighteenth_verify_is_read_only_and_still_rejects_the_bad_engine(self):
        with mock.patch('portable_download.download') as download:
            with self.assertRaisesRegex(ValueError,'failed installed integrity'):
                self.invoke('verify')
        download.assert_not_called()
        self.intact()

    def test_eighteenth_empty_existing_engine_directory_can_be_reinstalled(self):
        (self.active/'strata.exe').unlink()
        self.assertEqual(component.install(self.store,self.item,self.archive),self.active)
        self.assertEqual((self.active/'strata.exe').read_bytes(),PAYLOAD)
        self.assertEqual(len(self.backups()),1)
        self.assertTrue((self.backups()[0]/'notes.txt').is_file())

    def test_eighteenth_transient_read_lock_does_not_treat_the_engine_as_damaged(self):
        self.verification.side_effect=PermissionError('fixtures lock read')
        with mock.patch('portable_download.download') as download:
            with self.assertRaisesRegex(PermissionError,'lock read'):
                self.invoke('download')
        download.assert_not_called()
        self.intact()
