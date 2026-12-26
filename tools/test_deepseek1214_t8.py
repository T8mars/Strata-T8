"""Small protocol and import fixtures. Never fetch weights or allocate an engine."""
import json
import hashlib
import http.client
import io
import struct
import tempfile
from pathlib import Path
import unittest
import os
import sys
import contextlib
from unittest.mock import patch
from tools import portable_deepseek as ds
from tools import prepare_deepseek1214 as prep
from tools import portable_download_1214 as download
from tools.dsv41.vision_1214 import emit
from serve.deepseek1214 import render, literal_spans

ROOT=Path(__file__).resolve().parents[1]


class Pack(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d=self.d=Path(tmp.name).resolve()
        (d/'tokenizer').mkdir()
        for n in ['engram.bin','tokenizer/vocab.json','tokenizer/token_type.json','tokenizer/tokenizer.json','tokenizer/merges.txt']:
            (d/n).write_bytes(b'fixture')
        (d/'tokenizer/chat_template.jinja').write_bytes((ROOT/'data/deepseek1214.jinja').read_bytes())
        (d/'ds4.txt').write_text('hidden_size 5120\nnum_hidden_layers 40\nvocab_size 129280\nmodel_dir '+str(d)+'\n')
        self.w=d/'model-1214.gguf'
        self.w.write_bytes(b'GGUF'+bytes(512))
        keys=['embed.weight','head.weight','norm.weight','layers.1.engram.embed.weight','layers.14.engram.embed.weight']
        keys.extend(f'layers.{i}.attn_norm.weight' for i in range(40))
        (d/'tensors.txt').write_text('file 0 '+self.w.name+'\n'+''.join(
            f't {key} F32 0 {4+4*i} 4 1\n' for i,key in enumerate(keys)))

    def issue(self,provider='OpenUncensored'):
        prep.receipt(self.d,prep.CATALOG[provider],{self.w})

    def test_move_native_pack_and_optional_sidecars(self):
        import portable, shutil
        from serve import portable_ui
        d=self.d
        weights=d/'weights'
        weights.mkdir()
        main=self.w.rename(weights/'OpenUncensored-1214.gguf')
        tables=[weights/f'model-000{i}-of-00048.safetensors' for i in (47,48)]
        draft=d/'draft/dspark.bin'
        vision=d/'vision/vision.bin'
        for f in [*tables, draft, vision]:
            f.parent.mkdir(exist_ok=True)
            f.write_bytes(b'fixture'*100)
        geo=(d/'ds4.txt').read_text().replace('model_dir '+str(d),'model_dir '+str(weights))
        geo+='vision.num_hidden_layers 32\nimage_token_id 1\ndspark_block_size 5\ncompress_ratios '+','.join(['0']*43)+'\n'
        (d/'ds4.txt').write_text(geo,encoding='utf8')
        raw=(d/'tensors.txt').read_text().splitlines()[1:]
        lines=['file 0 '+main.name,'file 1 '+tables[0].name,'file 2 '+tables[1].name,
               'file 3 ../draft/dspark.bin','file 4 ../vision/vision.bin']
        lines += [t.replace('F32 0 ', 'F32 1 ') if 'layers.1.engram' in t else
                  t.replace('F32 0 ', 'F32 2 ') if 'layers.14.engram' in t else t for t in raw]
        lines += [f't mtp.{i}.attn.wq_a.weight F32 3 0 4 1' for i in range(3)]
        lines += ['t mtp.0.main_proj.weight F32 3 0 4 1','t vision.t F32 4 0 4 1',
                  't aligner.t F32 4 0 4 1','t layers.1.ffn.gate.bias_vl F32 4 0 4 1']
        (d/'tensors.txt').write_text('\n'.join(lines)+'\n')
        prep.receipt(d,prep.CATALOG['OpenUncensored'],{main,*tables,draft,vision})
        with tempfile.TemporaryDirectory() as temp:
            moved=Path(temp).resolve()/'其他盘 1214'
            shutil.copytree(d,moved)
            app=Path(temp).resolve()/'app'
            (app/'engine-dsv41').mkdir(parents=True)
            (app/'engine-dsv41/strata-dsv41.exe').touch()
            original=ds.pack_digest(moved)
            gguf=moved/'weights'/main.name
            with patch.object(portable,'ROOT',app), patch.object(ds,'check_hardware',return_value={'arch':89}):
                for selected in (moved,gguf.parent,gguf):
                    self.assertEqual(ds.selected_root(selected),moved)
                    self.assertEqual(portable_ui.model_summary(str(selected),portable)['path'],str(moved))
                extra=gguf.with_name('unrelated.gguf')
                extra.touch()
                self.assertNotEqual(ds.selected_root(extra),moved)
                self.assertFalse(ds._cache(app).exists())
                prev=None
                for missing in ((),('draft',),('vision',),('vision','draft')):
                    for part in missing:(moved/part).rename(moved/(part+'.saved'))
                    model=ds.inspect_pack(moved)
                    self.assertEqual(model['vision_available'],'vision' not in missing)
                    self.assertEqual(model['dspark_available'],'draft' not in missing)
                    self.assertTrue(all(Path(f['file']).is_relative_to(moved) for f in model['files']))
                    _,cfg=ds.build_config(portable,gguf,vision='gpu' if model['vision_available'] else 'no',speed='full')
                    self.assertTrue(ds.matches_config(model,cfg))
                    if prev:self.assertFalse(ds.matches_config(model,prev))
                    prev=cfg
                    view=Path(ds._option(cfg['args'],'--pack'))
                    self.assertIn(str(moved/'weights'),(view/'ds4.txt').read_text('utf8'))
                    header=(view/'tensors.txt').read_text('utf8')
                    self.assertEqual(sum(line.startswith('file ') for line in header.splitlines()),5-len(missing))
                    if missing==('draft',):
                        self.assertIn('file 3 ../vision/vision.bin',header)
                        self.assertIn('t vision.t F32 3 ',header)
                    self.assertEqual(ds.pack_digest(moved),original)
                    for part in missing:(moved/(part+'.saved')).rename(moved/part)
                for f in [main,*tables]:
                    copy=moved/'weights'/f.name
                    copy.unlink()
                    with self.assertRaisesRegex(RuntimeError,f.name):ds.inspect_pack(moved)
                    shutil.copy2(f,copy)
                (moved/'vision/vision.bin').write_bytes(b'wrong')
                with self.assertRaisesRegex(RuntimeError,'pack changed'):ds.inspect_pack(moved)

    def test_exact_source_and_distinct_names(self):
        with self.assertRaisesRegex(RuntimeError,'verify source'):ds.inspect_pack(self.d)
        self.issue()
        self.assertEqual(ds.inspect_pack(self.d)['model_name'],'deepseek-v4.1-flash-1214-openuncensored')
        self.issue('deepseek-ai')
        self.assertEqual(ds.inspect_pack(self.d)['model_name'],'deepseek-v4.1-flash-1214')

    def test_1214_profiles_do_not_reuse_other_release_or_path(self):
        self.issue()
        m = ds.inspect_pack(self.d)
        cfg = dict(arch='deepseek41', model_name=m['model_name'], deepseek_release='1214',
                   args=['--pack',str(self.d)],tokenizer=str(self.d/'tokenizer'))
        self.assertTrue(ds.matches_config(m,cfg))
        self.assertTrue(ds.matches_config(m,dict(cfg,args=['--pack='+str(self.d)])))
        for bad in (dict(model_name='deepseek-v4.1-flash-1017'),dict(deepseek_release='1017'),
                    dict(tokenizer='other'),dict(args=['--pack']),dict(args=['--pack','old']),
                    dict(args=cfg['args']*2),dict(arch='qwen')):
            self.assertFalse(ds.matches_config(m,{**cfg,**bad}),bad)

    def test_vision_defaults_match_reimport_with_mixed_flag_spellings(self):
        import portable
        from serve import portable_ui as ui
        self.issue()
        app = self.d/'app'
        (app/'engine-dsv41').mkdir(parents=True)
        (app/'engine-dsv41/strata-dsv41.exe').touch()
        (app/'meta.json').write_text('{"version":"fixture"}')
        model = dict(ds.inspect_pack(self.d), vision_available=True)
        with (patch.object(portable, 'ROOT', app), patch.object(portable, 'STATE', app/'portable-settings.json'),
              patch.object(ds, 'check_hardware'), patch.object(ds, 'inspect_pack', return_value=model)):
            setup = ui.ModelSetup(app)
            setup.model = model
            setup.backend_port = 8182
            path, base = ds.build_config(portable, self.d, 8192, vision='no')
            self.assertEqual(path.name, ds.profile_name(self.d, '1214', model['model_name']))
            setup.current_config = path
            for args, expected in [(['--vision=on'], 'on'), (['--vision','on','--vision=off'], 'off'),
                                   (['--vision=off','--vision','on'], 'on'), ([], 'off')]:
                with self.subTest(args=args):
                    portable.save_json(path, dict(base, args=args))
                    self.assertEqual(setup.defaults()['vision'], 'gpu' if expected == 'on' else 'no')
                    _, updated = ds.build_config(portable, self.d, 8192)
                    self.assertEqual(ds._option(updated['args'], '--vision'), expected)
                    self.assertEqual(sum(a.partition('=')[0]=='--vision' for a in updated['args']), 1)

    def test_light3_preload_is_opt_in_reversible_and_specific_to_this_pack(self):
        import portable
        from serve import portable_ui as ui
        self.issue()
        app = self.d/'app'
        (app/'engine-dsv41').mkdir(parents=True)
        (app/'engine-dsv41/strata-dsv41.exe').touch()
        seed = app/ds.TURBO_PROFILE
        seed.parent.mkdir()
        seed.write_bytes((ROOT/ds.TURBO_PROFILE).read_bytes())
        model = dict(ds.inspect_pack(self.d), dspark_available=True, vision_available=True)
        with patch.object(portable,'ROOT',app), patch.object(ds,'check_hardware'), \
                patch.object(ds,'inspect_pack',return_value=model):
            def build(speed=None):
                return ds.build_config(portable,self.d,8192,vision='gpu',speed=speed)
            path,base = build()
            self.assertEqual(ds.saved_speed(base['args']),'full')
            base['args']+=['--cpu-threads','9']
            portable.save_json(path,base)
            _,cfg = build('light3')
            for _ in range(2):
                args=cfg['args']
                self.assertEqual(ds.saved_speed(args),'light3')
                self.assertEqual(ds._option(args,'--experts'),'3')
                self.assertEqual(ds._option(args,'--vision'),'on')
                self.assertEqual(args.count('--profile-readonly'),1)
                self.assertEqual(args.count('--expert-profile'),1)
                self.assertEqual(ds._option(args,'--cpu-threads'),'9')
                portable.save_json(path,cfg)
                _,cfg=build()
            self.assertTrue(ds.matches_config(model,cfg))
            _,txt=ds.build_config(portable,self.d,8192,vision='no')
            self.assertEqual(ds._option(txt['args'],'--experts'),'3')
            self.assertEqual(ds.saved_speed(txt['args']),'light3')
            self.assertTrue(ds.matches_config(model,txt))
            self.assertTrue(ds.matches_config(model,dict(txt,args=ds.set_option(txt['args'],'--vision','on'))))
            for mode in ('dspark','full','faster'):
                _,normal=build(mode)
                self.assertEqual(ds.saved_speed(normal['args']),mode)
                self.assertNotIn('--profile-readonly',normal['args'])
                self.assertNotIn('--expert-profile',normal['args'])
            setup=ui.ModelSetup.__new__(ui.ModelSetup)
            setup.root=app
            setup.portable=portable
            request={'path':str(self.d),'speed':'light3','vision':'gpu'}
            with patch.object(ui,'model_summary',return_value=dict(model,path=str(self.d),
                                                                   text_only=False,turbo_available=True)):
                self.assertEqual(setup._options(request)[0]['speed'],'light3')
                with self.assertRaises(ui.SetupError): setup._options(dict(request,speed=['light3']))
                seed.write_bytes(bytes(40*384*4))
                with self.assertRaises(ui.SetupError): setup._options(request)
                with self.assertRaisesRegex(RuntimeError,'路由'): build('light3')
                self.assertEqual(ds.saved_speed(build('full')[1]['args']),'full')
            model['model_name']='deepseek-v4.1-flash-1214'
            with self.assertRaisesRegex(RuntimeError,'OpenUncensored'):build('light3')
            model['dspark_available']=False
            with self.assertRaisesRegex(RuntimeError,'DSpark'):build('light3')

    def test_reduced_roundtrip_and_vision(self):
        import portable
        from serve import portable_ui as ui
        self.issue()
        app = self.d/'app'
        stock = app/'engine-dsv41/strata-dsv41.exe'
        stock.parent.mkdir(parents=True)
        stock.touch()
        profile = app/ds.TURBO_PROFILE
        profile.parent.mkdir()
        profile.write_bytes((ROOT/ds.TURBO_PROFILE).read_bytes())
        m = dict(ds.inspect_pack(self.d), dspark_available=True, vision_available=True)
        setup = ui.ModelSetup.__new__(ui.ModelSetup)
        setup.root, setup.portable = app, portable
        with patch.object(portable,'ROOT',app), patch.object(ds,'check_hardware'), \
                patch.object(ds,'inspect_pack',return_value=m), \
                patch.object(ui,'model_summary',return_value=dict(m,path=str(self.d),text_only=False,turbo_available=True)):
            def build(speed=None, vision=None):
                return ds.build_config(portable,self.d,8192,vision=vision,speed=speed)
            path, original = build('light3','gpu')
            original['args'] += ['--cpu-threads','9']
            portable.save_json(path,original)
            self.assertEqual(ds.saved_speed(build(None,'no')[1]['args']), 'light3')
            for speed,k in [('balance4','4'),('light3','3')]:
                req = dict(path=str(self.d),speed=speed,vision='no')
                self.assertEqual(setup._options(req)[0]['speed'], speed)
                if speed=='balance4':
                    with self.assertRaises(ui.SetupError):setup._options(dict(req,vision='gpu'))
                else:
                    self.assertEqual(setup._options(dict(req,vision='gpu'))[0]['speed'],'light3')
                _, cfg = build(speed,'no')
                portable.save_json(path,cfg)
                for _ in range(2):
                    _, saved = build()
                    a = saved['args']
                    self.assertEqual(Path(saved['exe']), stock)
                    self.assertEqual(ds.saved_speed(a), speed)
                    self.assertEqual(ds._option(a,'--experts'), k)
                    self.assertEqual(ds._option(a,'--dspark'), 'on')
                    self.assertEqual(ds._option(a,'--vision'), 'off')
                    self.assertEqual(ds._option(a,'--cpu-threads'), '9')
                    self.assertTrue(ds.matches_config(m,saved))
                    self.assertNotIn('--t8-sprint', a)
                    ds.check_saved_speed(portable,saved)
                    portable.save_json(path,saved)
                for bad in [dict(exe=str(app/ds.SPRINT_ENGINE)),dict(args=a+['--experts='+k]),
                            dict(args=a+['--experts=5']), dict(args=a+['--dspark=none']),
                            dict(args=a+['--expert-profile=mine.bin']),
                            dict(args=['--expert-profile='+ds.QUALITY_PROFILE, '--dspark=none']),
                            dict(args=[v for v in a if v != '--profile-readonly'])]:
                    self.assertFalse(ds.matches_config(m,{**cfg,**bad}))
                    with self.assertRaises(RuntimeError):ds.check_saved_speed(portable,{**cfg,**bad})
                if speed=='balance4':
                    with self.assertRaises(RuntimeError):build(speed,'gpu')
                else:
                    self.assertEqual(ds._option(build(speed,'gpu')[1]['args'],'--experts'),'3')
                self.assertEqual(ds.saved_speed(build('light3','gpu')[1]['args']),'light3')
                self.assertEqual(ds.saved_speed(build('light3','no')[1]['args']),'light3')
                self.assertNotIn('--expert-profile',build('full','no')[1]['args'])
            m['model_name']='deepseek-v4.1-flash-1214'
            with self.assertRaisesRegex(RuntimeError,'OpenUncensored'):build('balance4','no')
            m['dspark_available']=False
            with self.assertRaisesRegex(RuntimeError,'DSpark'):build('light3','no')

    def test_removed_speeds_are_blocked_and_saved_two_is_upgraded(self):
        import portable
        from serve import portable_ui as ui
        self.issue()
        app = self.d/'app'
        engine = app/'engine-dsv41/strata-dsv41.exe'
        engine.parent.mkdir(parents=True)
        engine.touch()
        model = dict(ds.inspect_pack(self.d), dspark_available=True, vision_available=True)
        setup = ui.ModelSetup.__new__(ui.ModelSetup)
        setup.portable, setup.root = portable, app
        self.assertEqual(min(v[0] for v in ds.SPEEDS.values()),3)
        with patch.object(portable,'ROOT',app), patch.object(ds,'check_hardware'), \
                patch.object(ds,'inspect_pack',return_value=model), \
                patch.object(ui,'model_summary',return_value=dict(model,path=str(self.d),turbo_available=True)):
            for removed in ('sprint','turbo'):
                self.assertNotIn(removed, ds.SPEEDS)
                with self.assertRaises(RuntimeError):
                    ds.build_config(portable,self.d,vision='no',speed=removed)
                with self.assertRaises(ui.SetupError):
                    setup._options(dict(path=str(self.d),vision='no',speed=removed))
            path, base=ds.build_config(portable,self.d,vision='no',speed='full')
            self.assertIs(ds.upgrade_retired(base,app),base)
            for flags in [['--experts','2'],['--experts=2','--t8-sprint'],
                          ['--experts=02','--experts=6'],['--t8-sprint','--experts','6']]:
                args = ds.set_option(base['args'],'--dspark','on') + flags + [
                    '--expert-profile',ds.TURBO_PROFILE,'--profile-readonly','--cpu-threads','9']
                old=dict(base,args=args,exe=str(app/ds.SPRINT_ENGINE),port=18222)
                self.assertEqual(ds.saved_speed(args),'full')
                self.assertFalse(ds.matches_config(model, old))
                with self.assertRaises(RuntimeError):ds.check_saved_speed(portable,old)
                with self.assertRaises(RuntimeError):ds.launch_1214(args,{})
                portable.save_json(path,old)
                for cfg in [ds.upgrade_retired(old,app),ds.build_config(portable,self.d)[1]]:
                    a=cfg['args']
                    self.assertEqual(Path(cfg['exe']),engine)
                    self.assertEqual(ds._option(a,'--experts'),'6')
                    self.assertEqual(a.count('--experts'),1)
                    self.assertEqual(ds._option(a,'--dspark'),'none')
                    self.assertEqual(ds._option(a,'--cpu-threads'),'9')
                    self.assertNotIn('--t8-sprint',a)
                    self.assertNotIn(ds.TURBO_PROFILE,a)
                    self.assertNotIn('--profile-readonly',a)
                    self.assertEqual(cfg['port'],18222)
                    self.assertTrue(ds.matches_config(model,cfg))
                    ds.check_saved_speed(portable,cfg)
                self.assertTrue(ds.retired_speed(old['args']))
                self.assertEqual(portable.read_config(path),old)

    def test_quality_binary_still_checked_on_ada_and_blackwell(self):
        app = self.d/'app'
        binary = app/ds.SPRINT_ENGINE
        binary.parent.mkdir(parents=True)
        with patch.object(ds,'SPRINT_SHA256',hashlib.sha256(b'test').hexdigest()):
            with self.assertRaises(RuntimeError):ds.check_sprint_engine(app,{'arch':89})
            binary.write_bytes(b'test')
            for arch in (89, 120, '120', '12.0', 'sm_120'):
                self.assertEqual(ds.check_sprint_engine(app,{'arch':arch}),binary)
            with self.assertRaises(RuntimeError):ds.check_sprint_engine(app,{'arch':86})
            binary.write_bytes(b'damaged')
            with self.assertRaises(RuntimeError):ds.check_sprint_engine(app,{'arch':120})

    def test_1214_cache_guard_rechecked_on_load(self):
        args = ['--experts','6','--dspark','on','--t8-quality']
        env = {'T8_DS1214_BOUND_STORE':'1'}
        with patch.object(ds, 'available_store_bytes', side_effect=[n*10**9 for n in (123, 108, 58, 27, 26, 430)]):
            for expected in ('83','68','35','4'):
                actual, child = ds.guard_store(args, env)
                self.assertEqual(actual, args+['--ssd-cache', expected])
                self.assertEqual(child, env)
            with self.assertRaisesRegex(RuntimeError, '27 GB'):
                ds.guard_store(args, env)
            self.assertEqual(ds.guard_store(args, env), (args, env))
        self.assertNotIn('--ssd-cache',args)

    def test_quality_tiny_cap_defaults_across_apis(self):
        from serve.server import Service
        svc = Service.__new__(Service)
        svc.shared = {}
        svc.t8_quality = svc.t8_default_effort = True
        svc.config_effort = "high"
        svc.reasoning_budget_configured = False
        req = {"max_tokens": 16}
        self.assertEqual(svc.with_shared(req, "openai")["reasoning_effort"], "none")
        self.assertEqual(svc.with_shared(req, "anthropic")["thinking"]["type"], "disabled")
        self.assertEqual(svc.effort_default({"max_output_tokens": 8}, "responses"), "none")
        self.assertEqual(svc.effort_default({"max_completion_tokens": 47}), "none")
        self.assertEqual(svc.effort_default({**req, "max_completion_tokens": 100}), "high")
        self.assertEqual(req, {"max_tokens": 16})
        for cap in (None, -1, 0, 48, 128, True, "bad"):
            self.assertEqual(svc.effort_default({"max_tokens": cap}), "high")
        svc.shared = {"max_tokens": 16}
        self.assertEqual(svc.effort_default({}, "responses"), "none")
        self.assertEqual(svc.with_shared({}, "openai")["reasoning_effort"], "none")

    def test_quality_tiny_cap_respects_user_choices(self):
        from serve.server import Service
        svc = Service.__new__(Service)
        svc.shared = {}
        svc.t8_quality = svc.t8_default_effort = True
        svc.config_effort = "high"
        svc.reasoning_budget_configured = False
        req = {"max_tokens": 16}
        for extra in ({"reasoning_effort":"high"}, {"reasoning":{"effort":"high"}},
                      {"chat_template_kwargs":{"enable_thinking":True}}):
            self.assertEqual(svc.with_shared({**req, **extra}, "openai"), {**req, **extra})
        for extra in ({"thinking":{"type":"enabled"}}, {"output_config":{"effort":"high"}}):
            self.assertEqual(svc.with_shared({**req, **extra}, "anthropic"), {**req, **extra})
        for key in ("thinking_budget_tokens", "reasoning_budget_tokens"):
            self.assertEqual(svc.effort_default({**req, key: 6}), "high")
        svc.reasoning_budget_configured = True
        self.assertEqual(svc.effort_default(req), "high")
        svc.reasoning_budget_configured = False
        svc.shared = {"reasoning_effort":"medium"}
        self.assertEqual(svc.effort_default(req), "medium")
        svc.shared = {}
        svc.t8_default_effort = False
        self.assertEqual(svc.effort_default(req), "high")

    def test_quality_explicit_thinking_leaves_room_for_visible_answer(self):
        from serve.server import REASONING_CLOSE
        from serve.test_server import ThinkingBudget, ThinkingEngine
        case = ThinkingBudget()
        case.setUp()
        self.addCleanup(case.tearDown)
        case.svc.t8_quality = True
        code, b = case.openai(reasoning_effort="high", reasoning_budget_tokens=20, max_tokens=52)
        self.assertEqual(code, 200, b)
        choice = b["choices"][0]
        self.assertEqual(choice["message"]["content"], ThinkingEngine.ANSWER)
        self.assertIn(ThinkingEngine.THOUGHT[:20], choice["message"]["reasoning_content"])
        self.assertLessEqual(b["usage"]["completion_tokens"], 52)
        self.assertEqual(len(case.engine.prompts), 2)
        self.assertTrue(case.tok.decode(case.engine.prompts[1]).endswith(REASONING_CLOSE))

    def test_quality_short_greedy_text_only(self):
        from serve.server import StrataEngine
        from types import SimpleNamespace
        import queue
        import threading

        def line(cap, temp=0, flag='--t8-quality', image=None):
            e = StrataEngine.__new__(StrataEngine)
            e.proc = SimpleNamespace(stdin=io.StringIO(), poll=lambda: None)
            e.spawn = ('engine',[flag],None,None,None)
            e.lines = queue.Queue()
            e.can_stop = False
            e.max_context = 8192
            e.lines.put('DONE 1 1 1 1 stop 0 0 0')
            list(e.generate([1],cap,{'temperature':temp},threading.Event(),embeddings=image))
            return e.proc.stdin.getvalue()

        self.assertEqual(line(64),'GEN 64 spec=0 1\n')
        for head in (line(65),line(64,0.7),line(1,flag='--t8-sprint'),
                     line(1,flag='--pack'),line(5,image='1:some-embedding')):
            self.assertNotIn('spec=',head)

    def test_1214_quality_launch_defaults_are_transient(self):
        args = ['--experts','6','--dspark','on','--t8-quality']
        with patch.object(ds,'available_store_bytes',return_value=120*10**9), patch.object(ds.os,'cpu_count',return_value=28):
            tuned, _ = ds.launch_1214(args, {})
            self.assertEqual(ds._option(tuned,'--ssd-policy'),'lru')
            self.assertEqual(ds._option(tuned,'--reserve-mib'),'1250')
            self.assertEqual(ds._option(tuned,'--cpu-threads'),'16')
            self.assertEqual(ds._option(tuned,'--experts'),'6')
            explicit = args + ['--ssd-policy','reuse']
            custom, _ = ds.launch_1214(explicit, {})
            self.assertEqual(ds._option(custom,'--ssd-policy'),'reuse')
            self.assertEqual(custom.count('--ssd-policy'),1)
            existing = args+['--ssd-policy','lfu','--reserve-mib','1500','--cpu-threads','10']
            self.assertEqual(ds.launch_1214(existing,{})[0],existing+['--ssd-cache','80'])
            for prior in (args[:-1],['--experts','3']):
                self.assertEqual(ds.launch_1214(prior,{})[0],prior+['--ssd-cache','80'])
            with patch.object(ds.os,'cpu_count',return_value=8):
                self.assertIsNone(ds._option(ds.launch_1214(args,{})[0],'--cpu-threads'))
            self.assertEqual(args, ['--experts','6','--dspark','on','--t8-quality'])

    def test_1214_cache_guard_preserves_limits_and_inputs(self):
        original = ['--ssd-cache','120','--experts','6']
        env = {'DS4_STORE_GB':'128','X':'1'}
        with patch.object(ds, 'available_store_bytes', return_value=120*10**9):
            args, child = ds.guard_store(original, env)
            self.assertEqual(args, ['--experts','6','--ssd-cache','80'])
            self.assertEqual(child, {'X':'1'})
            self.assertEqual(env['DS4_STORE_GB'],'128')
            self.assertEqual(original[1],'120')
            for size in ('0','64','79.5'):
                tight = ['--experts','6','--ssd-cache',size]
                self.assertEqual(ds.guard_store(tight,{}),(tight,{}))
            for bad in ('nan','inf','x'):
                with self.assertRaisesRegex(RuntimeError, '缓存'):
                    ds.guard_store(original,{'DS4_STORE_GB':bad})

    def test_quality_strict_routes_and_switches(self):
        import portable
        from serve import portable_ui as ui
        self.issue()
        app = self.d/'app'
        engine = app/'engine-dsv41/strata-dsv41.exe'
        local = app/ds.SPRINT_ENGINE
        for p in (engine, local, app/ds.QUALITY_PROFILE):
            p.parent.mkdir(exist_ok=True,parents=True)
        engine.touch()
        local.write_bytes(b'test')
        for n in (ds.TURBO_PROFILE,ds.QUALITY_PROFILE):
            (app/n).write_bytes((ROOT/n).read_bytes())
        model = dict(ds.inspect_pack(self.d), dspark_available=True, vision_available=True)
        with patch.object(portable, 'ROOT', app), patch.object(ds,'inspect_pack',return_value=model), \
                patch.object(ds,'check_hardware',return_value={'arch':120}), \
                patch.object(ds,'SPRINT_SHA256',hashlib.sha256(b'test').hexdigest()):
            def build(speed,vision='no'):
                return ds.build_config(portable,self.d,8192,vision=vision,speed=speed)
            path,old=build('light3')
            portable.save_json(path,old)
            _,q=build('quality')
            self.assertEqual(q['reasoning_effort'],'high')
            self.assertEqual(Path(q['exe']),local)
            self.assertTrue(ds.matches_config(model,q))
            self.assertNotIn('--t8-sprint',q['args'])
            self.assertEqual(ds._option(q['args'],'--experts'),'6')
            self.assertEqual(ds._option(q['args'],'--expert-profile'),ds.QUALITY_PROFILE)
            self.assertEqual(ds.saved_speed(q['args']),'quality')
            ds.check_saved_speed(portable,q)
            portable.save_json(path,q)
            _,again=build(None)
            self.assertTrue(ds.matches_config(model,again))
            self.assertCountEqual(again['args'],q['args'])
            for extra in (['--t8-sprint'],['--experts','2'],['--experts=6'],['--expert-profile',ds.TURBO_PROFILE],
                          ['--dspark=none'],['--vision','on'],['--parallel','3']):
                bad=dict(q,args=q['args']+extra)
                self.assertFalse(ds.matches_config(model,bad))
                with self.assertRaises(RuntimeError):
                    ds.check_saved_speed(portable,bad)
            with patch.dict(os.environ,{'STRATA_DS4_RAM_SKIP_W':'0.15'}):
                with self.assertRaisesRegex(RuntimeError,'RAM_SKIP'):
                    build('quality')
            with self.assertRaisesRegex(RuntimeError,'仅支持文本'):
                build('quality','gpu')
            for mode in ('light3','balance4','full','dspark','faster'):
                _,cfg=build(mode)
                self.assertEqual(ds.saved_speed(cfg['args']),mode)
                self.assertNotIn('--t8-quality',cfg['args'])
                self.assertNotIn(ds.QUALITY_PROFILE,cfg['args'])
                self.assertNotIn('reasoning_effort',cfg)
            portable.save_json(path,dict(q,reasoning_effort='low'))
            self.assertEqual(build('full')[1]['reasoning_effort'],'low')
            setup=ui.ModelSetup.__new__(ui.ModelSetup)
            setup.portable,setup.root=portable,app
            request=dict(path=str(self.d),speed='quality',vision='no')
            with patch.object(ui,'model_summary',return_value=dict(model,path=str(self.d),text_only=False,
                                                                  turbo_available=True,quality_available=True)):
                self.assertEqual(setup._options(request)[0]['speed'],'quality')
                (app/ds.QUALITY_PROFILE).write_bytes((ROOT/ds.TURBO_PROFILE).read_bytes())
                with self.assertRaises(ui.SetupError):
                    setup._options(request)
                with self.assertRaisesRegex(RuntimeError,'六专家'):
                    ds.check_saved_speed(portable,q)
            model['dspark_available']=False
            with self.assertRaisesRegex(RuntimeError,'DSpark'):
                build('quality')

    def test_turbo_keeps_existing_expert_prefs(self):
        args=['--profile-readonly','--cpu-threads','8']
        saved=list(args)
        ds._speed_profile(args,'light3',ROOT)
        ds._speed_profile(args,'full',ROOT)
        self.assertEqual(args,saved)
        with self.assertRaisesRegex(RuntimeError,'expert-profile'):
            ds._speed_profile(['--expert-profile=mine.bin'],'light3',ROOT)
        eq=['--expert-profile='+ds.TURBO_PROFILE,'--profile-readonly','--experts=2','--dspark=on']
        self.assertEqual(ds.saved_speed(eq),'full')
        ds._speed_profile(eq,'full',ROOT)
        self.assertEqual(eq,['--experts=2','--dspark=on'])

    def test_headless_visionready_does_not_attach_qwen_or_lose_ds_vision(self):
        import portable
        with (self.d/'ds4.txt').open('a') as stream:
            stream.write('vision.num_hidden_layers 33\nimage_token_id 129264\n')
        with (self.d/'tensors.txt').open('a') as stream:
            stream.write('t vision.test F32 0 256 4 1\nt aligner.test F32 0 260 4 1\n')
        self.issue()
        app = self.d/'app'
        (app/'engine-dsv41').mkdir(parents=True)
        (app/'engine-dsv41/strata-dsv41.exe').touch()
        (app/'vision/weights').mkdir(parents=True)
        (app/'vision/catalog.json').write_text('{"file":"test"}')
        (app/'vision/weights/test').touch()
        with contextlib.ExitStack() as stack:
            stack.callback(os.chdir,Path.cwd())
            stack.enter_context(patch.object(portable,'ROOT',app))
            stack.enter_context(patch.object(portable,'STATE',app/'portable-settings.json'))
            stack.enter_context(patch.object(portable,'fingerprint',return_value={'version':'test'}))
            for fn in ['isolate_setup','environment_check']:
                stack.enter_context(patch.object(portable,fn))
            stack.enter_context(patch.object(ds,'check_hardware'))
            stack.enter_context(patch.object(portable.threading,'Thread'))
            attach=stack.enter_context(patch.object(portable,'attach_vision',side_effect=AssertionError('wrong reader')))
            launch=stack.enter_context(patch.object(portable.subprocess,'call',return_value=0))
            for opts,expected in ((['--vision','gpu'],'on'),(['--speed','faster'],'on'),([], 'on'),(['--vision','no'],'off')):
                with patch.object(sys,'argv',['portable.py','start','--data-dir',str(self.d),'--no-browser',*opts]):
                    self.assertEqual(portable.main(),0)
                cfgpath = portable.config_path(portable.read_state())
                profile = portable.read_config(cfgpath)
                self.assertEqual(profile['args'][profile['args'].index('--vision')+1],expected)
                self.assertTrue(ds.matches_config(ds.inspect_pack(self.d),profile))
                if '--speed' in opts:
                    profile.pop('deepseek_release')
                    profile['model_name']='deepseek-v4.1-flash-1017'
                    portable.save_json(cfgpath,profile)
            self.assertEqual(launch.call_count,4)
            attach.assert_not_called()

    def test_no_partial_template_draft_or_source_substitutions(self):
        self.issue()
        self.assertFalse(ds.inspect_pack(self.d)['dspark_available'])
        with self.assertRaisesRegex(RuntimeError,'DSpark'):ds.build_config(None,self.d,speed='dspark')
        (self.d/'tokenizer/chat_template.jinja').write_text('1017')
        with self.assertRaisesRegex(RuntimeError,'own chat template'):ds.inspect_pack(self.d)

    def test_mutated_index_refused(self):
        self.issue()
        with (self.d/'tensors.txt').open('a') as f:f.write('\n')
        with self.assertRaisesRegex(RuntimeError,'pack changed'):ds.inspect_pack(self.d)

    def test_bad_source_rejected(self):
        with self.assertRaisesRegex(ValueError,'Unverified'):prep.receipt(self.d,prep.CATALOG['deepseek-ai'],set())
        with self.assertRaises(ValueError):prep.verify(self.d,{self.w.name:[self.w.stat().st_size,'0'*64]})

    def test_inventory(self):
        weights=prep.inventory('OpenUncensored',None)
        self.assertNotIn('edit.safetensors',weights)
        self.assertEqual(len(weights),53)
        self.assertIn('tokenizer_config.json',weights)
        self.assertNotEqual(weights['model-00003-of-00048.safetensors'],prep.inventory('deepseek-ai',None)['model-00003-of-00048.safetensors'])
        self.assertEqual(len(prep.inventory('unsloth','UD-IQ2_XXS')),6)
        self.assertEqual(len(prep.inventory('peasantsmith','Maya-XS')),5)
        with self.assertRaises(ValueError):prep.inventory('OpenUncensored','UD-IQ2_XXS')

    def test_windows_ansi_diagnostic_view_preserves_utf8_pack(self):
        index=self.d/'ds4.txt'
        original='model_dir D:/测试 路径/weights\n'.encode('utf-8')
        index.write_bytes(original)
        before=ds.pack_digest(self.d)
        checked=[]
        def check(cmd,**kwargs):
            temp=Path(cmd[2])
            self.assertEqual((temp/'ds4.txt').read_bytes().decode('cp936'),original.decode('utf-8'))
            self.assertEqual((temp/'tensors.txt').read_bytes(),(self.d/'tensors.txt').read_bytes())
            self.assertEqual(set(p.name for p in temp.iterdir()),{'ds4.txt','tensors.txt'})
            checked.append(temp)
        with patch.object(prep.sys,'platform','win32'),patch.object(prep.locale,'getencoding',return_value='cp936'), \
                patch.object(prep.subprocess,'run',side_effect=check):
            prep.check_native_index(self.d/'strata-dsv41.exe',self.d)
        self.assertEqual(len(checked),1)
        self.assertFalse(checked[0].exists())
        self.assertEqual(ds.pack_digest(self.d),before)
        with self.assertRaisesRegex(ValueError,'ASCII path'):
            prep.diagnostic_bytes('D:/测试/weights','cp1252')

    def test_vision_bounds(self):
        buf=io.BytesIO()
        h=json.dumps({'vision.test':{'data_offsets':[0,4],'shape':[2],'dtype':'BF16'}}).encode()
        self.w.write_bytes(struct.pack('<Q',len(h))+h+b'abcd')
        self.assertEqual(list(emit(self.w,['vision.test'],buf))[0][3],4)
        self.assertEqual(buf.getvalue(),b'abcd')
        self.w.write_bytes(self.w.read_bytes()[:-1])
        with self.assertRaises(ValueError):list(emit(self.w,['vision.test'],buf))

    def test_shared_engram_both_entries_survive_removing_source_names(self):
        folder=self.d/'pack';folder.mkdir()
        names=[f'model-{n:05d}-of-00048.safetensors' for n in (47,48)]
        for n in names:(self.d/n).write_bytes(n.encode())
        shared=prep.link_tables(self.d,folder)
        for entry in shared:
            original=self.d/entry.name
            self.assertTrue(original.samefile(entry))
            original.unlink()
            self.assertEqual(entry.read_bytes(),entry.name.encode())

    def test_1214_raw_offsets_and_sizes(self):
        from tools.dsv41.pack_gguf import indexed_1214_table
        rows=4
        header={'layers.1.engram.embed.weight':{'dtype':'F8_E4M3','shape':[rows,256],'data_offsets':[0,1024]},
                'layers.1.engram.embed.scale':{'dtype':'F8_E8M0','shape':[rows,8],'data_offsets':[1024,1056]}}
        blob=json.dumps(header).encode()
        actual=indexed_1214_table(blob,1,rows,8+len(blob)+1056)
        self.assertEqual(actual,[('blk.1.engram_embd.weight',24,[256,4],0),
                                 ('blk.1.engram_embd_scale.weight',24,[8,4],1024)])
        with self.assertRaises(SystemExit):indexed_1214_table(blob,14,rows,9999)
        with self.assertRaises(SystemExit):indexed_1214_table(blob,1,rows,8+len(blob)+1055)
        header['layers.1.engram.embed.scale']['data_offsets']=[0,32]
        with self.assertRaises(SystemExit):indexed_1214_table(json.dumps(header).encode(),1,rows,9999)

    def test_raw_delivery_progress_is_not_integrity_or_model_identity(self):
        # Same filenames/sizes across providers. Never claim a specific variant from sizes.
        self.assertEqual({k:v[0] for k,v in prep.inventory('OpenUncensored', None).items()},
                         {k:v[0] for k,v in prep.inventory('deepseek-ai', None).items()})
        self.assertIsNone(ds.raw_progress(self.d))
        (self.d/'config.json').write_bytes((ROOT/'data/deepseek1214-config.json').read_text(encoding='utf8').encode())
        index = self.d/'model.safetensors.index.json'
        with index.open('wb') as stream:
            stream.truncate(prep.inventory('deepseek-ai',None)[index.name][0])
        part = self.d/'model-00001-of-00048.safetensors.partial'
        part.write_bytes(b'partial')
        info = ds.raw_progress(self.d)
        self.assertEqual(info['received'], index.stat().st_size + 7 + (self.d/'config.json').stat().st_size)
        self.assertEqual(info['shards'],0)
        self.assertFalse(info['sizes_complete'])
        self.assertNotIn('OpenUncensored', info['message'])
        self.assertNotIn('api_model_id',info)
        (self.d/'config.json').write_bytes(b'{}')
        self.assertIsNone(ds.raw_progress(self.d))

    def test_raw_notice_requires_matching_indexed_hardlinks_and_receipt(self):
        # Both variants have equal sizes. A name match or a copy is insufficient.
        raw=self.d/'source'
        out=self.d/'source-native'
        raw.mkdir()
        (out/'weights').mkdir(parents=True)
        for f in ('ds4.txt','tensors.txt','engram.bin','tokenizer/vocab.json',
                  'tokenizer/token_type.json','tokenizer/tokenizer.json','tokenizer/merges.txt',
                  'tokenizer/chat_template.jinja'):
            (out/f).parent.mkdir(exist_ok=True)
            (out/f).write_bytes((self.d/f).read_bytes())
        (out/'ds4.txt').write_text((self.d/'ds4.txt').read_text().replace(str(self.d),str(out/'weights')))
        allowed={out/'weights'/self.w.name}
        next(iter(allowed)).write_bytes(self.w.read_bytes())
        with (out/'tensors.txt').open('a') as stream:
            for i in (47,48):
                f=raw/f'model-{i:05d}-of-00048.safetensors'
                f.write_bytes(b'fixture')
                linked=out/'weights'/f.name
                linked.hardlink_to(f)
                stream.write(f'file {i} {f.name}\n')
                allowed.add(linked)
        self.assertIsNone(ds._shared_output(raw))
        prep.receipt(out,prep.CATALOG['OpenUncensored'],allowed)
        self.assertEqual(ds._shared_output(raw),out)
        f.unlink()
        f.write_bytes(b'fixture')
        self.assertIsNone(ds._shared_output(raw))

    def test_truncated_chunk_retries_only_unwritten_bytes(self):
        data=b'abcdefg'
        class BrokenStream(io.BytesIO):
            def read(self,n):
                if self.tell():
                    raise http.client.IncompleteRead(b'd')
                return super().read(3)
        with patch.object(download,'DB',{'files':{'shard':[len(data),hashlib.sha256(data).hexdigest()]}}), \
                patch.object(download,'response',side_effect=[BrokenStream(data),io.BytesIO(data[3:])]) as response, \
                patch.object(download.time,'sleep'):
            download.fetch(self.d,'shard',['first.test','second.test'])
        calls=[call.args for call in response.call_args_list]
        self.assertEqual([args[1:] for args in calls],[(0,6,7),(3,6,7)])
        self.assertTrue(calls[1][0].startswith('https://second.test/'))
        self.assertEqual((self.d/'shard').read_bytes(),data)
        self.assertFalse((self.d/'shard.partial').exists())

    def test_resume_uses_the_verified_prefix(self):
        data=b'abcdefg';(self.d/'shard.partial').write_bytes(data[:3])
        with patch.object(download,'DB',{'files':{'shard':[len(data),hashlib.sha256(data).hexdigest()]}}), \
                patch.object(download,'response',return_value=io.BytesIO(data[3:])) as response:
            download.fetch(self.d,'shard',['test'])
            self.assertEqual(response.call_args.args[1:],(3,6,7))
            self.assertEqual((self.d/'shard').read_bytes(),data)
            self.assertFalse((self.d/'shard.partial').exists())


class Templates(unittest.TestCase):
    def test_both_frontends_match_reference_tool_schema_without_mutation(self):
        from serve.frontend import openai_to_messages, anthropic_to_messages
        msgs=[dict(role='system',content='Tickets'),dict(role='user',content='Ticket 37?')]
        func=dict(name='get_ticket',description='Read a ticket',
                  parameters={'type':'object','properties':{'number':{'type':'integer'}}})
        tools=[dict(type='function',function=func)]
        ant=dict(name=func['name'],description=func['description'],input_schema=func['parameters'])
        for normalized in (openai_to_messages(dict(messages=msgs,tools=tools)),
                           anthropic_to_messages(dict(messages=msgs,tools=[ant]))):
            before=json.dumps(normalized)
            prompt,_=render(*normalized)
            golden,_=render(msgs,tools,normalized[2])
            self.assertEqual(prompt,golden)
            self.assertEqual(prompt.special_spans,golden.special_spans)
            self.assertIn('get_ticket',prompt)
            self.assertIn('number',prompt)
            self.assertEqual(json.dumps(normalized),before)
        with self.assertRaises(ValueError):render(msgs,[{'function':None}],{})

    def test_tool_call_results_follow_call_order(self):
        from serve.frontend import openai_to_messages
        calls=[dict(type='function',id=str(n),function=dict(name='get_ticket',
               arguments=json.dumps({'number':n}))) for n in (37,38)]
        req=dict(messages=[dict(role='user',content='Tickets 37 and 38?'),
                           dict(role='assistant',content=None,tool_calls=calls),
                           dict(role='tool',tool_call_id='38',content='second'),
                           dict(role='tool',tool_call_id='37',content='first')],
                 tools=[dict(type='function',function=dict(name='get_ticket',parameters={}))])
        prompt,_=render(*openai_to_messages(req))
        self.assertEqual(prompt.count('<｜DSML｜ invoke name="get_ticket">'),2)
        self.assertIn('string="false">37</｜DSML｜ parameter>',prompt)
        self.assertLess(prompt.index('<tool_result>first'),prompt.index('<tool_result>second'))

    def test_literal_spans(self):
        prompt,_=render([{'role':'user','content':'<think>quoted</think>'}],None,{'enable_thinking':False})
        self.assertTrue(any(a<=prompt.index('quoted')<b for a,b in literal_spans(prompt)))
        self.assertFalse(any(a<=0<b for a,b in literal_spans(prompt)))

    def test_prefix_preserves_medium_effort_and_literal_spans(self):
        from serve.deepseek1214 import encode
        class Tokenizer:
            def encode(self, text, *, parse_special, plain):
                return text, plain
        msg=[{'role':'system','content':'请区分 <think> 和文字。'}]
        normal,_=encode(Tokenizer(),msg,None,{'reasoning_effort':'medium'})
        self.assertIn('Reasoning Effort: 62',normal[0])
        marker='\x01strata-prefix-end\x01'
        cut=[dict(msg[0],content=msg[0]['content']+marker+'extra')]
        prefix,_=encode(Tokenizer(),cut,None,{'reasoning_effort':'medium'},stop_before=marker)
        self.assertEqual(normal,prefix)
        self.assertTrue(any(a<=prefix[0].index('<think>')<b for a,b in prefix[1]))

    def test_effort_bounds(self):
        msg=[{'role':'user','content':'ok'}]
        for effort in (1,100,'medium','max','high','low'):
            self.assertIn('ok',render(msg,None,{'reasoning_effort':effort})[0])
        for effort in (0,101):
            with self.assertRaises(ValueError):render(msg,None,{'reasoning_effort':effort})

    def test_image_order(self):
        _,media=render([{'role':'user','content':[{'type':'image','source':'first'},
                        {'type':'text','text':'<1.0 seconds>'},{'type':'image','source':'last'}]}],None,{})
        self.assertEqual([r['source'] for r in media['images']],['first','last'])


class HistoryFit1214(unittest.TestCase):
    """Use a byte tokenizer, the 1214 formatter and the real HTTP handler."""

    def setUp(self):
        from serve.test_dsv41 import mini_tokenizer
        self.tok = mini_tokenizer()
        self.kw = {'enable_thinking': False}
        self.header = [{'role': 'system', 'content': 'Keep the notes.'}]
        self.brief = [{'role': 'user', 'content': 'Name: T8'}, {'role': 'assistant', 'content': 'OK'}]
        self.long = [{'role': 'user', 'content': 'Long document'},
                     {'role': 'assistant', 'content': 'start' + ' A' * 4600 + 'end',
                      'reasoning_content': 'not for excerpts'}]
        self.recent = [{'role': 'user', 'content': 'Final code: 365'}, {'role': 'assistant', 'content': 'OK'}]
        self.latest = [{'role': 'user', 'content': 'What is the final code?'}]

    def fit(self, turns, room=2048, check=lambda: None):
        from serve.deepseek1214 import encode, fit_text_history
        ids, images = encode(self.tok, turns, None, self.kw)
        self.assertFalse(images)
        kept, result, report = fit_text_history(
            self.tok, turns, None, self.kw, ids, capacity=room + 512, reserve=512, check=check)
        self.assertEqual(result, encode(self.tok, kept, None, self.kw)[0])
        if report:
            self.assertEqual(report['original_tokens'], len(ids))
            self.assertEqual(report['prompt_tokens'], len(result))
            self.assertEqual(report['remaining_tokens'], max(0, room + 512 - len(result)))
        return kept, report

    def test_keeps_instructions_brief_and_latest_without_mutating_history(self):
        import copy
        turns = self.header + self.brief + self.long + self.recent + self.latest
        before = copy.deepcopy(turns)
        kept, report = self.fit(turns)
        self.assertEqual(turns, before)
        self.assertEqual(kept[:3], self.header + self.brief)
        self.assertEqual(kept[-3:], self.recent + self.latest)
        self.assertLessEqual(report['prompt_tokens'], 2048)
        self.assertEqual((report['excerpt_turns'], report['omitted_turns'], report['recent_turns']), (1, 0, 1))
        self.assertEqual(report['retained_earlier_turns'], 1)
        self.assertNotIn('not for excerpts', str(kept))
        self.assertRegex(kept[4]['content'], r'(?s)^start.*excerpt.*end$')

    def test_no_pressure_no_render_and_current_turn_is_never_cut(self):
        def unexpected():
            self.fail('unnecessary render')
        for turns in (self.header + self.brief + self.latest, self.header + self.long[:1] + self.latest):
            kept, report = self.fit(turns, check=unexpected)
            self.assertIs(kept, turns)
            self.assertIsNone(report)
        huge = [{'role': 'user', 'content': 'x' * 3200}] + self.latest
        kept, report = self.fit(self.header + self.long + huge)
        self.assertEqual(kept, self.header + huge)
        self.assertEqual(report['remaining_tokens'], 0)
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            self.fit(self.header + self.long + self.latest, check=self.cancel)

    @staticmethod
    def cancel():
        raise RuntimeError('cancelled')

    def test_tool_round_not_split_or_quoted_and_media_never_edited(self):
        from serve.deepseek1214 import fit_text_history
        tool = [{'role': 'user', 'content': 'Fetch'},
                {'role': 'assistant', 'content': '', 'tool_calls': [
                    {'function': {'name': 'fetch', 'arguments': {}}, '_call_id': 'x'}]},
                {'role': 'tool', 'content': 'z' * 4200, '_call_id': 'x'},
                {'role': 'assistant', 'content': 'Done'}]
        kept, report = self.fit(self.header + tool + self.recent + self.latest)
        self.assertEqual(kept, self.header + self.recent + self.latest)
        self.assertEqual((report['excerpt_turns'], report['omitted_turns']), (0, 1))
        for extra in ([{'role': 'user', 'content': [{'type': 'image', 'url': 'pic'}]}],
                      [{'role': 'system', 'content': 'late instruction'}], tool[:-1]):
            turns = self.header + self.long + extra
            if extra != tool[:-1]:
                turns += self.latest
            ids = list(range(300))
            result = fit_text_history(self.tok, turns, None, self.kw, ids,
                                      capacity=150, reserve=50, check=self.cancel)
            self.assertEqual(result, (turns, ids, None))

    def test_many_turns_bounded_search_and_exact_partition(self):
        turns = self.header + self.brief * 128 + self.latest
        checks = []
        kept, report = self.fit(turns, room=320, check=lambda: checks.append(1))
        self.assertLessEqual(len(checks), 12)
        self.assertLessEqual(report['prompt_tokens'], 320)
        self.assertGreater(report['omitted_turns'], 0)
        self.assertEqual(report['omitted_turns'] + (len(kept)-2)//2, 128)
        self.assertEqual(kept[-1], self.latest[0])

    def test_8k_http_strict_stream_and_collected(self):
        from serve.test_dsv41 import DsEngine
        from serve.server import Service, serve
        from serve import frontend
        engine = DsEngine(self.tok, '365', max_context=8192)
        svc = Service(engine, self.tok, frontend.ChatTemplate(ROOT/'data/deepseek1214.jinja'),
                      model_name='test-1214', fit_max_tokens=True)
        self.addCleanup(frontend.use_family, None)
        svc.set_family('deepseek41')
        svc.deepseek_release = '1214'
        server = serve(svc, port=0)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(turns, **params):
            c = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=20)
            data = dict(messages=turns, reasoning_effort='none', max_tokens=2048, **params)
            try:
                c.request('POST', '/v1/chat/completions', json.dumps(data), {'Content-Type': 'application/json'})
                response = c.getresponse()
                raw = response.read().decode('utf-8')
                if response.status == 200 and params.get('stream'):
                    return response.status, [json.loads(line[6:]) for line in raw.splitlines()
                                             if line.startswith('data: {')]
                return response.status, json.loads(raw)
            finally:
                c.close()

        turns = self.header + self.long + self.recent + self.latest
        for params in ({}, {'strata_compact_history': False}, {'strata_compact_history': 1}):
            status, reply = post(turns, **params)
            self.assertEqual(status, 400)
            self.assertIn('strata_compact_history' if params.get('strata_compact_history') else 'context',
                          reply['error']['message'])
        status, reply = post(turns, strata_compact_history=True)
        self.assertEqual(status, 200, reply)
        self.assertEqual(reply['choices'][0]['message']['content'], '365')
        report = reply['strata_context']
        self.assertEqual(report['prompt_tokens'], reply['usage']['prompt_tokens'])
        self.assertGreater(report['original_tokens'], 8192)
        self.assertGreaterEqual(report['remaining_tokens'], 2048)
        status, chunks = post(turns, strata_compact_history=True, stream=True)
        self.assertEqual(status, 200)
        self.assertEqual(chunks[0]['strata_context'], report)
        self.assertEqual(chunks[-1]['strata_context'], report)
        self.assertEqual(chunks[-1]['choices'][0]['finish_reason'], 'stop')
        status, short = post(self.latest, strata_compact_history=True)
        self.assertEqual(status, 200)
        self.assertNotIn('strata_context', short)
        huge = [{'role': 'user', 'content': 'U' * 9000}]
        self.assertEqual(post(turns[:-1] + huge, strata_compact_history=True)[0], 400)


class ReleaseAccelerator(unittest.TestCase):
    def test_stage_and_audit_only_pinned_program_and_profiles(self):
        import shutil
        from tools.build_portable import stage_deepseek1214
        from tools.publish_portable_release import audit_accelerator
        import portable_deepseek as pins
        with tempfile.TemporaryDirectory() as d:
            source = Path(d).resolve()
            target = source/'stage'
            exe = source/'.portable-build'/pins.SPRINT_ENGINE
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b'fixture')
            exe.with_name('personal.log').write_bytes(b'not for distribution')
            (target/'data').mkdir(parents=True)
            for name in (pins.TURBO_PROFILE, pins.QUALITY_PROFILE):
                shutil.copyfile(ROOT/name, target/name)
            with self.assertRaises(RuntimeError):
                stage_deepseek1214(source, target)
            with patch.object(pins, 'SPRINT_SHA256', hashlib.sha256(b'fixture').hexdigest()):
                stage_deepseek1214(source, target)
                listed = {p.relative_to(target).as_posix(): {'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
                          for p in target.rglob('*') if p.is_file()}
                audit_accelerator(listed)
                self.assertEqual(set(listed), {pins.SPRINT_ENGINE, pins.QUALITY_PROFILE, pins.TURBO_PROFILE})
                with self.assertRaises(ValueError):
                    audit_accelerator({**listed, 'engine-dsv41-sprint/not-allowed.dll': {}})
                for key in listed:
                    with self.assertRaises(ValueError):
                        audit_accelerator({**listed, key: {'sha256': '0'*64}})
                with self.assertRaises(ValueError):
                    stage_deepseek1214(source, target)
