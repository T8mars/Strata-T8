"""CPU contract tests against real generated images and a deterministic protocol peer."""
import base64
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from PIL import Image
from serve import qwen4_temporal as qt
from serve.video import video_part

def frames(colors, times, origin=0):
    out=[]
    for i,(c,t) in enumerate(zip(colors,times)):
        b=io.BytesIO();Image.new('RGB',(64,32),c).save(b,'PNG')
        out.append(dict(source='data:image/png;base64,'+base64.b64encode(b.getvalue()).decode(),
                        index=i,timestamp_s=t,source_timestamp_s=origin+t))
    return video_part(dict(type='strata_video',mode='native',contract_version=1,frames=out,
                           metadata={'duration_s':max(times)+.1,'time_origin_s':origin}))

def decoded(src):
    return base64.b64decode(src.partition(',')[2],validate=True)

class Temporal(unittest.TestCase):
    def test_source_vfr_midpoints_and_odd_tail(self):
        p=frames(['red','green','blue'],[0,.24,.91],11)
        x=qt.native_items(p,decoded)
        self.assertEqual([a['text'] for a in x if a['type']=='text'],['<0.1 seconds>','<0.9 seconds>'])
        a,b=x[1]['image_url']['url'],x[3]['image_url']['url']
        self.assertNotEqual(a.first,a.second); self.assertEqual(b.first,b.second)
        self.assertNotEqual(a.key,qt.TemporalPair(a.second,a.first).key)
        self.assertNotEqual(a.key,b.key)
        self.assertFalse(hasattr(json.loads(json.dumps(a)), 'encode_native'))

    def test_reader_grid_and_output_type(self):
        pair=qt.native_items(frames(['red','blue'],[0,.1]),decoded)[1]['image_url']['url']
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);dest=root/(pair.key+'.sqv')
            reader=SimpleNamespace(lock=threading.RLock(),_ensure_dir=lambda:False,
                alive=lambda:True,qwen4_temporal=True,cache={},dir=root,
                max_tokens=32,proc=SimpleNamespace(stdin=io.StringIO()))
            magic=[0x31455653,qt.SQV1]
            def simulated(timeout,what):
                a,b=(root/(pair.key+s) for s in ('.a.png','.b.png'))
                self.assertEqual(a.read_bytes(),pair.first);self.assertEqual(b.read_bytes(),pair.second)
                dest.write_bytes(struct.pack('<5i',magic.pop(0),2,1,2,2048)+bytes(2*2048*4))
                return 'OK 2 1 2 1'
            reader._readline=simulated
            with self.assertRaisesRegex(ValueError,'SQV1 grid'):pair.encode_native(reader,5)
            self.assertFalse(dest.exists());self.assertFalse(list(root.glob('*.png')))
            self.assertEqual(pair.encode_native(reader,5),(dest,2));self.assertEqual(pair.encode_native(reader,5),(dest,2))
            self.assertEqual(reader.proc.stdin.getvalue().count('ENCV '),2)
            reader.qwen4_temporal=False
            with self.assertRaisesRegex(ValueError,'negotiate'):pair.encode_native(reader,5)

    def test_reused_pair_reports_its_own_grid_and_reencodes_incomplete_file(self):
        a=qt.native_items(frames(['red','green'],[0,.1]),decoded)[1]['image_url']['url']
        b=qt.native_items(frames(['blue','white'],[0,.1]),decoded)[1]['image_url']['url']
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); stdin=io.StringIO()
            reader=SimpleNamespace(lock=threading.RLock(),_ensure_dir=lambda:False,alive=lambda:True,
                qwen4_temporal=True,cache={},dir=root,max_tokens=32,proc=SimpleNamespace(stdin=stdin))
            def reply(*_):
                name=stdin.getvalue().strip().splitlines()[-1].split('"')[-2]
                nx,ny=(2,1) if name.startswith(a.key) else (3,2)
                rows=nx*ny
                (root/name).write_bytes(struct.pack('<5i',qt.SQV1,rows,nx,ny,2048)+bytes(rows*2048*4))
                return f'OK {rows} {nx} {ny} 1'
            reader._readline=reply
            path,_=a.encode_native(reader,5)
            b.encode_native(reader,5)
            self.assertEqual(reader.last_qwen4_grid['grid_thw'],[1,4,6])
            a.encode_native(reader,5)
            self.assertEqual(reader.last_qwen4_grid['grid_thw'],[1,2,4])
            self.assertEqual(stdin.getvalue().count('ENCV '),2)
            path.write_bytes(b'truncated')
            self.assertEqual(a.encode_native(reader,5),(path,2))
            self.assertEqual(stdin.getvalue().count('ENCV '),3)

    def test_source_index_exact_dense_and_vfr(self):
        from tools.test_strata_video import write_video
        from tools.strata_video import sample_video,validate_manifest
        with tempfile.TemporaryDirectory() as tmp:
            for name,times in [('dense',[i/24 for i in range(288)]),('vfr',[0,.04,.05,.12,.15,.19,.8,.95,1.01,1.7,2.45])]:
                path=Path(tmp)/(name+'.mp4');write_video(path,times,origin=2,rate=24)
                index=sample_video(path,max_frames=8,sampling_strategy='source-index')
                validate_manifest(index.manifest,len(index.frames))
                edges=index.manifest['source']['indexed_window_edges_s']
                self.assertEqual(index.manifest['source']['indexed_frame_count'],len(times))
                self.assertEqual(len(edges)-1,(len(times)+7)//8)
                counts=index.manifest['source']['indexed_window_frame_counts']
                self.assertEqual(counts,[min(8,len(times)-i) for i in range(0,len(times),8)])
                index.manifest['coverage']['frame_cap_applied']=True
                with self.assertRaisesRegex(ValueError,'frame_cap_applied'):
                    validate_manifest(index.manifest,len(index.frames))
                index.manifest['coverage']['frame_cap_applied']=False
                actual=[]
                for a,b in zip(edges,edges[1:]):
                    window=sample_video(path,max_frames=8,start_s=a,end_s=b,sampling_strategy='source')
                    actual.extend(f.source_timestamp_s for f in window.frames)
                self.assertEqual(len(set(actual)),len(times))
                for got,t in zip(actual,times):self.assertAlmostEqual(got,2+t,delta=.001)
                with self.assertRaisesRegex(ValueError,'frame budget'):sample_video(path,max_frames=8,sampling_strategy='source')

    def test_modern_status_preserves_lifecycle_contract(self):
        code = """from pathlib import Path
from types import SimpleNamespace as S
from unittest.mock import patch
from tools import portable_modern_server as adapter
engine=S(proc=S(pid=4321,poll=lambda:None),starting=True)
vision=S(proc=S(pid=23,poll=lambda:0),alive=lambda:False)
upstream={'service':'strata','model':'fixture','loaded':False,'vision':{'enabled':True}}
with patch.dict('os.environ',{'STRATA_INSTANCE_ID':'lease-fixture'}):
    result=adapter.t8_service_status(Path.cwd(),S(engine=engine,vision=vision),upstream)
assert result['protocol_version']==1 and result['instance_id']=='lease-fixture'
assert result['processes']['engine']==dict(pid=4321,running=True,starting=True,loaded=False)
assert result['processes']['vision']==dict(pid=23,running=False,starting=False,loaded=False)
assert result['vision']==dict(enabled=True,loaded=False) and result['package_version']
"""
        subprocess.run([sys.executable,'-B','-c',code],cwd=Path(__file__).resolve().parents[1],check=True)

    def test_pinned_qwen4_alias_does_not_lose_stock_vision_flag(self):
        code = """from unittest.mock import patch
from tools import portable_modern_server
from serve import qwen4_kind
args=['--native','trunk.gguf','--ple-gguf','source.gguf','--vision']
profile={'model_name':'qwen4-35b-a3b-atomicchat-ad-q4_k_m','t8_shape':'q4_lite','backend':'cuda'}
# New upstream versions recognize even a custom .gguf suffix. Exercise
# both that route and the T8 alias fallback with an unrecognized path.
with patch.object(qwen4_kind,'probe',return_value=None):
    assert '--vision' in qwen4_kind.extra_args(profile,args,'strata.exe',announce=False)
    args[1]='custom-trunk'
    assert '--vision' not in qwen4_kind.extra_args(profile,args,'strata.exe',announce=False)
profile['t8_single_file_qwen4_gguf']=True
with patch.object(qwen4_kind,'probe',return_value=None):
    assert '--vision' in qwen4_kind.extra_args(profile,args,'strata.exe',announce=False)
with patch.object(qwen4_kind,'probe',return_value={'images':'0'}):
    assert '--vision' not in qwen4_kind.extra_args(profile,args,'strata.exe',announce=False)
"""
        subprocess.run([sys.executable,'-B','-c',code],cwd=Path(__file__).resolve().parents[1],check=True)

    def test_modern_handler_and_frontend(self):
        code = """from tools import portable_modern_server as m
from serve.frontend import openai_to_messages, images_of
from tools.test_openuncensored_temporal import frames
p=frames(['red','blue'],[0,.1],11)
req={'messages':[{'role':'user','content':[p]}]}
frames_part={**p,'mode':'frames'}
clips=m.frame_messages({'messages':[{'role':'user','content':[frames_part]}]},True)
labels=[x['text'] for x in clips['messages'][0]['content'] if x['type']=='text']
assert labels==['Sampled video frame at clip time 0.000 s:', 'Sampled video frame at clip time 0.100 s:'],labels
try:m.frame_messages(req,True,False)
except ValueError as e:assert 'not native' in str(e)
else:raise AssertionError('implicit fallback')
mapped=m.frame_messages(req,True,True)
assert mapped['messages'][0]['content'][0]['text']=='<0.1 seconds>',mapped['messages'][0]['content'][0]
messages,*_=openai_to_messages(mapped)
pair,=images_of(messages)
assert callable(pair.encode_native) and pair.first!=pair.second
assert req['messages'][0]['content'][0]['type']=='strata_video'
"""
        cwd=Path(__file__).resolve().parents[1]
        subprocess.run([sys.executable,'-B','-c',code],cwd=cwd,check=True)


class OptIn(unittest.TestCase):
    def test_text_only_qwen4_summary_preserves_context_without_enabling_video(self):
        from types import SimpleNamespace
        from serve.portable_ui import model_summary
        from tools import portable_shape_launch as launch, portable_shape_models
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp).resolve()
            path = data/'profile.json'
            path.touch()
            for variant in ('mix-31g', 'ud-iq3_xxs', launch.TEMPORAL_MODEL):
                source = next(x for x in portable_shape_models.definitions() if x['model_name'].endswith(variant))
                model = dict(source, vision_available=False, text_only=True, t8_shape_engine=True)
                cfg = dict(model_name=model['model_name'],args=['--ple-gguf',str(data/model['entry']),'--max-context=8192'])
                api = SimpleNamespace(model_delivery=lambda _:model, model_api_id=lambda _:model['model_name'],
                                      config_path=lambda _:path, read_config=lambda _:cfg)
                with self.subTest(variant=variant):
                    result = model_summary(data, api)
                    self.assertEqual(result['qwen4_saved_context'],8192)
                    self.assertFalse(result['qwen4_temporal'])
                    cfg['args'][1] = str(data/'other'/model['entry'])
                    self.assertNotIn('qwen4_saved_context', model_summary(data, api))

    def test_saved_context_accepts_equals_and_stays_bound_to_the_selected_pack(self):
        from tools import portable_shape_launch as launch
        data = Path('A')
        model = dict(model_name=launch.TEMPORAL_MODEL, format='gguf')
        args = ['--ple-gguf', str(data/'main.gguf'), '--max-context', '8192', '--max-context=65536']
        cfg = dict(model_name=model['model_name'], args=args)
        self.assertEqual(launch.saved_qwen4_options(data, model, cfg)['qwen4_saved_context'], 65536)
        self.assertNotIn('qwen4_saved_context', launch.saved_qwen4_options(Path('B'), model, cfg))
        args[-1] = '--max-context=999999'
        self.assertEqual(launch.saved_qwen4_options(data, model, cfg)['qwen4_saved_context'], 8192)

    def test_shape_reimport_scopes_video_and_sidecar_choices_to_one_folder(self):
        import portable
        from tools import portable_shape_launch as launch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            a, b = root/'A', root/'B'
            a.mkdir()
            b.mkdir()
            item = dict(backend='cuda', sha256='fixture')
            model = dict(shape='q4_lite', format='gguf', model_name=launch.TEMPORAL_MODEL, vision_available=True)
            old = dict(model_name=model['model_name'], args=['--ple-gguf',str(a/'main.gguf'),'--qwen4-video'],
                       vision=dict(mmproj=str(a/'vision.gguf'), qwen4_temporal=True))
            def worker(cmd, **kwargs):
                portable.save_json(Path(cmd[cmd.index('--output') + 1]),
                                   dict(args=[], model_name=model['model_name'], t8_component_sha256='fixture'))
            with (patch.object(portable, 'ROOT', root), patch.object(launch, 'frozen'),
                  patch.object(launch, 'hardware', return_value=(item, {}, None)),
                  patch.object(launch.subprocess, 'run', side_effect=worker) as run):
                def command(folder, native=None, sidecars=None, context=None, vision='auto'):
                    launch.build_shape_config(portable, folder, model, context, None, vision, None, native,
                                              None, q4_sidecars=sidecars, old=old, system={'ram':128})
                    return run.call_args.args[0]
                old['args'].extend(['--max-context', '8192'])
                for folder, override, expected in ((a,None,'8192'), (b,None,'32768'), (a,16384,'16384')):
                    args = command(folder, context=override)
                    self.assertEqual(args[args.index('--context')+1], expected)
                self.assertIn('--qwen4-temporal', command(a))
                self.assertNotIn('--qwen4-temporal', command(b))
                self.assertIn('--qwen4-temporal', command(b, True))
                self.assertNotIn('--qwen4-temporal', command(a, False))
                old['vision'].pop('qwen4_temporal')
                old['args'].remove('--qwen4-video')
                self.assertIn('--vision', command(a, context=16384, vision=None))
                self.assertNotIn('--qwen4-temporal', command(a, vision=None))
                self.assertNotIn('--vision', command(a, vision='no'))
                self.assertNotIn('--vision', command(b, vision=None))
                model['model_name'] = 'qwen4-35b-a3b-ud-q4_k_xl'
                for key in ('mtp', 'loop'):
                    old = dict(model_name=model['model_name'], args=['--ple-gguf',str(a/'ple.gguf')])
                    old['qwen4_' + key] = str(a/key)
                    other = 'loop' if key == 'mtp' else 'mtp'
                    args = command(a, sidecars={other:'on'})
                    self.assertEqual(args[args.index('--qwen4-' + other) + 1], 'on')
                    self.assertEqual(args[args.index('--qwen4-' + key) + 1], 'off')
                    for folder, explicit, value in [(a,None,'on'),(b,None,'off'),(b,{key:'on'},'on')]:
                        cmd = command(folder, sidecars=explicit)
                        self.assertEqual(cmd[cmd.index('--qwen4-' + key) + 1], value)

    def test_restart_preserves_opt_in_and_explicit_disable(self):
        from tools.portable_shape_launch import temporal_settings, TEMPORAL_MODEL
        from tools.portable_qwen4_temporal_runtime import ATOMIC_MODEL
        model=dict(model_name=TEMPORAL_MODEL,vision_available=True)
        with_native={'vision':{'qwen4_temporal':True}}
        for old,vision,flag,expected in [({},None,None,(None,False)),
            ({},None,True,('cpu',True)),(with_native,None,None,('cpu',True)),
            (with_native,'auto',None,('auto',True)),(with_native,'no',None,('no',False)),
            (with_native,'cpu',False,('cpu',False))]:
            self.assertEqual(temporal_settings(model,old,vision,flag),expected)
        atomic=dict(model,model_name=ATOMIC_MODEL)
        self.assertEqual(temporal_settings(atomic,{},'cpu',True),('cpu',True))
        self.assertEqual(temporal_settings(atomic,{},'cpu',False),('cpu',False))
        with self.assertRaisesRegex(ValueError,'matching projector'):
            temporal_settings(dict(model,vision_available=False),{},'cpu',True)
        with self.assertRaisesRegex(ValueError,'matching projector'):
            temporal_settings(dict(model,model_name='orca-other'),{},'cpu',True)

class OptionalPackaging(unittest.TestCase):
    def test_inspector_requires_native_code_for_each_target_architecture(self):
        from tools.build_cuda_addons import inspect_cuda
        pair = 'ELF file 1: strata.1.sm_89.cubin\nELF file 2: strata.2.sm_120.cubin'
        fatbin = pair + '\nELF file 3: strata.3.sm_86.cubin'
        with patch('subprocess.check_output',return_value=fatbin):
            self.assertEqual(inspect_cuda('strata.exe'),{'sm_86':1,'sm_89':1,'sm_120':1})
        with patch('subprocess.check_output',return_value=pair):
            self.assertEqual(inspect_cuda('strata-dsv41.exe',target='ds'),{'sm_89':1,'sm_120':1})
        for bad in (pair,fatbin.replace('sm_86.cubin','sm_86.ptx'),fatbin.replace('sm_120.cubin','sm_120.ptx'),
                    fatbin.replace('sm_120','sm_120a'),fatbin+'\nstrata.4.sm_89.cubin'):
            with patch('subprocess.check_output',return_value=bad), self.assertRaises(ValueError):
                inspect_cuda('strata.exe')

    def test_ampere_preflight_uses_cuda13_and_never_implies_deepseek_support(self):
        from tools import portable_shape_launch as launch, portable_qwen4_temporal_runtime as rt
        from tools.build_cuda_addons import ARCHS
        self.assertEqual(tuple('sm_'+cc for cc in ARCHS['sqv']),rt.NATIVE_ARCHS)
        self.assertEqual(ARCHS['ds'],('89','120'))
        model={'shape':'q4_lite','model_name':rt.MODEL,'allowed_components':[['cuda','cuda13']]}
        for arch in ('8.6','sm_86',86):
            system={'gpu':[{'arch':arch,'driver':'616.56'}],'amd':[]}
            portable=SimpleNamespace(ROOT=Path(__file__).resolve().parents[1],fingerprint=lambda _:system)
            with patch.object(launch,'temporal_files') as files:
                launch.preflight_temporal(portable,Path('.'),model,'auto')
                files.assert_called_once_with(portable.ROOT,arch='sm_86',backend='cuda',variant='cuda13')

    def test_audit_rejects_mixed_or_incomplete_video_release(self):
        import hashlib
        from tools import portable_qwen4_temporal_runtime as rt, publish_portable_release as rel
        raw=(rel.ROOT/rt.PIN).read_bytes()
        pin=json.loads(raw)
        features=dict(protocol=rt.PROTOCOL,archs=list(rt.NATIVE_ARCHS),variant='cuda13',experimental=True)
        files={(rt.RUNTIME_DIR/k).as_posix():dict(v) for k,v in pin['files'].items()}
        files[rt.PIN.as_posix()]={'sha256':hashlib.sha256(raw).hexdigest()}
        rel.audit_temporal(files,features,pin)
        with self.assertRaises(ValueError):
            rel.audit_temporal(files,dict(features,archs=['sm_89']),pin)
        files[(rt.RUNTIME_DIR/'strata.exe').as_posix()]['sha256']='0'*64
        with self.assertRaises(ValueError):
            rel.audit_temporal(files,features,pin)

    def test_optional_packager_ignores_runtime_tree_and_copies_only_pinned_files(self):
        import hashlib
        from tools import build_portable, portable_qwen4_temporal_runtime as rt
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp).resolve(); source=base/'source'; target=base/'out'
            (source/rt.RUNTIME_DIR).mkdir(parents=True)
            (source/rt.PIN).parent.mkdir()
            approved={'strata.exe':b'language', 'strata-vision.exe':b'vision'}
            pin={'protocol':rt.PROTOCOL,'geometry':'q4_lite','variant':'cuda13','vision_backend':'cpu','archs':['sm_86','sm_89','sm_120'],'files':{
                name:{'size':len(data),'sha256':hashlib.sha256(data).hexdigest()} for name,data in approved.items()}}
            (source/rt.PIN).write_text(json.dumps(pin),encoding='utf8')
            for name,data in approved.items(): (source/rt.RUNTIME_DIR/name).write_bytes(data)
            (source/rt.RUNTIME_DIR/'extra-model.gguf').write_bytes(b'GGUF excluded')
            (source/'runtime'/'ordinary.txt').write_text('retained',encoding='utf8')
            with patch.object(build_portable,'ROOT',source), patch.object(build_portable,'TARGET',target):
                build_portable.copy_tree('runtime',build_portable.runtime_ignore)
            self.assertEqual({p.name for p in (target/'runtime').iterdir()},{'ordinary.txt'})
            features=rt.stage_for_package(source,target)
            self.assertEqual(features,{'protocol':'qwen4-sqv1','archs':['sm_86','sm_89','sm_120'],'variant':'cuda13','experimental':True})
            self.assertEqual({p.name:p.read_bytes() for p in (target/rt.RUNTIME_DIR).iterdir()},approved)
            self.assertEqual((target/rt.PIN).read_bytes(),(source/rt.PIN).read_bytes())
            with self.assertRaisesRegex(ValueError,'does not match'):rt.files(target,arch='sm_75',backend='cuda',variant='cuda13')
            for arch in ('sm_86','sm_89','sm_120'):
                self.assertEqual(rt.files(target,arch=arch,backend='cuda',variant='cuda13')[0].name,'strata.exe')
            for backend,variant in [('cuda','cuda12'), ('hip','cuda13')]:
                with self.assertRaisesRegex(ValueError,'does not match'):
                    rt.files(target,arch='sm_120',backend=backend,variant=variant)
            with self.assertRaisesRegex(ValueError,'fresh'):rt.stage_for_package(source,target)
            for archs in (['sm_89'],['sm_89','sm_120'],['sm_89','sm_120','sm_86'],'sm_89,sm_120'):
                (target/rt.PIN).write_text(json.dumps(dict(pin,archs=archs)),encoding='utf8')
                with self.assertRaisesRegex(ValueError,'SQV1'):
                    rt.files(target,arch='sm_120',backend='cuda',variant='cuda13')
            (source/rt.RUNTIME_DIR/'strata.exe').write_bytes(b'mismatch')
            fresh=base/'rejected'
            with self.assertRaisesRegex(ValueError,'SHA256 mismatch'):rt.stage_for_package(source,fresh)
            self.assertFalse(fresh.exists())

class ManagedQwen4(unittest.TestCase):
    def test_managed_shape_uses_same_builder_without_selecting_web_model(self):
        from tools import managed_config, portable_shape_launch
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp).resolve(); root=directory/'pkg'; root.mkdir()
            data=directory/'weights'; data.mkdir()
            output=directory/'profile/service.json'
            model={'family':'qwen4-35b-a3b','t8_shape_engine':True,
                   'model_name':'qwen4-35b-a3b-openuncensored-q4_k_m'}
            web=root/'portable-settings.json'; web.write_bytes(b'that file is not touched')
            cfg={'t8_runtime':'strata-0.2.26','lib_dirs':[str(root/'signed')],
                 'cwd':str(root/'vendor/terminal'),'args':['--max-context','4096','--vision','--qwen4-video'],
                 'vision':{'qwen4_temporal':True}}
            argv=['managed_config','--data-dir',str(data),'--output',str(output),
                  '--vision','cpu','--context','4096','--qwen4-temporal']
            portable=managed_config.portable
            with patch.object(sys,'argv',argv), patch.object(portable,'ROOT',root), patch.object(portable,'STATE',web), \
                 patch.object(portable,'environment_check'),patch.object(portable,'isolate_setup'), \
                 patch.object(portable,'model_delivery',return_value=model), \
                 patch.object(portable,'read_state',side_effect=AssertionError('Do not consult web model state')), \
                 patch.object(portable_shape_launch,'build_shape_config',return_value=cfg) as build:
                self.assertEqual(managed_config.main(),0)
                build.assert_called_once_with(portable,data,model,4096,None,'cpu',None,True,None)
            staged=json.loads(output.read_bytes())
            self.assertEqual(staged['managed_server_entry'],'tools/portable_modern_server.py')
            self.assertEqual(staged['cwd'],str(root/'vendor/terminal'))
            self.assertEqual(staged['args'],['--max-context','4096','--vision','--qwen4-video'])
            self.assertEqual(staged['lib_dirs'],[str(root/'signed')])
            self.assertEqual(staged['host'],'127.0.0.1')
            self.assertEqual(staged['parallel'],1)
            self.assertEqual(web.read_bytes(),b'that file is not touched')


if __name__=='__main__':unittest.main()
