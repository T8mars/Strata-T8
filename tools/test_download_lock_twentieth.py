"""Local fixtures for competing resumable downloads and optional receipts."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from tools import portable_download as dl

DATA = b'normal fixture bytes'
DIGEST = hashlib.sha256(DATA).hexdigest()
URL = 'https://fixture.invalid/download'


class DownloadRecovery(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory(prefix='strata downloader contention ')
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()
        self.target=self.root/'model.gguf'
        self.partial=self.file('.part')
        self.state=self.file('.ranges.json')
        self.stamp=self.file('.verified.json')

    def file(self,suffix):
        return self.target.with_name(self.target.name+suffix)

    def request(self,req,**kw):
        self.assertEqual(req.get_header('Range'),f'bytes=0-{len(DATA)-1}')
        response=io.BytesIO(DATA)
        response.status=206
        response.headers={'Content-Range':f'bytes 0-{len(DATA)-1}/{len(DATA)}'}
        return response

    def download(self,target=None):
        dl.download(URL,self.target if target is None else target,len(DATA),DIGEST,workers=1,chunk_mib=1)

    @contextmanager
    def occupied(self):
        with self.file('.download.lock').open('a+b') as lock:
            if os.name=='nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            yield

    def test_twentieth_existing_lock_keeps_resumable_bytes_and_makes_no_request(self):
        self.partial.write_bytes(b'already saved')
        self.state.write_text('existing checkpoint',encoding='utf8')
        with self.occupied(),mock.patch.object(dl.urllib.request,'urlopen',side_effect=self.request) as request:
            with self.assertRaisesRegex(RuntimeError,'already in progress'):
                self.download()
            request.assert_not_called()
        self.assertEqual(self.partial.read_bytes(),b'already saved')
        self.assertEqual(self.state.read_text(encoding='utf8'),'existing checkpoint')

    def test_twentieth_busy_writer_keeps_only_one_network_reader_for_same_target(self):
        entered,release=threading.Event(),threading.Event()
        calls=[];errors=[]
        def gated(req,**kw):
            calls.append(req.get_header('Range'))
            if len(calls)==1:
                entered.set()
                if not release.wait(6):
                    raise AssertionError('first worker not released')
                if self.target.exists():
                    # The unprotected second writer already published. End
                    # this fixture immediately instead of sleeping through retries.
                    raise KeyboardInterrupt('fixture lost the shared staging directory')
            return self.request(req,**kw)
        def first():
            try:self.download()
            except BaseException as error:errors.append(error)
        with mock.patch.object(dl.urllib.request,'urlopen',side_effect=gated):
            running=threading.Thread(target=first)
            running.start()
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaisesRegex(RuntimeError,'already in progress'):
                    self.download()
                self.assertFalse(self.target.exists())
            finally:
                release.set()
                running.join(8)
            self.assertFalse(running.is_alive())
        self.assertEqual(errors,[])
        self.assertEqual(len(calls),1)
        self.assertEqual(self.target.read_bytes(),DATA)

    def test_twentieth_lock_is_bound_to_one_target_not_the_whole_directory(self):
        other=self.root/'second.gguf'
        with self.occupied(),mock.patch.object(dl.urllib.request,'urlopen',side_effect=self.request) as request:
            self.download(other)
        self.assertEqual(other.read_bytes(),DATA)
        request.assert_called_once()
        self.assertFalse(self.target.exists())

    def test_twentieth_finish_interruption_releases_lock_and_keeps_the_previous_target(self):
        self.target.write_bytes(b'old model')
        real_replace=os.replace
        def replace(src,dst):
            if Path(dst)==self.target:
                raise PermissionError('fixture cannot replace target')
            return real_replace(src,dst)
        with mock.patch.object(dl.urllib.request,'urlopen',side_effect=self.request),mock.patch.object(dl.os,'replace',side_effect=replace):
            with self.assertRaisesRegex(PermissionError,'cannot replace target'):
                self.download()
        self.assertEqual(self.target.read_bytes(),b'old model')
        self.assertEqual(json.loads(self.state.read_bytes())['complete'],[0])
        self.assertEqual(self.partial.read_bytes(),DATA)
        with mock.patch.object(dl.urllib.request,'urlopen') as request:
            self.download()
        request.assert_not_called()
        self.assertEqual(self.target.read_bytes(),DATA)

    @contextmanager
    def deny_stamp(self):
        write=Path.write_text
        def hooked(path,*a,**kw):
            if path==self.stamp:
                raise PermissionError('fixture stamp unavailable')
            return write(path,*a,**kw)
        with mock.patch.object(Path,'write_text',hooked):
            yield

    def test_twentieth_existing_verified_bytes_are_usable_if_stamp_write_fails(self):
        self.target.write_bytes(DATA)
        with self.deny_stamp(),mock.patch.object(dl.urllib.request,'urlopen') as request:
            self.download()
        request.assert_not_called()
        self.assertEqual(self.target.read_bytes(),DATA)

    def test_twentieth_completed_download_survives_an_unwritable_optional_stamp(self):
        with self.deny_stamp(),mock.patch.object(dl.urllib.request,'urlopen',side_effect=self.request) as request:
            self.download()
        request.assert_called_once()
        self.assertEqual(self.target.read_bytes(),DATA)
        self.assertFalse(self.partial.exists())
        self.assertFalse(self.state.exists())

    def test_twentieth_locked_range_receipt_does_not_turn_a_complete_file_into_failure(self):
        unlink=Path.unlink
        def hooked(path,*a,**kw):
            if path==self.state:
                raise PermissionError('fixture locked range receipt')
            return unlink(path,*a,**kw)
        with mock.patch.object(Path,'unlink',hooked),mock.patch.object(dl.urllib.request,'urlopen',side_effect=self.request):
            self.download()
        self.assertEqual(self.target.read_bytes(),DATA)
        self.assertTrue(self.stamp.is_file())
        self.assertFalse(self.partial.exists())
        with mock.patch.object(dl.urllib.request,'urlopen') as request:
            self.download()
        request.assert_not_called()

    def test_twentieth_optional_stamp_does_not_override_a_real_checksum_failure(self):
        def other(req,**kw):
            response=self.request(req,**kw)
            response.write(b'x')
            response.seek(0)
            return response
        with self.deny_stamp(),mock.patch.object(dl.urllib.request,'urlopen',side_effect=other):
            with self.assertRaisesRegex(ValueError,'SHA-256 mismatch'):
                self.download()
        self.assertFalse(self.target.exists())
        self.assertEqual(json.loads(self.state.read_bytes())['complete'],[])

    def test_twentieth_success_keeps_a_normal_verified_stamp_and_does_not_redownload(self):
        with mock.patch.object(dl.urllib.request,'urlopen',side_effect=self.request) as request:
            self.download()
            self.download()
        request.assert_called_once()
        verified=json.loads(self.stamp.read_bytes())
        self.assertEqual(verified['sha256'],DIGEST)
        self.assertEqual(self.target.read_bytes(),DATA)
        self.assertFalse(self.state.exists())
