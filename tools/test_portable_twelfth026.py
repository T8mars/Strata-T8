"""Reproduce optional reuse failures and native Windows assembly return codes."""
import errno
import io
import os
from pathlib import Path
import subprocess
import unittest
from unittest import mock

from tools import component_updates as components
from tools import portable_release_parts as parts
from tools import portable_update as update
from tools import test_component_updates as component_fixture
from tools import test_portable_release_parts as parts_fixture
from tools.test_portable_update import package, SOURCE


class InstalledReuse(unittest.TestCase):
    setUp = component_fixture.Components.setUp
    tearDown = component_fixture.Components.tearDown

    def fixture(self):
        root=self.base/'installed'; staging=self.base/'package'; assets_dir=self.base/'assets'
        files={'app.py':'application','START-HERE.bat':'start',
               'tools/apply_portable_update.ps1':(SOURCE/'tools/apply_portable_update.ps1').read_text(encoding='utf-8'),
               'runtime/python/a-unchanged.txt':'alpha','runtime/python/z-locked.txt':'zeta',
               'engine/strata.exe':'cuda','engine-hip/strata.exe':'hip'}
        package(root,files,'0.1.42-t8.8')
        package(staging,files,'0.1.42-t8.9')
        index=components.build(staging,assets_dir)
        assets={f.name:{'name':f.name,'size':f.stat().st_size,'browser_download_url':'https://github.com/T8mars/Strata-T8/releases/download/v0.1.42-t8.9/'+f.name} for f in assets_dir.iterdir()}
        seen=[]
        def fetch(url,destination=None,limit=2*1024**3):
            name=url.rsplit('/',1)[1]; seen.append(name)
            raw=(assets_dir/name).read_bytes(); self.assertLessEqual(len(raw),limit)
            if destination is None:return raw
            destination.write_bytes(raw); return len(raw)
        target=self.base/'assembled';target.mkdir()
        return root,target,index,assets,seen,fetch

    def test_locked_installed_component_falls_back_and_replaces_only_private_stage_files(self):
        root,dst,index,assets,seen,fetch=self.fixture()
        denied=root/'runtime/python/z-locked.txt'
        existing=root/'models/kept.gguf'; existing.parent.mkdir();existing.write_bytes(b'private user data')
        open_file=Path.open
        def open_maybe_locked(path,mode='r',*args,**kwargs):
            if path==denied and mode=='rb':
                raise PermissionError('installed runtime file is sharing-locked')
            return open_file(path,mode,*args,**kwargs)
        with mock.patch.object(Path,'open',open_maybe_locked):
            manifest,result=components.materialize(root,dst,index,assets,fetch)
        self.assertEqual(result['downloaded'],['app','python'])
        self.assertEqual((dst/'runtime/python/a-unchanged.txt').read_text(),'alpha')
        self.assertEqual((dst/'runtime/python/z-locked.txt').read_text(),'zeta')
        self.assertEqual(denied.read_text(),'zeta')
        self.assertEqual(existing.read_bytes(),b'private user data')
        self.assertFalse((dst/'models').exists())
        update.validate_manifest(dst,manifest,verify=True)
        print('locked component fallback',result,'downloaded assets',seen)

    @unittest.skipUnless(os.name=='nt','requires a Windows sharing lock')
    def test_real_windows_lock_downloads_verified_component_without_unlocking_owner(self):
        import ctypes
        from ctypes import wintypes
        root,dst,index,assets,seen,fetch=self.fixture()
        denied=root/'runtime/python/z-locked.txt'
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        open_file=kernel.CreateFileW
        open_file.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,
                            wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
        open_file.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        handle=open_file(str(denied),0x80000000,0,None,3,0x80,None)
        self.assertNotEqual(handle,ctypes.c_void_p(-1).value,ctypes.get_last_error())
        try:
            with self.assertRaises(PermissionError):denied.open('rb')
            manifest,result=components.materialize(root,dst,index,assets,fetch)
            self.assertIn('python',result['downloaded'])
            self.assertEqual((dst/'runtime/python/z-locked.txt').read_text(),'zeta')
            with self.assertRaises(PermissionError):denied.open('rb')
        finally:
            kernel.CloseHandle(handle)
        self.assertEqual(denied.read_text(),'zeta')
        update.validate_manifest(dst,manifest,verify=True)

    def test_no_verify_then_reopen_gap_for_installed_bytes(self):
        root,dst,index,assets,seen,fetch=self.fixture()
        changed=root/'runtime/python/z-locked.txt'
        opens=[]
        real=Path.open
        def open_variant(path,mode='r',*args,**kwargs):
            if path==changed and mode=='rb':
                opens.append(mode)
                if len(opens)>1:return io.BytesIO(b'new!')
            return real(path,mode,*args,**kwargs)
        with mock.patch.object(Path,'open',open_variant):
            manifest,result=components.materialize(root,dst,index,assets,fetch)
        self.assertEqual(len(opens),1)
        self.assertIn('python',result['reused'])
        self.assertEqual((dst/'runtime/python/z-locked.txt').read_text(),'zeta')
        update.validate_manifest(dst,manifest,verify=True)

    def test_oversized_byte_during_copy_cannot_be_reused_and_downloads_pinned_component(self):
        root,dst,index,assets,seen,fetch=self.fixture()
        changed=root/'runtime/python/z-locked.txt'
        real=Path.open
        def opened(path,mode='r',*args,**kwargs):
            if path==changed and mode=='rb':return io.BytesIO(b'zeta extra')
            return real(path,mode,*args,**kwargs)
        with mock.patch.object(Path,'open',opened):
            manifest,result=components.materialize(root,dst,index,assets,fetch)
        self.assertIn('python',result['downloaded'])
        self.assertEqual((dst/'runtime/python/z-locked.txt').read_bytes(),b'zeta')
        update.validate_manifest(dst,manifest,verify=True)

    def test_output_disk_full_remains_an_error_not_a_download_retry(self):
        root,dst,index,assets,seen,fetch=self.fixture()
        target=dst/'runtime/python/z-locked.txt'
        real=Path.open
        def opened(path,mode='r',*args,**kwargs):
            if path==target and mode=='xb':raise OSError(errno.ENOSPC,'no space in staging')
            return real(path,mode,*args,**kwargs)
        with mock.patch.object(Path,'open',opened),self.assertRaisesRegex(OSError,'no space'):
            components.materialize(root,dst,index,assets,fetch)
        self.assertFalse(any('component-python' in name for name in seen))
        self.assertEqual((root/'runtime/python/a-unchanged.txt').read_text(),'alpha')


@unittest.skipUnless(os.name=='nt','uses the Windows batch assembly entry point')
class OfflineBatch(unittest.TestCase):
    setUp = parts_fixture.Multipart.setUp

    def invoke(self, ext):
        executable=self.archive.name+'-ASSEMBLE.'+ext
        argv=['cmd.exe','/d','/c',executable] if ext=='bat' else [
            'powershell.exe','-NoProfile','-ExecutionPolicy','Bypass','-File',str(self.archive.with_name(executable))]
        return subprocess.run(argv,cwd=self.archive.parent,input=b'',capture_output=True,timeout=45)

    def test_missing_volume_batch_preserves_nonzero_assembly_status(self):
        self.archive.unlink(); self.archive.with_name(self.archive.name+'.002').unlink()
        direct=self.invoke('ps1'); wrapped=self.invoke('bat')
        print('missing volume direct/wrapper exit',direct.returncode,wrapped.returncode)
        self.assertEqual(direct.returncode,1,direct.stderr)
        self.assertEqual(wrapped.returncode,direct.returncode,wrapped.stderr)
        self.assertFalse(self.archive.exists())
        self.assertFalse(list(self.archive.parent.glob('*.assembling-*')))

    def test_complete_volumes_batch_returns_success_and_exact_zip(self):
        self.archive.unlink()
        result=self.invoke('bat')
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(self.archive.read_bytes(),self.data)

    def test_existing_zip_batch_leaves_it_intact_and_reports_failure(self):
        result=self.invoke('bat')
        self.assertEqual(result.returncode,1,result.stderr)
        self.assertEqual(self.archive.read_bytes(),self.data)
