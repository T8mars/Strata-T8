"""No weights or downloads. Exercise the T8 adapter, not just upstream's own tests."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools import portable_shape_models as models, portable_shape_launch as launch
from tools import portable_vendor_payload as payload


class Adapter(unittest.TestCase):
    def test_portable_setup_matches_upstream_data_folder_contract(self):
        # isolate_setup intentionally patches urlopen; keep it in its own process.
        script = """import portable as p, setup as s
from types import SimpleNamespace
p.isolate_setup()
want = str(p.ROOT)
assert s.data_folder_for(SimpleNamespace(data_dir=want, yes=True)) == (p.ROOT, [])
for move, glob in [(True,False), (False,True)]:
    try: s.data_folder(want, move, True, glob)
    except ValueError: continue
    raise AssertionError('global data mutation was allowed')
"""
        subprocess.run([sys.executable,'-B','-c',script],check=True,cwd=ROOT)

    def test_every_offered_model_imports_and_rejects_incomplete_files(self):
        rows=models.definitions()
        self.assertEqual(len(rows),24)
        self.assertEqual({r['family'] for r in rows},{'qwen4-35b-a3b','hy4-flash','inkling-2-mini','ling-3.2-air','ornith','qwen36'})
        for real in rows:
            with self.subTest(family=real['family'], variant=real['model']), tempfile.TemporaryDirectory() as temp:
                folder=Path(temp)
                def tiny(spec):
                    body=(b'GGUF' if spec['file'].endswith('.gguf') else b'STRATA')+b'test'
                    (folder/spec['file']).write_bytes(body)
                    return {**spec,'size':len(body),'sha256':hashlib.sha256(body).hexdigest()}
                row={**real,'files':[tiny(f) for f in real['files']], 'vision':tiny(real['vision'])}
                self.assertEqual(models.inspect(folder,rows=[row])['model_name'],real['model_name'])
                (folder/row['vision']['file']).unlink()
                self.assertTrue(models.inspect(folder,rows=[row])['text_only'])
                spec=row['files'][-1]
                (folder/spec['file']).write_bytes(b'oops')
                with self.assertRaises(ValueError):models.inspect(folder,rows=[row])

    def test_qwen4_alternate_ple_is_not_mandatory_q4(self):
        row=next(x for x in models.definitions() if x.get('ple_alternative'))
        with tempfile.TemporaryDirectory() as folder:
            d=Path(folder)
            for spec in [row['files'][0],row['ple_alternative']]: (d/spec['file']).write_bytes(b'GGUF')
            mod={**row, 'files':[{**s,'size':4} for s in row['files']], 'ple_alternative':{**row['ple_alternative'],'size':4}}
            picked=models.inspect(d,rows=[mod])
            self.assertEqual(picked['ple'],'q8')
            self.assertEqual(picked['files'][-1]['file'],row['ple_alternative']['file'])

    def test_angelslim_uses_the_base_cuda13_component(self):
        row=next(x for x in models.definitions() if x.get('allowed_components'))
        self.assertEqual((row['arch'],row['shape']),('hy4-flash','engine'))
        from tools import portable_feed_catalog as feed
        catalog=feed.frozen()
        system={'gpu':[{'arch':'8.9','driver':'616.56'}], 'amd':[{'arch':'gfx1100'}]}
        self.assertEqual(launch.hardware('cuda',row,system,catalog)[0]['version'],'0.1.73')
        for backend in ('hip','sycl'):
            with self.assertRaises(RuntimeError):launch.hardware(backend,row,system,catalog)

    def test_unsigned_private_files_and_weights_are_never_staged(self):
        for name in ('engine/src/main.cpp','terminal/tests/test.py','terminal/serve/fixtures/tokenizer.bin',
                     'terminal/tools/test_setup_qwen4.py','terminal/data/example.gguf','terminal/data/roadmap.md'):
            self.assertFalse(payload.include(payload.PREFIX+name),name)
        for name in ('terminal/setup.py','terminal/tools/iq_pack.py','terminal/strata_control/update_keys.json',
                     'terminal/data/ling32-sources.json','terminal/serve/chat_template.jinja'):
            self.assertTrue(payload.include(payload.PREFIX+name),name)

    def test_unknown_runtime_is_not_silently_legacy(self):
        with self.assertRaises(ValueError):
            launch.server_entry(ROOT,{'t8_runtime':'future-unsupported'})
        self.assertEqual(launch.server_entry(ROOT,{}),ROOT/'serve/server.py')
        self.assertEqual(launch.server_entry(ROOT,{'t8_runtime':launch.RUNTIME}),ROOT/'tools/portable_modern_server.py')


    def test_offline_qwen4_flags_and_unsupported_drafter_files(self):
        code = r'''
import tempfile,sys
from pathlib import Path
from types import SimpleNamespace as NS
from tools import portable_shape_worker as w
from strata_control import qwen4_family as q
with tempfile.TemporaryDirectory() as t:
    d=Path(t);model={'model':q.GGUF_BUILD,'format':'gguf'}
    a=NS(qwen4_mtp='off',qwen4_loop='off',backend='cuda')
    assert w.local_qwen4_sidecars(a,d,model)==(None,None)
    a.qwen4_mtp='on'
    try:w.local_qwen4_sidecars(a,d,model)
    except ValueError as e:assert 'mtp-rt' in str(e)
    else:raise AssertionError('no local drafter')
    (d/q.GGUF_MTP_RT).mkdir()
    for n in ['dense.bin','dense.txt','experts.bin','experts.txt']:(d/q.GGUF_MTP_RT/n).write_bytes(b'fixture')
    assert w.local_qwen4_sidecars(a,d,model)[0]==d/q.GGUF_MTP_RT
    a.qwen4_loop='on';a.backend='hip'
    try:w.local_qwen4_sidecars(a,d,model)
    except ValueError:pass
    else:raise AssertionError('unsupported backend')
'''
        subprocess.run([sys.executable,'-B','-c',code],check=True,cwd=ROOT)


    def test_embedded_picture_engine_does_not_require_a_separate_reader(self):
        from types import SimpleNamespace as NS
        from serve.portable_media import reads_pictures
        self.assertTrue(reads_pictures(NS(vision=None,has_vision=lambda:True)))
        self.assertFalse(reads_pictures(NS(vision=None,has_vision=lambda:False)))
        self.assertTrue(reads_pictures(NS(vision=object())))
        self.assertFalse(reads_pictures(NS(vision=None)))
