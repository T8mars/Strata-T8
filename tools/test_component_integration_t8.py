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
    def test_saved_qwen4_cache_requires_same_identity_and_explicit_override_wins(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict('os.environ', {'STRATA_T8_MODEL_CACHE':''}):
            root=Path(tmp).resolve()
            data=root/'models'/'user'
            sha='a'*64
            model=dict(shape='q4_lite',format='gguf',model_name='sample',files=[dict(sha256=sha)])
            cache=root/'other'/('qwen4-'+sha[:16])
            tok=cache/'pack'/'tokenizer'
            tok.mkdir(parents=True)
            old=dict(t8_shape='q4_lite',model_name='sample',tokenizer=str(tok))
            self.assertIsNone(launch.saved_qwen4_cache(data,model,old))
            marker=cache/'prepared.json'
            marker.write_text(json.dumps(dict(input=sha,outputs={'x':1})))
            self.assertEqual(launch.saved_qwen4_cache(data,model,old),cache.parent)
            with mock.patch.dict('os.environ',{'STRATA_T8_MODEL_CACHE':str(root/'explicit')}):
                self.assertIsNone(launch.saved_qwen4_cache(data,model,old))
            self.assertIsNone(launch.saved_qwen4_cache(data,model,dict(old,model_name='different')))
            marker.write_text(json.dumps(dict(input=sha[:-1]+'b',outputs={'x':1})))
            self.assertIsNone(launch.saved_qwen4_cache(data,model,old))

    def test_published_q3_and_previous_cache_are_bound_to_exact_hash(self):
        rows = {r['model_name']:r for r in models.definitions()}
        for build, first, prior in [('q3_k_xxs','34b840dd43e0','a14506ffd049'),
                                    ('q3_k','9dfb9b4696d4','a1c3c47b3c37')]:
            model = rows['qwen4-35b-a3b-gsq-rco-'+build]
            current, previous = model['files'][0], model['previous_primary']
            self.assertEqual(current['sha256'][:12], first)
            self.assertEqual(previous['sha256'][:12], prior)
            self.assertEqual(dict(current, sha256=previous['sha256']), previous)
            with tempfile.TemporaryDirectory() as tmp, mock.patch.dict('os.environ', {'STRATA_T8_MODEL_CACHE':''}):
                root=Path(tmp).resolve()
                sha=previous['sha256']
                cache=root/'external'/('qwen4-'+sha[:16])
                tok=cache/'pack'/'tokenizer'
                tok.mkdir(parents=True)
                old=dict(t8_shape='q4_lite',model_name=model['model_name'],tokenizer=str(tok))
                marker=cache/'prepared.json'
                for identity, expected in [(sha,cache.parent), (current['sha256'],None),
                                           (sha[:16]+'f'*48,None), ([],None)]:
                    marker.write_text(json.dumps(dict(input=identity,outputs={'a':1})), encoding='utf-8')
                    self.assertEqual(launch.saved_qwen4_cache(root/'models',model,old), expected)

    def test_sqv1_stale_config_never_starts_the_wrong_server(self):
        cfg = {'args':['--vision','--qwen4-video'],'vision':{'qwen4_temporal':True},'t8_runtime':launch.RUNTIME}
        self.assertEqual(launch.server_entry(ROOT,cfg), ROOT/'tools/portable_modern_server.py')
        for change in ({'args':['--vision']},{'args':['--qwen4-video']},{'vision':{}},{'vision':{'qwen4_temporal':True,'gpu':True}},
                       {'args':cfg['args']+['--native-video']},{'args':cfg['args']+['--batch','2']}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError,'SQV1'):
                launch.server_entry(ROOT, {**cfg,**change})
        launch.server_entry(ROOT,{**cfg,'parallel':1})
        for flag in ('--slots','--parallel','--batch'):
            for form in ([flag,'2'],[flag+'=2']):
                with self.subTest(form=form), self.assertRaisesRegex(ValueError,'SQV1'):
                    launch.server_entry(ROOT, {**cfg,'args':cfg['args']+form})
        for change in ({'parallel':2}, {'vision':dict(cfg['vision'],native_video=True)}):
            with self.assertRaisesRegex(ValueError,'SQV1'):
                launch.server_entry(ROOT,{**cfg,**change})
        del cfg['t8_runtime']
        with self.assertRaisesRegex(ValueError,'SQV1'):
            launch.server_entry(ROOT, cfg)

    def test_worker_import_does_not_redirect_the_parent_to_vendor(self):
        code = """
import sys
before = list(sys.path)
from tools import portable_shape_worker, portable_shape_component
assert before == sys.path
"""
        subprocess.run([sys.executable,'-B','-c',code],check=True,cwd=ROOT)

    def test_projector_replacement_with_same_size_and_stamp_is_rejected(self):
        from tools import portable_shape_worker as w
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            p = folder/'projector.gguf'
            p.write_bytes(b'GGUFprojection')
            projector = dict(file=p.name, size=p.stat().st_size, sha256=hashlib.sha256(p.read_bytes()).hexdigest())
            model = dict(files=[], vision=projector)
            with mock.patch.object(w, 'stamp', return_value=w.stamp(p)):
                w.check_files(folder, model, folder, True)
                p.write_bytes(b'GGUFcorruption')
                with self.assertRaisesRegex(ValueError, 'SHA256 mismatch'):
                    w.check_files(folder, model, folder, True)

    def test_broken_receipt_rehashes_large_inputs_before_repair(self):
        from tools import portable_shape_worker as w
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            p=root/'main.gguf'
            p.write_bytes(b'GGUF'+bytes(1024**2))
            key=w.hash_file(p)
            model=dict(files=[dict(file=p.name, size=p.stat().st_size, sha256=key)])
            receipt=root/'inputs.json'
            for bad in (b'{', b'[]', b'null', b'\xff'):
                with self.subTest(bad=bad), mock.patch.object(w,'hash_file', wraps=w.hash_file) as hash_file:
                    receipt.write_bytes(bad)
                    w.check_files(root,model,root,False)
                    hash_file.assert_called_once_with(p)
                    self.assertEqual(json.loads(receipt.read_bytes())[key], w.stamp(p))
            receipt.write_bytes(b'[]')
            p.write_bytes(b'GGUFx'+bytes(1024**2-1))
            with self.assertRaisesRegex(ValueError,'SHA256 mismatch'):
                w.check_files(root,model,root,False)
            self.assertEqual(receipt.read_bytes(),b'[]')

    def test_qwen4_interrupted_publish_or_profile_can_retry(self):
        # Run in the same isolated import layout as the real conversion worker.
        code = r"""
import sys,tempfile,struct
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from tools import portable_shape_worker as w
sys.path.insert(0,str(w.TERMINAL))
from strata_control import qwen4_family as q
def prepare(temp,source,pack,name):
    for n in ('native_experts.txt','index.txt','dense.bin','tokenizer/vocab.json','tokenizer/merges.txt'):
        f=pack/n;f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes(b'ok')
    p=temp/name;p.write_bytes(b'GGUFfixture');return p
def interrupted(p):
    p.write_bytes(b'STRP')
    raise OSError('profile interrupted')
real_rename=Path.rename
def rename(p,dest):
    if dest==cache/'pack':raise OSError('sharing violation')
    return real_rename(p,dest)
model={'entry':'main.gguf','gguf_layout':'single-file-ple','files':[{'sha256':'a'*64}]}
with tempfile.TemporaryDirectory() as tmp, patch.object(w,'prepare_qwen4_local',prepare), patch.object(w.shutil,'disk_usage',return_value=SimpleNamespace(free=10**13)):
    for i,fault in enumerate((patch.object(Path,'rename',rename),
                              patch.object(w,'atomic_json',side_effect=OSError('disk full')),
                              patch.object(q,'write_uniform_profile',interrupted))):
        cache=Path(tmp)/str(i);cache.mkdir()
        def go():return w.qwen4_pack(cache,Path(tmp),model)
        with fault:
            try:go()
            except OSError:pass
            else:raise AssertionError('expected publication error')
        assert not (cache/q.GGUF_PROFILE_FILE).exists()
        trunk,pack,profile=go()
        assert trunk.read_bytes()==b'GGUFfixture' and w._usable_profile(profile)
        profile.write_bytes(b'STRP')
        recovered=go()[2]
        assert w._usable_profile(recovered) and profile.read_bytes()==b'STRP'
        learned=struct.pack('<4s5IHH',b'STRP',1,40,256,1,1,39,255)
        profile.write_bytes(learned)
        assert go()[2]==profile and profile.read_bytes()==learned
        (pack/'index.txt').write_bytes(b'changed')
        try:go()
        except ValueError as exc:assert 'cache changed' in str(exc)
        else:raise AssertionError('foreign cache adopted')
"""
        subprocess.run([sys.executable,'-B','-c',code],check=True,cwd=ROOT,timeout=30)

    def test_qwen4_preparation_serializes_shared_cache_publishers(self):
        code = r"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
from tools import portable_shape_worker as w
import sys
sys.path.insert(0, str(w.TERMINAL))  # Match the isolated worker process.

with TemporaryDirectory() as tmp:
    cache=Path(tmp)/'shared-cache'; cache.mkdir()
    entered=Event();release=Event();second_requested=Event()
    attempts=[]
    model={'entry':'main.gguf','gguf_layout':'single-file-ple','files':[{'sha256':'fixture'}]}
    def fake_prepare(folder, source, pack, trunk):
        attempts.append(folder);entered.set()
        assert release.wait(8),'fixture preparation never released'
        for name in ('native_experts.txt','index.txt','dense.bin','tokenizer/vocab.json','tokenizer/merges.txt'):
            f=pack/name;f.parent.mkdir(parents=True,exist_ok=True);f.write_bytes(b'valid')
        path=folder/trunk;path.write_bytes(b'GGUFdummy');return path
    def second():
        second_requested.set()
        return w.qwen4_pack(cache,Path(tmp),model)
    with patch.object(w,'prepare_qwen4_local',side_effect=fake_prepare), patch.object(w.shutil,'disk_usage',return_value=SimpleNamespace(free=10**13)):
        with ThreadPoolExecutor(2) as pool:
            a=pool.submit(w.qwen4_pack,cache,Path(tmp),model)
            if not entered.wait(8):
                a.result(timeout=1)
                raise AssertionError('first writer did not enter fixture conversion')
            b=pool.submit(second)
            assert second_requested.wait(8)
            import time
            time.sleep(.65)
            release.set()
            assert a.result(timeout=8)==b.result(timeout=8)
    assert len(attempts)==1,attempts
    print('shared cache conversions:',len(attempts))
"""
        subprocess.run([sys.executable,'-B','-c',code],check=True,cwd=ROOT)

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
        self.assertEqual(len(rows),70)
        self.assertEqual(len({r['entry'].casefold() for r in rows}),len(rows))
        self.assertEqual(sum(r.get('gguf_layout')=='single-file-ple' for r in rows),4)
        self.assertEqual({r['family'] for r in rows},{'qwen4-35b-a3b','hy4-flash','inkling-2-mini','ling-3.2-air','ornith','qwen36','glimmer'})
        for real in rows:
            with self.subTest(family=real['family'], variant=real['model']), tempfile.TemporaryDirectory() as temp:
                folder=Path(temp)
                def tiny(spec):
                    body=(b'GGUF' if spec['file'].endswith('.gguf') else b'STRATA')+b'test'
                    (folder/spec['file']).write_bytes(body)
                    return {**spec,'size':len(body),'sha256':hashlib.sha256(body).hexdigest()}
                row={**real,'files':[tiny(f) for f in real['files']], 'vision':tiny(real['vision']) if real.get('vision') else None}
                self.assertEqual(models.inspect(folder,rows=[row])['model_name'],real['model_name'])
                if row['vision']:(folder/row['vision']['file']).unlink()
                self.assertTrue(models.inspect(folder,rows=[row])['text_only'])
                spec=row['files'][-1]
                (folder/spec['file']).write_bytes(b'oops')
                with self.assertRaises(ValueError):models.inspect(folder,rows=[row])

    def test_qwen4_offline_prepare_runs_only_the_two_pinned_local_converters(self):
        code = r'''
import os,sys,tempfile
from pathlib import Path
from unittest.mock import patch
from tools import portable_shape_worker as w
import sys
sys.path.insert(0, str(w.TERMINAL))  # Match the isolated worker process.
with tempfile.TemporaryDirectory() as tmp:
    folder=Path(tmp)
    source=folder/'downloaded.gguf'
    pack=folder/'pack'
    with patch.dict(os.environ,{'STRATA_NO_ACQUIRE':'1'}), patch.object(w.subprocess,'run') as child:
        trunk=w.prepare_qwen4_local(folder,source,pack,'trunk.gguf')
        prefix=[sys.executable,'-I','-B','-X','utf8']
        tools=w.TERMINAL/'tools'
        assert [c.args[0] for c in child.call_args_list]==[
            [*prefix,str(tools/'qwen4_split_gguf.py'),'--gguf',str(source),'--out',str(trunk)],
            [*prefix,str(tools/'iq_pack.py'),'--gguf',str(trunk),'--out',str(pack),'--compat-bf16'],
        ]
        for c in child.call_args_list:
            assert c.kwargs['env']['STRATA_NO_ACQUIRE']=='1'
            assert c.kwargs['check'] and c.kwargs['cwd']==w.TERMINAL
        assert os.environ['STRATA_NO_ACQUIRE']=='1'
'''
        subprocess.run([sys.executable,'-B','-c',code],check=True,cwd=ROOT)

    def test_qwen4_single_file_uses_own_ple_and_no_other_weights(self):
        code = r'''
from contextlib import ExitStack
import hashlib,json,tempfile,types
from pathlib import Path
from unittest.mock import patch
from tools import portable_shape_worker as w
import sys
sys.path.insert(0, str(w.TERMINAL))  # Match the isolated worker process.
from strata_control import qwen4_family as q

rows=[r for r in w.inspect.__globals__['definitions']() if r.get('gguf_layout')=='single-file-ple']
assert [r['model'] for r in rows]==['Mix-31G','Mix-33G','Q4_K_M','AD-Q4_K_M']
from tools.portable_shape_models import inspect
for row in rows:
 with tempfile.TemporaryDirectory() as folder:
  root=Path(folder); d=root/'model'; d.mkdir()
  gguf=d/row['entry']; gguf.write_bytes(b'GGUFfixture')
  (d/'mmproj-BF16.gguf').write_bytes(b'not a matching projector')
  fixture={**row,'files':[{**row['files'][0],'size':gguf.stat().st_size,'sha256':hashlib.sha256(gguf.read_bytes()).hexdigest()}]}
  model=inspect(d,rows=[fixture])
  assert model['text_only'] and not model['qwen4_sidecars'] and not model['vision_available']
  out=root/'cfg.json'; engine=root/'engine';engine.mkdir();(engine/'strata.exe').touch()
  trunk=root/'trunk.gguf'; pack=root/'pack';tok=pack/'tokenizer';tok.mkdir(parents=True);(tok/'vocab.json').touch()
  args=types.SimpleNamespace(directory=d,cache=root/'cache',adopt_cache=False,vision=False,
    backend='cuda',variant='cuda13',gpu_arch='sm_89',driver='616.56',store=root,output=out,port=8080,
    context=2048,ram_gib=128,vram_gib=16,qwen4_mtp='off',qwen4_loop='off')
  with ExitStack() as stack:
   for name,value in {'inspect':model,'location':engine,'qwen4_pack':(trunk,pack,root/'profile'),'verify':None}.items():
    stack.enter_context(patch.object(w,name,return_value=value))
   w.configure(args)
   cfg=json.loads(out.read_bytes());cmd=cfg['args']
   assert cfg['model_name']==row['model_name'] and cfg['t8_shape']=='q4_lite'
   assert Path(cmd[cmd.index('--ple-gguf')+1]).resolve()==gguf.resolve(),cmd
   assert Path(cmd[cmd.index('--native')+1])==trunk
   assert cmd[cmd.index('--kv')+1]==q.kv_default(q.GGUF_BUILD)
   assert 'vision' not in cfg and not {'--vision','--loop','--mtp'}.intersection(cmd)
   for field in ('vision','qwen4_mtp','qwen4_loop'):
    a=types.SimpleNamespace(**vars(args));setattr(a,field,True if field=='vision' else 'on')
    try:w.configure(a)
    except ValueError as error:assert any(x in str(error) for x in ('text only','Missing matching vision file','embedded MTP or Loop')),error
    else:raise AssertionError(field)
   assert json.loads(out.read_bytes())==cfg
   if row.get('vision'):
    spec=row['vision']; projector=d/spec['file']; projector.write_bytes(b'GGUF')
    wrong_size=inspect(d,rows=[fixture]); assert wrong_size['text_only'] and projector.name in wrong_size['vision_issue']
    with patch.object(w,'inspect',return_value=wrong_size):
     w.configure(args)
     assert 'vision' not in json.loads(out.read_bytes())
     requested=types.SimpleNamespace(**vars(args)); requested.vision=True
     try:w.configure(requested)
     except ValueError as error:assert projector.name in str(error)
     else:raise AssertionError('malformed projector was used for vision')
    projector.write_bytes(b'GGUFprojection')
    fixture['vision']={**spec,'size':projector.stat().st_size,'sha256':hashlib.sha256(projector.read_bytes()).hexdigest()}
    visual=inspect(d,rows=[fixture]); assert visual['vision_available'] and not visual['text_only']
    (engine/'strata-vision.exe').touch()
    with patch.object(w,'inspect',return_value=visual):
     with_vision=types.SimpleNamespace(**vars(args)); with_vision.vision=True;w.configure(with_vision)
     cfg_v=json.loads(out.read_bytes())
     assert Path(cfg_v['vision']['mmproj']).resolve()==projector.resolve() and cfg_v['vision']['gpu'] is False
     assert cfg_v['model_name']==row['model_name']
     projector.write_bytes(b'GGUFcorruption')
     try:w.configure(with_vision)
     except ValueError as error:assert 'SHA256 mismatch' in str(error),error
     else:raise AssertionError('wrong projector was accepted')
   gguf.write_bytes(b'GGUFaltered')
   try:w.configure(args)
   except ValueError as error:assert 'SHA256 mismatch' in str(error),error
   else:raise AssertionError('tampered file was accepted')
'''
        subprocess.run([sys.executable,'-B','-c',code],check=True,cwd=ROOT)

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
        row=next(x for x in models.definitions() if x['arch']=='hy4-flash' and x.get('allowed_components') and x.get('legacy31'))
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
import sys
sys.path.insert(0, str(w.TERMINAL))  # Match the isolated worker process.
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
