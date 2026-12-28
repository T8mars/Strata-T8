"""T8 Smart: offline regressions for routing, deployment, pipe protocol and fallback.

Only tiny local files and a deterministic child process. Live model runs are
separate from these tests. No GPU, weights, installation or network required.
"""
from contextlib import ExitStack
import hashlib
import io
import os
from pathlib import Path
import queue
import subprocess
import sys
import tarfile
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import portable
from serve import server
from tools import portable_deepseek as ds, portable_ds_smart as sm, stage_deepseek_smart as staging

ROOT = Path(__file__).resolve().parents[1]
GEOMETRY = """num_hidden_layers 40
n_routed_experts 384
num_experts_per_tok 6
dspark_block_size 5
dspark_n_routed_experts 128
dspark_num_experts_per_tok 3
dspark_target_layer_ids 37,38,39
"""


class Routing(unittest.TestCase):
    def test_choice_short_and_low_acceptance_are_not_global(self):
        session = sm.Session()
        self.assertEqual(session.choose(64, True)[:2], (False, 'short'))
        self.assertTrue(session.choose(32, False, greedy=False)[0])
        self.assertTrue(session.choose(65, False)[0])
        self.assertTrue(session.choose(128, True)[0])
        self.assertTrue(session.choose(129, False)[0])
        for n, a, finish in ((15, 0, 'stop'), (16, 4, 'stop'), (18, 1, 'cancel'), (0, 0, 'length')):
            session.finish(session.choose(220, True), dict(drafts_offered=n, drafts_accepted=a, finish=finish))
            self.assertTrue(session.choose(220, True)[0])
        session.finish(session.choose(220, True), dict(drafts_offered=16, drafts_accepted=3, finish='stop'))
        self.assertEqual(session.state['backoff_next'], 2)
        self.assertTrue(session.choose(220, False)[0])
        self.assertEqual(session.choose(10, True)[1], 'short')
        self.assertEqual([session.choose(220, True)[1] for _ in range(3)], ['backoff', 'backoff', 'verified'])

    def test_request_accounts_once_across_internal_continuations(self):
        engine = SimpleNamespace(t8_smart=sm.Session(), info={})
        s = engine.t8_smart
        turn = sm.Request(True)
        self.assertTrue(turn.select(s, 2048, True)[0])
        self.assertTrue(turn.select(s, 48, True)[0])
        stats = server.request_stats([dict(reused=20, drafts_offered=10, drafts_accepted=2),
                                      dict(reused=340, drafts_offered=9, drafts_accepted=1)])
        turn.first_body_s = 3.5
        turn.settle(engine, stats, 'stop', first=0.4, elapsed=6.7)
        self.assertEqual(engine.info['t8_smart']['last_request'],
                         dict(category='thinking', finish='stop', first_token_s=0.4,
                              first_body_s=3.5, elapsed_s=6.7))
        self.assertEqual([engine.info['t8_smart'][k] for k in ('offered','accepted','reused','backoff_next')],
                         [19, 3, 20, 2])
        turn = sm.Request(True)
        self.assertEqual(turn.select(s, 800, True)[1], 'backoff')
        self.assertEqual(turn.select(s, 400, True)[1], 'backoff')
        self.assertEqual(s.cooldown['thinking'], 1)
        engine.t8_smart, engine.info = sm.Session(), {}
        turn.settle(engine, stats, 'cancel')
        self.assertFalse(engine.info)
        self.assertTrue(turn.select(engine.t8_smart, 800, False)[0])
        turn.settle(engine, stats, 'disconnect')
        self.assertEqual(engine.info['t8_smart']['backoff_next'], 0)

    def test_start_log_distinguishes_loaded_from_used(self):
        s = sm.Session()
        meta = {'expert_slots': -240}
        s.ready('experts per word: 6 (full quality)\nCUDA0 layers [0, 42] (73 of 15744 in VRAM)',
                ['--ssd-cache', '52'], meta)
        self.assertTrue(s.loaded)
        self.assertEqual(meta['expert_slots'], 73)
        s.finish(s.choose(240), {'finish': 'stop', 'drafts_offered': 0})
        self.assertEqual((s.state['route'], s.state['reason']), ('full', 'engine_direct'))
        self.assertTrue(s.state['draft_loaded'])
        s.ready('experts per word: 6\nCUDA0 layers [0, 39] (88 of 15360 in VRAM)', [], meta)
        self.assertEqual(s.choose(512)[1], 'draft_unavailable')
        with self.assertRaises(RuntimeError):
            s.ready('experts per word: 2', [], {})

    def test_architectures_not_characters(self):
        built = dict(archs='75;80;86;89;90;120a')
        for cc in (89, 120):
            self.assertIsNone(server.engine_arch_note({}, {0: cc}, built))
            sm.check_platform({'vram_gb': 16, 'driver': '580.65'}, cc)
        self.assertIn('sm_100', server.engine_arch_note({}, {0: 100}, built))
        for cc, vram, driver in ((89, 8, '600.0'), (89, 16, '580.64'), (52, 24, '600.1')):
            with self.assertRaises(RuntimeError):
                sm.check_platform(dict(vram_gb=vram, driver=driver), cc)

    def test_low_vram_keeps_six_and_never_mutates_saved_selection(self):
        args = ['--reserve-mib', '1250', '--experts', '6', '--dspark', 'on']
        s = sm.Session()
        actual = s.plan(args, 11999)
        self.assertEqual(actual[-1], 'none')
        self.assertEqual(ds._option(actual, '--experts'), '6')
        self.assertEqual(args[-1], 'on')
        for log in ('', 'experts per word: 6\nexperts per word: 5', 'file: experts per word: 6'):
            with self.assertRaises(RuntimeError):
                s.ready(log, actual, {})
        s.ready('ds4: experts per word: 6 (full quality)', actual, {})
        self.assertEqual(s.choose(200, True)[:2], (False, 'vram'))
        self.assertEqual(sm.Session().plan(args, 12000), args)
        self.assertEqual(sm.Session().plan(args, None)[-1], 'none')

    def test_only_verified_low_memory_greedy_suffix_uses_no_drafter(self):
        orig = ['--dspark', 'on', '--reserve-mib', '1250', '--suffix-lookahead', 'off']
        log = ('ds4: tight-VRAM profile: ADA_16G_C1 (c1_only=1, suffix=1)\n'
               'ds4: experts per word: 6 (full quality)\n')
        s = sm.Session()
        args = s.plan(orig, 11000)
        self.assertNotIn('--suffix-lookahead', args)
        self.assertEqual(ds._option(args, '--dspark'), 'none')
        self.assertEqual(ds._option(orig, '--suffix-lookahead'), 'off')
        s.ready(log, args, {})
        self.assertTrue(s.state['suffix_ready'])
        self.assertFalse(s.choose(140, greedy=False)[0])
        self.assertFalse(s.choose(64)[0])
        decision = s.choose(140)
        self.assertEqual(decision[:2], (True, 'suffix'))
        s.finish(decision, dict(drafts_offered=19, drafts_accepted=18, finish='stop'))
        self.assertFalse(s.state['draft_loaded'])
        self.assertEqual(s.state['reason'], 'suffix')
        s.finish(decision, dict(drafts_offered=18, drafts_accepted=1, finish='stop'))
        self.assertEqual(s.choose(100)[:2], (False, 'backoff'))
        s.fallback()
        self.assertFalse(s.choose(100)[0])
        self.assertFalse(s.state['suffix_ready'])
        for free, stamp in [(None, log), (11000, log.replace('suffix=1', 'suffix=0')),
                            (11000, 'ds4: experts per word: 6\n')]:
            s = sm.Session()
            s.ready(stamp, s.plan(orig, free), {})
            self.assertFalse(s.state['suffix_ready'])
            self.assertFalse(s.choose(200)[0])

    def test_independent_prefill_budget_only_when_measured_and_not_overridden(self):
        orig = ['--dspark', 'on', '--reserve-mib', '1250', '--max-context', '8192']
        env = {'PATH': 'same'}
        s = sm.Session()
        with patch('serve.telemetry.gpu_reader') as reader:
            card = reader.return_value
            card.name.return_value = 'NVIDIA GeForce RTX 4060 Ti'
            card.read.return_value = {'mem_total': 16380 << 20}
            planned = s.plan(orig, 14400)
            args, child = s.prefill(planned, env, 0)
            self.assertEqual(ds._option(args, '--prefill-chunk'), '1536')
            self.assertEqual(child['DS4_BORROW'], '0')
            self.assertNotIn('DS4_BORROW', env)
            self.assertNotIn('--prefill-chunk', orig)
            self.assertEqual(s.state['prefill_chunk'], 1536)
            self.assertEqual(ds._option(args, '--reserve-mib'), '1250')
            for free, candidate in [(13600, orig), (None, orig), (11000, orig),
                                    (15000, orig + ['--prefill-chunk', '256']),
                                    (15000, [*orig[:-1], '65536'])]:
                other = sm.Session()
                a = other.plan(candidate, free)
                self.assertEqual(other.prefill(a, env, 0), (a, env))
            card.read.return_value = {'mem_total': 8192 << 20}
            self.assertEqual(s.prefill(orig, env, 0), (orig, env))
            card.read.return_value = {'mem_total': 16380 << 20}
            card.name.return_value = 'NVIDIA Other'
            self.assertEqual(s.prefill(orig, env, 0), (orig, env))
            reader.side_effect = RuntimeError('no NVML')
            self.assertEqual(s.prefill(orig, env, 0), (orig, env))
            s.fallback()
            self.assertIsNone(s.state['prefill_chunk'])

    def test_only_smart_can_mark_short_actual_prefixes(self):
        svc = SimpleNamespace(family='deepseek41', deepseek_turn_ids=lambda: (11, 12), engine=SimpleNamespace())
        ids = [10]*160 + [11, 0, 0, 11, 0, 0]
        def plan(pref=160, images=False):
            data = {'strata_prefix': {'tokens': pref}, '_restore': {'shared': 7777}}
            server.Service.set_restore_points(svc, data, ids, images)
            return data.get('_restore', {})
        self.assertEqual(plan(), {})
        svc.engine.t8_smart = sm.Session()
        with patch.dict(os.environ, {'STRATA_DS4_RESTORE_POINTS': '4', 'STRATA_DS4_RESTORE_SHARED': '1'}):
            self.assertEqual(plan(), {'shared': 160, 'marks': [163]})
            self.assertNotIn('shared', plan(31))
            self.assertEqual(plan(32)['shared'], 32)
            self.assertEqual(plan(255)['shared'], 255)
            self.assertNotIn('shared', plan(256))
            self.assertEqual(plan(images=True), {})
            with patch.dict(os.environ, {'STRATA_DS4_REUSE': '0'}):
                self.assertEqual(plan(), {})
            with patch.dict(os.environ, {'STRATA_DS4_RESTORE_POINTS': '0'}):
                self.assertEqual(plan(), {})
            with patch.dict(os.environ, {'STRATA_DS4_RESTORE_SHARED': '0'}):
                self.assertNotIn('shared', plan())
        svc.engine.t8_smart.fallback()
        self.assertEqual(plan(), {})

    def test_finish_even_when_parser_closes_on_eos(self):
        for stop in (True, False):
            e = server.StrataEngine.__new__(server.StrataEngine)
            e.proc = SimpleNamespace(stdin=io.StringIO(), poll=lambda: None)
            e.spawn = ('engine', [sm.FLAG], None, None, None)
            e.t8_smart = sm.Session()
            e.lines = queue.Queue()
            e.can_stop = True
            e.info = {}
            e.max_context = 8192
            e.lines.put('T 11')
            e.lines.put('DONE 1 1 1 1 stop 8 10 0')
            stream = e.generate([22], 160, {'temperature': 0, '_t8_thinking': False}, threading.Event())
            self.assertEqual(next(stream), 11)
            if stop:
                stream.close()
            else:
                self.assertEqual(list(stream), [])
            self.assertEqual(e.proc.stdin.getvalue().splitlines()[0], 'GEN 160 spec=1 22')
            self.assertEqual(e.info['t8_smart']['accepted'], 8)
            self.assertEqual(e.info['t8_smart']['offered'], 10)
            self.assertEqual(e.info['t8_smart']['route'], 'verified')
            e.lines.put('DONE 1 1 1 1 stop 0 0 0')
            list(e.generate([42], 128, {'temperature': .7, '_t8_thinking': False}, threading.Event()))
            head = e.proc.stdin.getvalue().splitlines()[-1]
            self.assertIn(' spec=1 ', head)
            self.assertIn(' temperature=', head)
            self.assertNotIn('_t8_', head)
            self.assertEqual(e.info['t8_smart']['reason'], 'engine_direct')
            e.lines.put('DONE 1 1 1 1 stop 0 0 0')
            list(e.generate([42], 64, {'temperature': 0}, threading.Event()))
            self.assertIn(' spec=0 ', e.proc.stdin.getvalue().splitlines()[-1])
            self.assertEqual(e.info['t8_smart']['reason'], 'short')


class Component(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.app = self.home/'app'
        self.pack = self.home/'model'
        self.pack.mkdir()
        (self.pack/'ds4.txt').write_text(GEOMETRY)
        for rel, blob in ((sm.ENGINE, b'new'), (sm.FOLDER+'/licenses/LICENSE', b'notice'),
                          (sm.STABLE, b'stable'), (ds.SPRINT_ENGINE, b'local'),
                          (ds.QUALITY_PROFILE, (ROOT/ds.QUALITY_PROFILE).read_bytes()),
                          (ds.TURBO_PROFILE, (ROOT/ds.TURBO_PROFILE).read_bytes())):
            p = self.app/rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(blob)
        self.files = {'strata-dsv41.exe': b'new', 'licenses/LICENSE': b'notice'}
        self.model = dict(family='deepseek41', ds_release='1214', model_name=sm.MODEL,
                          dspark_available=True, smart_layout=True, vision_available=True,
                          pack_dir=str(self.pack))
        for ctx in (patch.object(portable, 'ROOT', self.app),
                    patch.object(sm, 'FILES', {k: (len(v), hashlib.sha256(v).hexdigest()) for k, v in self.files.items()}),
                    patch.object(sm, 'STABLE_SHA256', hashlib.sha256(b'stable').hexdigest()),
                    patch.object(ds, 'SPRINT_SHA256', hashlib.sha256(b'local').hexdigest()),
                    patch.object(ds, 'check_hardware', return_value=dict(arch=89, vram_gb=16, driver='600.33')),
                    patch.object(ds, 'inspect_pack', return_value=self.model),
                    patch.object(ds, 'available_store_bytes', return_value=108*10**9)):
            stack.enter_context(ctx)
        self.env = dict(os.environ, T8_DS1214_BOUND_STORE='1')

    def build(self, speed='smart', vision='no'):
        return ds.build_config(portable, self.pack, 32768, 'cuda', vision, speed=speed)

    def test_legacy_to_smart_to_other_profiles(self):
        for mode in ('quality', 'full', 'light3', 'dspark', 'balance4', 'faster'):
            path, previous = self.build(mode)
            portable.save_json(path, previous)
            _, cfg = self.build()
            self.assertEqual(Path(cfg['exe']), self.app/sm.ENGINE)
            self.assertTrue(ds.matches_config(self.model, cfg))
            self.assertEqual(server.engine_args(cfg), cfg['args'])
            self.assertEqual(ds.saved_speed(cfg['args']), 'smart')
            ds.check_saved_speed(portable, cfg)
            portable.save_json(path, cfg)
            _, same = self.build(None)
            self.assertEqual(ds.saved_speed(same['args']), 'smart')
            self.assertTrue(ds.matches_config(self.model, same))
            _, back = self.build(mode)
            self.assertEqual(ds.saved_speed(back['args']), mode)
            self.assertNotIn(sm.FLAG, back['args'])
            self.assertEqual(back['exe'], previous['exe'])
            self.assertEqual(back['lib_dirs'], previous['lib_dirs'])
            self.assertTrue(ds.matches_config(self.model, back))
        _, pictures = self.build('full', 'gpu')
        self.assertEqual(ds._option(pictures['args'], '--vision'), 'on')
        with self.assertRaises(RuntimeError):
            self.build(vision='gpu')

    def test_needs_matching_original_1214_and_draft(self):
        for extra in ({'dspark_available': False}, {'ds_release': '1017'}, {'model_name': 'another-model'},
                      {'smart_layout': False}):
            with patch.dict(self.model, extra), self.assertRaises(RuntimeError):
                self.build()
        _, cfg = self.build()
        (self.pack/'ds4.txt').write_text(GEOMETRY.replace('per_tok 6', 'per_tok 2'))
        with self.assertRaises(RuntimeError):
            ds.check_smart_launch(self.app, cfg['exe'], cfg['args'], self.env)

    def test_tampered_args_env_and_exe_never_reach_backend(self):
        _, cfg = self.build()
        for extra in (['--user-data'], ['--experts=2'], ['--dspark', 'none'], ['--vision=on'],
                      ['--gpus=0,1'], ['--parallel', '2'], ['--parallel', 'x'], ['--t8-quality'],
                      ['--reserve-mib=-5'], ['--ssd-policy=reuse'], [sm.FLAG], ['--profile-readonly=0']):
            bad = dict(cfg, args=cfg['args'] + extra)
            self.assertFalse(ds.matches_config(self.model, bad))
            with self.assertRaises(RuntimeError):
                server.engine_args(bad)
        for key in ('DS4_TOPK', 'DS4_LANE_SKIP', 'STRATA_DS4_RAM_SKIP_W', 'DS4_NO_DSPARK_BACKOFF'):
            with self.assertRaises(RuntimeError):
                ds.launch_1214(cfg['args'], {key: '1'})
        for extra in (dict(exe=str(self.app/sm.STABLE)), dict(user_args=['--experts', '3']),
                      dict(lib_dirs=[]), dict(parallel=2)):
            with self.assertRaises(RuntimeError):
                ds.check_saved_speed(portable, dict(cfg, **extra))

    def test_translate_and_stable_are_separate_from_user_args(self):
        _, cfg = self.build()
        env = dict(self.env, DS4_EG_DIRECT='1', DS4_STORE_GB='1000')
        args = cfg['args'][:]
        isolated = ds.check_smart_launch(self.app, cfg['exe'], args, env)
        actual, c = ds.launch_1214(args, isolated)
        self.assertEqual(c['DS4_EG_DIRECT'], '0')
        self.assertEqual(env['DS4_EG_DIRECT'], '1')
        self.assertNotIn('DS4_STORE_GB', c)
        self.assertEqual(ds._option(actual, '--ssd-cache'), '68')
        self.assertEqual(ds._option(actual, '--suffix-lookahead'), 'off')
        self.assertNotIn(sm.FLAG, actual)
        self.assertEqual(args, cfg['args'])
        exe, back, child = sm.stable_start(self.app, args, env)
        self.assertEqual(Path(exe), self.app/sm.STABLE)
        self.assertEqual(ds._option(back, '--dspark'), 'none')
        self.assertEqual(ds._option(back, '--experts'), '6')
        self.assertNotIn(sm.FLAG, back)
        self.assertNotEqual(c['STRATA_DS4_SLOT_DIR'], child['STRATA_DS4_SLOT_DIR'])
        self.assertEqual(Path(child['PATH'].split(os.pathsep)[0]), self.app/'engine-dsv41')
        (self.app/sm.STABLE).write_bytes(b'other')
        with self.assertRaises(RuntimeError):
            self.build()
        with self.assertRaises(RuntimeError):
            sm.stable_start(self.app, args, env)

    def test_smart_uses_a_single_guarded_store_size(self):
        _, cfg = self.build()
        for invalid in ('0', '-1', 'NaN', '1e8', '1_0', '2GB', '.75', '0.0'):
            with self.assertRaises(RuntimeError):
                sm.options([*cfg['args'], '--ssd-cache', invalid])
            with self.assertRaises(RuntimeError):
                sm.translate(cfg['args'], {'DS4_STORE_GB': invalid})
        argv, child = ds.launch_1214([*cfg['args'], '--ssd-cache=99'], {'DS4_STORE_GB': '61.5'})
        self.assertEqual(ds._option(argv, '--ssd-cache'), '61.5')
        self.assertEqual(argv.count('--ssd-cache'), 1)
        self.assertNotIn('DS4_STORE_GB', child)

    def test_slot_opt_out_and_runtime_log_do_not_modify_the_pack(self):
        _, cfg = self.build()
        args, env = sm.translate(cfg['args'], {'STRATA_DS4_REUSE':'0', 'STRATA_DS4_SLOT_KEEP':'0'})
        self.assertEqual(env['STRATA_DS4_REUSE'], '0')
        self.assertEqual(env['STRATA_DS4_SLOT_KEEP'], '0')
        self.assertEqual(env['STRATA_DS4_PREFIX_MIN'], '32')
        self.assertEqual(env['STRATA_DS4_PREFIX_KEEP'], '0')
        self.assertEqual(ds._option(args, '--suffix-lookahead'), 'off')
        _, env = sm.translate(cfg['args'], {'STRATA_DS4_PREFIX_MIN':'512'})
        self.assertEqual(env['STRATA_DS4_PREFIX_MIN'], '512')
        path = Path(sm.local_log(self.app))
        self.assertTrue(path.parent.is_relative_to(self.app))
        path.write_bytes(b'x' * (4*1024*1024+1))
        self.assertEqual(Path(sm.local_log(self.app)), path)
        self.assertTrue(path.with_suffix('.log.1').is_file())
        self.assertFalse(path.exists())
        self.assertEqual(list(self.pack.iterdir()), [self.pack/'ds4.txt'])

    def test_pinned_directory_archive_and_manifest(self):
        self.assertEqual(sm.verify_engine(self.app), self.app/sm.ENGINE)
        dest = self.home/'offline'
        staging.stage(self.app, dest)
        with self.assertRaises(ValueError):
            staging.stage(self.app, dest)
        listed = {sm.FOLDER+'/'+k: dict(size=n, sha256=h) for k, (n, h) in sm.FILES.items()}
        listed[sm.STABLE] = dict(sha256=sm.STABLE_SHA256)
        sm.audit_package(listed, sm.VERSION)
        for version in (None, '0.0'):
            with self.assertRaises(ValueError):
                sm.audit_package(listed, version)
        listed[sm.ENGINE]['sha256'] = '0'*64
        with self.assertRaises(ValueError):
            sm.audit_package(listed, sm.VERSION)
        for rel in ('unlisted.dll', 'licenses/extra.txt', 'strata-dsv41.exe'):
            path = dest/sm.FOLDER/rel
            before = path.stat() if path.exists() else None
            path.write_bytes(b'bad')
            if before is not None:
                # Keep the corruption the same size. Windows runners may give
                # both writes the same timestamp within one clock tick.
                self.assertEqual(before.st_size, path.stat().st_size)
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
            with self.assertRaises(RuntimeError):
                sm.verify_engine(dest)
            path.unlink()
        archive = self.home/'bad.tar.gz'
        with tarfile.open(archive, 'w:gz') as f:
            f.addfile(tarfile.TarInfo('../outside.txt'))
        with self.assertRaises(ValueError):
            staging.stage(archive, self.home/'bad')
        with patch.object(sm, 'ARCHIVE_SHA256', hashlib.sha256(archive.read_bytes()).hexdigest()), \
                self.assertRaises(ValueError):
            staging.stage(archive, self.home/'bad')
        self.assertFalse((self.home/'outside.txt').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows package boundary')
    def test_process_boundary_reload_and_one_verified_full_fallback(self):
        _, cfg = self.build()
        calls = []
        fail = [True, False, False]

        def launch(label, argv, **kw):
            calls.append((argv, kw['env']))
            script = ('import sys;sys.exit(3)' if fail.pop(0) else
                      'import sys\n'
                      'print("ds4: experts per word: 6 (full quality)",file=sys.stderr,flush=True)\n'
                      'print("INFO engine=ds4-0.1",flush=True)\n'
                      'print("READY 32768 stop",flush=True)\n'
                      'for line in sys.stdin:\n'
                      ' if line.startswith("QUIT"): break\n'
                      ' if line.startswith("GEN"): print("T 81\\nDONE 1 1 1 1 stop 0 0 0",flush=True)\n')
            return subprocess.Popen([sys.executable, '-B', '-u', '-c', script], **kw)

        # The fake engine and mocked VRAM refer to card 0. A parent process
        # with CUDA disabled must not accidentally turn this into a low-VRAM test.
        with patch.object(server, 'popen', side_effect=launch), patch.object(server, 'end_leftover_engines'), \
                patch.object(server, 'card_free_mib', return_value=13500):
            engine = server.StrataEngine(cfg['exe'], cfg['args'], str(self.app), str(self.home/'start.log'),
                                         dict(self.env, CUDA_VISIBLE_DEVICES='0'), lazy=True, start_timeout_s=20)
            try:
                self.assertFalse(calls)
                engine.restart()
                self.assertEqual(len(calls), 2)
                self.assertTrue(engine.info['t8_smart']['fallback'])
                self.assertTrue(engine.info['t8_smart']['verified_experts'])
                self.assertEqual(engine.info['t8_smart']['reason'], 'startup_failed')
                self.assertEqual(engine.spawn[0], cfg['exe'])
                self.assertEqual([ds._option(v, '--dspark') for v, _ in calls], ['on', 'none'])
                self.assertNotEqual(calls[0][1]['STRATA_DS4_SLOT_DIR'], calls[1][1]['STRATA_DS4_SLOT_DIR'])
                self.assertEqual(list(engine.generate([7], 60, {}, threading.Event())), [81])
                self.assertEqual(len(calls), 2)
                engine.unload()
                engine.restart()
                self.assertEqual(len(calls), 3)
                self.assertEqual(engine.info['t8_smart']['version'], sm.VERSION)
                self.assertNotIn('fallback', engine.info['t8_smart'])
                for argv, _ in calls:
                    self.assertNotIn(sm.FLAG, argv)
                    self.assertEqual(ds._option(argv, '--experts'), '6')
                    self.assertEqual(ds._option(argv, '--ssd-cache'), '68')
                self.assertNotIn('--ssd-cache', engine.spawn[1])
            finally:
                engine.close()

    @unittest.skipUnless(os.name == 'nt', 'Windows package boundary')
    def test_no_launch_on_cancel_or_broken_component(self):
        _, cfg = self.build()
        with patch.object(server, 'popen') as launch, patch.object(server, 'end_leftover_engines'):
            engine = server.StrataEngine(cfg['exe'], cfg['args'], str(self.app), env=self.env, lazy=True)
            engine.load_cancel = threading.Event()
            engine.load_cancel.set()
            with self.assertRaises(server.RequestCancelled):
                engine.restart()
            engine.load_cancel.clear()
            (self.app/sm.ENGINE).write_bytes(b'other')
            with self.assertRaises(RuntimeError):
                engine.restart()
            launch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
