"""Offline tests: no ComfyUI, torch, model, DLL, new browser profile or GPU required."""
import json
import os
import struct
import types
import unittest
from unittest.mock import patch

from tools.glimmer_policy import Boundary, Planner, Stream, TurnSlot, prefix_length
from tools.glimmer_w4 import prepare_selector
from tools.portable_glimmer_cpu import performance_mask, Runner
from tools.portable_comfy_server import handler
from tools.portable_glimmer import graph
from tools.test_portable_glimmer import request, server


class Policy(unittest.TestCase):
    def trial(self):
        p = Planner('auto', True)
        for i in range(5):
            self.assertFalse(p.ordinary(i + 1, .99, 45))
        self.assertTrue(p.ordinary(6, .99, 40))
        self.assertEqual(p.base_s, 1)
        self.assertEqual(p.snapshot()['actual'], 'regular')
        return p

    def test_low_confidence_stays_regular(self):
        p = Planner('auto', True)
        for i in range(100):
            self.assertFalse(p.ordinary(i + 64, .51, 128 - i))
        self.assertEqual(p.snapshot(True)['reason'], 'low_confidence')
        self.assertFalse(Planner.confident([1,1,1,1,1,float('nan')], 22))

    def test_short_answer_never_probes(self):
        p = Planner('auto', True)
        for i in range(1, 18):
            self.assertFalse(p.ordinary(i, .999, 17-i))
        self.assertFalse(p.draft)

    def test_echo_and_uncertainty_do_not_trigger_bad_trials(self):
        p = Planner('auto', True, 16)
        for i in range(15):
            self.assertFalse(p.ordinary(100+i, .9999, 128, echo=i >= 4))
        for i in range(5):
            self.assertFalse(p.ordinary(116+i, .9999, 128))
        self.assertFalse(p.ordinary(121, .61, 128))
        self.assertFalse(p.draft)

    def test_wide_verifier_only_with_headroom_and_evidence(self):
        for remaining, maximum, probability, width in (
                (128, 16, .999, 16), (40, 16, .999, 8), (128, 8, .999, 8), (128, 16, .96, 8)):
            p = Planner('auto', True, maximum)
            for i in range(6):
                p.ordinary(100+i, probability, remaining)
            self.assertEqual(p.width, width)
            self.assertEqual(p.snapshot()['verification_rows'], 0)
            self.assertTrue(p.draft)
            p.verified(107, 4)
            self.assertEqual(p.snapshot()['verification_rows'], width)

    def test_real_execution_not_ui_intent(self):
        p = Planner('on', True)
        self.assertEqual(p.snapshot()['actual'], 'regular')
        self.assertFalse(p.verified(1, 1))
        self.assertEqual(p.snapshot()['actual'], 'verified')
        self.assertEqual(p.snapshot()['verified_batches'], 1)
        self.assertFalse(p.verified(2, 1))
        self.assertTrue(p.draft)
        for mode in ('on', 'auto'):
            p = Planner(mode, False)
            self.assertEqual(p.snapshot()['actual'], 'fallback')
            self.assertFalse(p.draft)
            self.assertFalse(p.ordinary(1, 1., 44))
        self.assertEqual(Planner('off', False).snapshot()['reason'], 'disabled')
        with self.assertRaises(ValueError):
            Planner('bad', True)

    def test_prefill_time_excluded(self):
        p = Planner('auto', True)
        for i in range(6):
            p.ordinary(900 + i * .5, .99, 25)
        self.assertEqual(p.base_s, .5)

    def test_two_rejections_end_trial(self):
        p = self.trial()
        self.assertFalse(p.verified(8, 1))
        self.assertTrue(p.verified(10, 1))
        self.assertEqual(p.snapshot(True)['actual'], 'fallback')
        self.assertEqual(p.snapshot(True)['verified_tokens'], 2)
        for i in range(30):
            self.assertFalse(p.ordinary(11+i, 1., 50))

    def test_final_short_batch_never_claims_an_unexecuted_fallback(self):
        p = self.trial()
        self.assertFalse(p.verified(8, 1))
        self.assertFalse(p.verified(10, 1, final=True))
        self.assertEqual(p.snapshot(True)['actual'], 'verified')
        self.assertEqual(p.snapshot(True)['verified_batches'], 2)

    def test_slow_trial_and_later_slowdown(self):
        p = self.trial()
        for i in (7, 8, 9, 10):
            self.assertFalse(p.verified(i, 7))
        self.assertEqual(p.snapshot()['reason'], 'profitable')
        self.assertTrue(any(p.verified(i, 2) for i in (16, 22, 28, 34)))
        self.assertEqual(p.snapshot()['reason'], 'slow_draft')
        self.assertFalse(Planner.beneficial(10, 9.91, 1, 2))
        self.assertFalse(Planner.beneficial(0, 0, 0, 0))
        self.assertFalse(Planner.beneficial(30, float('nan'), 2, 4))

    def test_silent_draft_and_boundary(self):
        p = self.trial()
        p.missing()
        self.assertFalse(p.draft)
        self.assertEqual(p.snapshot(True)['reason'], 'not_executed')
        boundary = Boundary([0, 23])
        self.assertNotIn(1, boundary)
        self.assertIn(23, boundary)
        boundary.pause = True
        self.assertIn(1, boundary)
        self.assertNotIn(1, boundary.stops)

    def test_cumulative_utf8_and_incomplete_suffix(self):
        chunks = []
        stream = Stream(chunks.append)
        for item in ('\ufffd', '蓝\ufffd', '蓝鲸', '蓝鲸', '蓝鲸🐋！'):
            stream.push(item)
        stream.push('蓝鲸🐋！', final=True)
        self.assertEqual(chunks, ['蓝', '鲸', '🐋！'])
        with self.assertRaises(ValueError):
            stream.push('蓝鱼')
        stream.push('蓝鲸🐋！\ufffd', final=True)
        self.assertEqual(chunks[-1], '\ufffd')

    def test_cache_must_be_exact_and_not_wrapped(self):
        meta = dict(length=25, position=25, ring_extra=16, caches=[dict(index=25)]*2)
        def reuse(cur, **kw):
            return prefix_length([1,2,3], cur, {**meta, **kw}, 64)
        self.assertEqual(reuse([1,2,3,4]), 3)
        self.assertEqual(reuse([1,2,3]), 2)
        self.assertEqual(reuse([1,9,2]), 1)
        self.assertEqual(reuse([1]), 0)
        for invalid in (dict(length=None), dict(position=24), dict(caches=[]),
                        dict(caches=[dict(index=6)]), dict(ring_extra=0),
                        dict(length=48,position=48,caches=[dict(index=48)])):
            self.assertEqual(reuse([1,2,3,4], **invalid), 0)

    def test_runner_reuses_no_user_prefix(self):
        runner = object.__new__(Runner)
        runner.template = [1,2]
        runner.state_type = lambda: types.SimpleNamespace(metadata={})
        runner.model = types.SimpleNamespace(model=types.SimpleNamespace(config=types.SimpleNamespace(sliding_window=2048)))
        def old():
            return types.SimpleNamespace(metadata=dict(length=8,position=8,caches=[{'index':8}]*3,
                                                       ring_extra=16,pending=[55],penalty_tokens=[22]))
        runner._cache = old()
        state, count = runner.state([1,2,3,4])
        self.assertEqual((count, state.metadata['position'], state.metadata['pending']), (2,2,[]))
        self.assertEqual(state.metadata['penalty_tokens'], [])
        self.assertIsNone(runner._cache)
        runner._cache = old()
        state, count = runner.state([1,8,3,4])
        self.assertEqual(count, 0)
        self.assertNotIn('pending', state.metadata)

    def test_affinity_respects_current_mask_and_siblings(self):
        def row(n, core, level=1, flags=0):
            return struct.pack('<IIIH6B',20,0,0,0,n,core,0,0,level,flags)
        perf = b''.join(row(i,i//2) for i in range(10))
        mixed = perf + row(10, 5, 0)
        self.assertEqual(performance_mask(perf, 2047, 8), 0)
        self.assertEqual(performance_mask(mixed, 2047, 4), 85)
        self.assertEqual(performance_mask(mixed, 2046, 4), 86)
        self.assertEqual(performance_mask(mixed + b'\0', 2047, 8), 0)
        self.assertEqual(performance_mask(mixed, 7, 4), 0)

    def test_selector_repair_and_rollback(self):
        class Tensor:
            def __init__(self,dtype):
                self.dtype = dtype
                self.device = types.SimpleNamespace(type='cpu')
            def detach(self): return self
            def float(self): return Tensor(32)
            def to(self,dtype): return Tensor(dtype)
        torch = types.SimpleNamespace(Tensor=Tensor, bfloat16=16, float16=15, float32=32,
            nn=types.SimpleNamespace(Parameter=lambda v, **kw:v), equal=lambda a,b:a.dtype==b.dtype)
        a,b = types.SimpleNamespace(weight=Tensor(16)),types.SimpleNamespace(weight=Tensor(15))
        sel = types.SimpleNamespace(predecessor_codebook=a, successor_codebook=b)
        model = types.SimpleNamespace(dflash=types.SimpleNamespace(candidate_selector=sel),
                                      _dflash_dtype_compatible=lambda draft,dtype:False)
        original = (a.weight, b.weight)
        self.assertFalse(prepare_selector(torch, model))
        self.assertEqual((a.weight,b.weight),original)
        model._dflash_dtype_compatible = lambda draft,dtype:a.weight.dtype == b.weight.dtype == dtype
        self.assertTrue(prepare_selector(torch, model))
        self.assertEqual((a.weight.dtype,b.weight.dtype), (32,32))
        sel.successor_codebook = None
        self.assertFalse(prepare_selector(torch, model))


class ModelLoop(unittest.TestCase):
    """Exercise Runner's real stop/resume loop without importing torch."""
    row = [(n + 100, 1.) for n in range(12)]

    def fixture(self, scenario='slow'):
        from contextlib import nullcontext
        r = object.__new__(Runner)
        r.torch = types.SimpleNamespace(inference_mode=nullcontext)
        r.state_type = lambda: types.SimpleNamespace(metadata={})
        r._cache = None
        r.template = self.row[:5]
        r.max_rows = 16
        r.fast = types.SimpleNamespace(available=True, calls=0, draft_calls=0,
                                       probe=False, confidence=.999, projection=lambda _:nullcontext())
        r.events = []
        def observe(fn):
            r.callback = fn
            return nullcontext()
        def target(tokens, *, state, max_length, mtp, do_sample, stop_tokens):
            checkpoint = state.metadata
            offset = checkpoint.get('pending', [0])[-1]
            self.assertEqual(len(tokens['muse_glimmer'][0]), 0 if offset else len(self.row))
            self.assertFalse(do_sample)
            r.events.append((mtp, offset))
            generated = []
            for step in range(max_length):
                generated.append(offset + step + 1)
                if step and mtp.startswith('dflash') and scenario != 'silent':
                    r.fast.draft_calls += 1
                r.fast.calls += 417
                r.callback(generated)
                if generated[-1] in stop_tokens:
                    break
            pos = len(self.row) + generated[-1] - 1
            checkpoint.update(length=pos, position=pos, pending=generated[-1:], caches=[{'index':pos}])
            if scenario == 'corrupt':
                checkpoint['position'] += 1
            return generated
        cfg = types.SimpleNamespace(stop_tokens=[200001], sliding_window=2048)
        r.model = types.SimpleNamespace(model=types.SimpleNamespace(config=cfg), generate=target)
        r.clip = types.SimpleNamespace(generate=lambda *a, **kw:r.model.generate(*a, **kw),
                                       decode=lambda ids:''.join(chr(64+i) for i in ids))
        r.observe = observe
        r.original = target
        return r

    def test_committed_boundary_keeps_every_id(self):
        r = self.fixture()
        chunks = []
        result = r.run((self.row,22,'auto'),lambda:None,chunks.append)
        self.assertEqual(r.events,[('off',0),('dflash8',6),('off',9)])
        self.assertEqual(''.join(chunks),'ABCDEFGHIJKLMNOPQRSTUV')
        self.assertEqual(result['answer'],''.join(chunks))
        self.assertEqual(result['finish_reason'],'length')
        self.assertEqual(r.status['verified_batches'],2)
        self.assertEqual(r.status['reason'],'slow_draft')
        self.assertIs(r.model.generate,r.original)
        self.assertEqual(r._cache.metadata['pending'],[])
        self.assertEqual(r._cache.metadata['length'],len(r.template))

    def test_missed_draft_cannot_report_verification(self):
        r = self.fixture('silent')
        result = r.run((self.row,22,'on'),lambda:None,lambda _:None)
        self.assertEqual(r.events,[('dflash8',0),('off',2)])
        self.assertEqual(result['answer'],'ABCDEFGHIJKLMNOPQRSTUV')
        self.assertEqual(r.status['reason'],'not_executed')
        self.assertEqual(r.status['verified_batches'],0)
        self.assertEqual(r.status['actual'],'fallback')

    def test_abort_resets_callbacks_and_cache(self):
        def disconnect(text):
            if text == 'H':
                raise ConnectionAbortedError()
        r = self.fixture()
        with self.assertRaises(ConnectionAbortedError):
            r.run((self.row,22,'auto'),lambda:None,disconnect)
        self.assertIs(r.model.generate,r.original)
        self.assertEqual(r.status['stage'],'aborted')
        self.assertIsNone(r.fast.heartbeat)
        self.assertIsNone(r._cache)
        self.assertEqual(r.run((self.row,2,'off'),lambda:None,lambda _:None)['answer'],'AB')

    def test_bad_checkpoint_is_not_reused(self):
        r = self.fixture('corrupt')
        with self.assertRaisesRegex(RuntimeError,'checkpoint'):
            r.run((self.row,22,'auto'),lambda:None,lambda _:None)
        self.assertIsNone(r._cache)
        self.assertIs(r.model.generate,r.original)
        self.assertEqual(r.status['stage'],'aborted')


class Example:
    default = 'auto'
    status = dict(requested='auto',actual='regular',verified_batches=0,stage='idle')

    def prepare(self, workflow, mode):
        if mode not in Planner.MODES:
            raise ValueError('bad draft mode')
        return mode

    def run(self, prepared, tick, emit):
        if prepared == 'on':
            raise ValueError('test failure')
        for piece in ('收到', '蓝鲸'):
            emit(piece)
        self.status = dict(requested=prepared,actual='regular',verified_batches=0,stage='done')
        return dict(answer='收到蓝鲸',finish_reason='length',
                    usage=dict(prompt_tokens=3,completion_tokens=2,total_tokens=5),
                    glimmer_acceleration=self.status)


class Integration(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(model_name='local',context=4096,comfy_name='local.safetensors',comfy_draft=True)
        self.body = dict(messages=[dict(role='user',content='你好')])
        self.path = '/v1/chat/completions'
        env = patch.dict(os.environ, STRATA_API_KEY='')
        env.start()
        self.addCleanup(env.stop)

    def test_external_never_claims_verification(self):
        with server(handler(self.cfg)) as port:
            info = request(port,'/v1/status')[1]
            self.assertNotIn('t8_glimmer_cpu', info)
            self.assertEqual(info['glimmer_acceleration']['actual'],'unconfirmed')
        self.cfg['comfy_draft'] = False
        with server(handler(self.cfg)) as port:
            self.assertEqual(request(port,'/v1/status')[1]['glimmer_acceleration']['actual'],'regular')

    def test_stream_has_one_role_no_duplicate_and_usage(self):
        with server(handler(self.cfg, Example())) as port:
            code, payload = request(port,self.path,dict(self.body, stream=True))
            self.assertEqual(code,200)
            events = [r[6:] for r in payload.splitlines() if r.startswith(b'data: ')]
            self.assertEqual(events.pop(),b'[DONE]')
            objects = list(map(json.loads, events))
            self.assertEqual(len({o['id'] for o in objects}),1)
            choices = [o['choices'][0] for o in objects]
            self.assertEqual([x['delta'].get('role') for x in choices],['assistant',None,None])
            self.assertEqual(''.join(x['delta'].get('content','') for x in choices),'收到蓝鲸')
            self.assertEqual(choices[-1]['finish_reason'],'length')
            self.assertEqual(objects[-1]['usage']['completion_tokens'],2)
            self.assertEqual(request(port,'/v1/status')[1]['glimmer_acceleration'],objects[-1]['glimmer_acceleration'])

    def test_validation_and_error_unlock(self):
        with server(handler(self.cfg, Example())) as port:
            for invalid in ('fast', True, 0, [], None):
                code,_ = request(port,self.path,dict(self.body, glimmer_draft=invalid))
                self.assertEqual(code,400)
            code,_ = request(port,self.path,dict(self.body, glimmer_draft='on'))
            self.assertEqual(code,502)
            code,payload = request(port,self.path,dict(self.body, glimmer_draft='off'))
            self.assertEqual(code,200)
            self.assertEqual(payload['choices'][0]['message']['content'],'收到蓝鲸')
            self.assertEqual(payload['glimmer_acceleration']['requested'],'off')

    def test_same_origin_and_auth(self):
        cfg = dict(self.cfg, api_key='unit-test')
        with server(handler(cfg, Example())) as port:
            self.assertEqual(request(port,'/v1/status')[0],401)
            self.assertEqual(request(port,self.path,self.body,{'Origin':'https://example.com'})[0],403)
            self.assertEqual(request(port,self.path,self.body,{'Authorization':'Bearer unit-test'})[0],200)

    def test_context_check_no_turns_removed(self):
        body = dict(messages=[{'role':'user','content':'鲸'*2000},
                              {'role':'assistant','content':'收到'},{'role':'user','content':'什么？'}])
        with self.assertRaises(ValueError):
            graph(self.cfg, body)
        text = graph(self.cfg, body, exact_tokens=True)['2']['inputs']['prompt']
        self.assertIn('鲸'*2000, text)
        self.assertIn('收到', text)
        body['messages'][0]['content'] *= 10
        with self.assertRaises(ValueError):
            graph(self.cfg, body, exact_tokens=True)


class TurnCache(unittest.TestCase):
    A, B = 'a' * 32, 'b' * 32

    def test_not_a_disk_or_across_chat_cache(self):
        clock = [25.]
        slot = TurnSlot(clock=lambda:clock[0])
        for key in [None, 1, [], True, {}, 'abc', 'A'*32, 'x'*32, 'a'*31, 'b'*33]:
            self.assertFalse(slot.valid(key))
        self.assertTrue(slot.valid(self.A))
        marker = object()
        def prime():
            slot.take(self.A)
            slot.remember(self.A, [3,4], marker)
            slot.finish()
        prime()
        self.assertIsNone(slot.take(self.B))
        self.assertIsNone(slot.take(self.A))
        prime()
        slot.expire(self.B)
        self.assertEqual(slot.take(self.A), ((3,4),marker))
        self.assertIsNone(slot.take(self.A))
        prime()
        slot.expire(self.A)
        self.assertIsNone(slot.take(self.A))
        prime()
        clock[0] += 300
        slot.expire()
        self.assertIsNone(slot._entry)
        prime()
        clock[0] += 301
        self.assertIsNone(slot.take(self.A))

    def test_forget_during_prefill_cannot_revive_entry(self):
        slot = TurnSlot()
        slot.take(self.A)
        slot.expire(self.A)
        slot.remember(self.A, [3,4], object())
        self.assertIsNone(slot.take(self.A))

    def test_private_slot_requires_exact_active_prefix(self):
        r = object.__new__(Runner)
        r.turns = TurnSlot()
        r.model = types.SimpleNamespace(model=types.SimpleNamespace(config=types.SimpleNamespace(sliding_window=2048)))
        r.state_type = lambda: types.SimpleNamespace(metadata={})
        r.template = [1,2]
        def prime(length=6):
            r._cache = None
            marker = types.SimpleNamespace(metadata=dict(length=length,position=length,pending=[8],
                        penalty_tokens=[9],caches=[{'index':length}],ring_extra=16))
            r.turns.take(self.A)
            r.turns.remember(self.A,[1,2,3,4,5,6],marker)
            return marker
        for row,scope,want in [([1,2,3,4,9,6,7],self.A,4),([1,2,3,4,5,6],self.A,5),
                               ([1,2,3,4,5,6,7],self.B,0),([1,2,3,4,5,6,7],None,0),
                               ([99,2,3,4,5,6,7],self.A,0)]:
            prev = prime()
            saved,count = r.state(row,scope)
            self.assertEqual(count,want)
            self.assertEqual(saved is prev, bool(want))
            if want:
                self.assertEqual(saved.metadata['caches'],[{'index':want}])
                self.assertEqual(saved.metadata['pending'],[])
                self.assertEqual(saved.metadata['penalty_tokens'],[])
        prime(2032)
        self.assertEqual(r.state([1,2,3,4,5,6,7],self.A)[1],0)

    def test_handler_opt_in_and_clear(self):
        class Cached(Example):
            def prepare(self,workflow,mode,*,session=None):
                self.key=session
                return mode
        cfg = dict(model_name='local',context=4096,comfy_name='local.safetensors',comfy_draft=True)
        path='/v1/chat/completions'
        body = dict(messages=[dict(role='user',content='你好')],glimmer_cache_id=self.A)
        runner=Cached()
        runner.turns=TurnSlot()
        with patch.dict(os.environ,STRATA_API_KEY=''),server(handler(cfg,runner)) as port:
            self.assertTrue(request(port,'/health')[1]['glimmer_turn_cache'])
            for invalid in ['1',True,[]]:
                self.assertEqual(request(port,path,dict(body,glimmer_cache_id=invalid))[0],400)
            code,result=request(port,path,body)
            self.assertEqual(code,200)
            self.assertEqual(runner.key,self.A)
            self.assertNotIn(self.A,json.dumps(result))
            self.assertNotIn(self.A,json.dumps(request(port,'/v1/status')[1]))
            runner.turns.take(self.A)
            runner.turns.remember(self.A,[5,6],object())
            self.assertEqual(request(port,'/v1/glimmer/forget',{'glimmer_cache_id':self.A})[0],200)
            self.assertIsNone(runner.turns.take(self.A))
        with patch.dict(os.environ,STRATA_API_KEY=''),server(handler(cfg,Example())) as port:
            self.assertFalse(request(port,'/health')[1]['glimmer_turn_cache'])
            self.assertEqual(request(port,path,body)[0],400)
            self.assertEqual(request(port,'/v1/glimmer/forget',body)[0],400)

if __name__ == '__main__':
    unittest.main()
