"""Video persistence and real isolated decode, with no inference model."""
import base64
import copy
from pathlib import Path
import tempfile
import threading
import unittest
import json
import urllib.request
import urllib.error
from unittest import mock
from serve.video_tasks import VideoStore, validate_state
from tools.test_strata_video import write_video
from serve.media_jobs import sample_video
from serve.video import sampling_options
from serve.test_video import FakeVision
from serve.frontend import ChatTemplate
from serve.server import ByteTokenizer,MockEngine,Service,serve
from tools import strata_video

OWNER='a'*64
PLAN={'start_s':0,'end_s':12,'segments':[{'index':i,'start_s':i*4,'end_s':(i+1)*4,'max_frames':8,'sampling_fps':2} for i in range(3)]}


class VideoTasks(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.time=[1000]
        self.store=VideoStore(self.root,clock=lambda:self.time[0])
    def tearDown(self):
        self.tmp.cleanup()
    def create(self):
        source=self.store.upload(OWNER,base64.b64encode(b'original').decode(),persistent=True)
        task=self.store.create(OWNER,source['id'],{'plan':PLAN,'question':'describe'},'engine-a')
        return source,task
    def state(self):
        return {'notes':[{'start_s':0,'end_s':4,'frames':2,'text':'first window'}], 'times':[0,3], 'empty_segments':0,'phase':'observe'}
    def test_observation_checkpoint_cannot_reuse_a_partial_summary(self):
        _, task = self.create()
        for stale in (dict(evidence='only the first window'), dict(fusion=['old notes'])):
            for implicit in (True, False):
                state = dict(self.state(), **stale)
                if implicit:
                    del state['phase']
                with self.subTest(stale=stale, implicit=implicit), self.assertRaisesRegex(ValueError, 'Observation'):
                    self.store.checkpoint(OWNER, task['id'], 0, state, 'engine-a')
        legacy = dict(notes=[dict(start_s=i, end_s=i+4, frames=1, text='note') for i in (0,4,8)],
                      times=[0,4,8], evidence='all windows')
        validate_state(legacy, PLAN)
        saved = self.store.checkpoint(OWNER, task['id'], 0, self.state(), 'engine-a')
        self.assertEqual(saved['revision'], 1)

    def test_merge_keeps_accepted_groups_and_only_advances_to_their_results(self):
        _,task=self.create()
        def commit(revision, state):
            return self.store.checkpoint(OWNER,task['id'],revision,state,'engine-a')
        base={'notes':[dict(start_s=i,end_s=i+4,frames=1,text='x'*3000) for i in (0,4,8)],
              'times':[0,4,8],'phase':'merge'}
        progress={'round':1,'records':['short','y'*3000,'z'*3000],'next':['first'],'paired':True}
        commit(0,dict(base,merge_state=progress))
        for change in [dict(records=[]),dict(records=['different']),dict(next=[]),dict(next=['changed']),
                       dict(next=['one','two','three']),dict(round=3),dict(paired=False),
                       dict(round=2,records=['first'],next=[])]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                commit(1,dict(base,merge_state={**progress,**change}))
        for invalid in [dict(phase='observe'),dict(phase='complete',evidence='  '),{}]:
            with self.assertRaises(ValueError):
                commit(1,{**base,**invalid})
        results=['first','second']
        commit(1,dict(base,merge_state=dict(progress,next=results)))
        final=dict(base,merge_state={'round':2,'records':results,'next':[]})
        commit(2,final)
        commit(3,dict(final,evidence='video evidence'))
        with self.assertRaises(ValueError):
            commit(4,dict(final,evidence='changed'))
        commit(4,dict(base,phase='fusion',evidence='video evidence',fusion=['dialogue']))
        commit(5,dict(base,phase='complete',evidence='video evidence + dialogue'))

    def test_thirteenth_create_does_not_shorten_shared_source_after_clock_rewind(self):
        source,_ = self.create()
        self.time[0] += 120
        current = self.store.create(OWNER,source['id'],{'plan':PLAN},'engine-a')
        self.time[0] -= 60
        self.store.create(OWNER,source['id'],{'plan':PLAN},'engine-a')
        self.time[0] = current['expires'] - 1
        self.store.cleanup()
        self.assertEqual(self.store.get(OWNER,current['id'],'engine-a')['id'],current['id'])
        self.time[0] += 2
        self.store.cleanup()
        self.assertFalse(self.store._path(source['id'],'.media').exists())

    def test_thirteenth_checkpoint_does_not_shorten_task_or_shared_source(self):
        source,first = self.create()
        self.time[0] += 120
        latest = self.store.create(OWNER,source['id'],{'plan':PLAN},'engine-a')
        self.time[0] -= 220
        saved = self.store.checkpoint(OWNER,first['id'],0,self.state(),'engine-a')
        self.assertEqual(saved['revision'],1)
        self.assertEqual(saved['expires'],first['expires'])
        self.time[0] = latest['expires'] - 1
        self.store.cleanup()
        self.assertEqual(self.store.get(OWNER,latest['id'],'engine-a')['id'],latest['id'])

    def test_thirteenth_normal_checkpoint_renews_and_eventually_expires(self):
        source,task = self.create()
        self.time[0] += 180
        saved = self.store.checkpoint(OWNER,task['id'],0,self.state(),'engine-a')
        self.assertEqual(saved['expires'],task['expires']+180)
        self.time[0] = task['expires'] + 1
        self.store.cleanup()
        self.assertEqual(self.store.get(OWNER,task['id'],'engine-a')['revision'],1)
        self.time[0] = saved['expires']
        self.store.cleanup()
        self.assertFalse(self.store._path(source['id'],'.media').exists())

    def test_restart_resumes_only_committed_progress(self):
        source,task=self.create()
        saved=self.store.checkpoint(OWNER,task['id'],0,self.state(),'engine-a')
        restarted=VideoStore(self.root,clock=lambda:self.time[0])
        self.assertEqual(restarted.get(OWNER,task['id'],'engine-a')['state'],saved['state'])
        self.assertEqual(len(list((self.root/'.video-tasks').glob('*.media'))),1)
        with self.assertRaises(ValueError):restarted.get('b'*64,task['id'],'engine-a')
        with self.assertRaises(ValueError):restarted.get(OWNER,task['id'],'engine-b')
    def test_conflicting_pages_cannot_rewrite_committed_windows(self):
        _,task=self.create()
        self.store.checkpoint(OWNER,task['id'],0,self.state(),'engine-a')
        with self.assertRaises(ValueError):self.store.checkpoint(OWNER,task['id'],0,self.state(),'engine-a')
        state=self.state();state['notes'][0]['text']='rewritten'
        with self.assertRaises(ValueError):self.store.checkpoint(OWNER,task['id'],1,state,'engine-a')
    def test_incomplete_window_cannot_claim_completion_or_frame_times(self):
        state=self.state();state['phase']='complete'
        with self.assertRaises(ValueError):validate_state(state,PLAN)
        state=self.state();state['times']=[0,6]
        with self.assertRaises(ValueError):validate_state(state,PLAN)
        state=self.state();state['times']=[]
        with self.assertRaises(ValueError):validate_state(state,PLAN)

    def test_saved_frame_time_belongs_to_its_committed_window(self):
        plan={'start_s':0,'end_s':2,'source_rate':True,'estimated_frames':4,
              'segments':[{'index':i,'start_s':i,'end_s':i+1,'max_frames':2,
                           'sampling_strategy':'source','sampling_fps':2} for i in range(2)]}
        notes=[{'start_s':i,'end_s':i+1,'frames':2,'text':'window'} for i in range(2)]
        validate_state({'notes':notes,'times':[-1e-12,.5,1,1.4],'phase':'observe'},plan)
        with self.assertRaisesRegex(ValueError,'different video window'):
            validate_state({'notes':notes,'times':[0,1.3,1.5,1.7],'phase':'observe'},plan)
    def test_modified_original_invalidates_resume(self):
        source,task=self.create()
        (self.root/'.video-tasks'/(source['id']+'.media')).write_bytes(b'modified')
        with self.assertRaises(ValueError):self.store.get(OWNER,task['id'],'engine-a')
    def test_ninth_create_reclaims_expired_task_slots_without_reopening_list(self):
        source, old = self.create()
        task_path = self.store._path(old['id'], '.task.json')
        record = json.loads(task_path.read_text(encoding='utf-8'))
        # Fill the real 128-task boundary using individually valid records.
        for index in range(127):
            identity = f'{index:032x}'
            target = self.store._path(identity, '.task.json')
            self.assertFalse(target.exists())
            target.write_text(json.dumps({**record, 'id':identity}), encoding='utf-8')
        self.assertEqual(len(list(self.store.root.glob('*.task.json'))), 128)
        self.time[0] = old['expires'] - 60
        # Upload a different source while all original task records are still valid
        # BEFORE the saved-task deadline, so upload's cleanup cannot help.
        new = self.store.upload(OWNER, 'ZnJlc2ggc291cmNl')
        self.time[0] += 120
        self.assertLess(self.time[0], new['expires'])
        recovered = self.store.create(OWNER, new['id'], {'plan':PLAN}, 'engine-a')
        self.assertEqual(recovered['revision'], 0)
        self.assertEqual(len(list(self.store.root.glob('*.task.json'))), 1)
        self.assertFalse(self.store._path(source['id'], '.media').exists())

    def test_ninth_expired_task_cannot_block_direct_source_cleanup(self):
        source, old = self.create()
        self.time[0] += 600
        current = self.store.create(OWNER, source['id'], {'plan':PLAN}, 'engine-a')
        current_path = self.store._path(current['id'], '.task.json')
        # Simulate the most recent task's record being cleared independently
        # (e.g. manual recovery); the source still has a valid lease.
        current_path.unlink()
        self.time[0] = old['expires'] + 1
        self.assertLess(self.time[0], current['expires'])
        self.assertTrue(self.store._path(old['id'], '.task.json').exists())
        media = self.store._path(source['id'], '.media')
        self.assertTrue(media.exists())
        self.assertEqual(self.store.delete_source(OWNER, source['id']), {'deleted':True})
        self.assertFalse(media.exists())

    def test_ninth_clearing_last_live_task_does_not_orphan_its_source(self):
        source, old = self.create()
        self.time[0] += 600
        current = self.store.create(OWNER, source['id'], {'plan':PLAN}, 'engine-a')
        self.time[0] = old['expires'] + 1
        self.assertTrue(self.store._path(old['id'], '.task.json').exists())
        media = self.store._path(source['id'], '.media')
        self.assertTrue(media.exists())
        self.assertEqual(self.store.delete(OWNER, current['id']), {'deleted':True})
        self.assertFalse(media.exists(), 'an expired sibling must not retain the media')

    def test_ninth_live_task_still_prevents_direct_source_cleanup(self):
        source, task = self.create()
        with self.assertRaisesRegex(ValueError, 'Clear the saved task'):
            self.store.delete_source(OWNER, source['id'])
        self.assertEqual(self.store.get(OWNER,task['id'],'engine-a')['source_id'], source['id'])

    def test_expiry_quota_and_cancel_leave_no_partial_source(self):
        source,task=self.create();self.time[0]+=86401;self.store.cleanup()
        self.assertEqual(list((self.root/'.video-tasks').glob('*')),[])
        small=VideoStore(self.root,quota=2)
        with self.assertRaises(ValueError):small.upload(OWNER,'YWJj')
        event=threading.Event();event.set()
        with self.assertRaises(InterruptedError):self.store.upload(OWNER,'YWJj',cancel=event)
        self.assertEqual(list((self.root/'.video-tasks').glob('*')),[])
    def test_clear_removes_original_and_private_records(self):
        source,task=self.create();self.store.delete(OWNER,task['id'])
        self.assertEqual(list((self.root/'.video-tasks').glob('*')),[])
    def test_source_handles_are_not_paths_and_owner_is_not_stored(self):
        source,task=self.create()
        self.assertNotIn(OWNER,(self.root/'.video-tasks'/(task['id']+'.task.json')).read_text())
        with self.assertRaises(ValueError):
            with self.store.source('../outside',OWNER):pass
    def test_real_twelve_second_video_reuses_one_source_for_all_windows(self):
        video=self.root/'fixture.mp4';write_video(video,[i/24 for i in range(288)],rate=24)
        source=self.store.upload(OWNER,base64.b64encode(video.read_bytes()).decode(),persistent=True)
        all_times=[]
        for segment in PLAN['segments']:
            request={**segment,'mode':'frames','allow_empty_segment':True}
            with self.store.source(source['id'],OWNER) as (path,_):
                result=sample_video(path,sampling_options(request))
            origin=result['manifest']['source']['time_origin_s']
            all_times.extend(f['source_timestamp_s']-origin for f in result['part']['frames'])
        self.assertEqual(len(all_times),24)
        self.assertEqual(all_times[0],0)
        self.assertGreater(all_times[-1],11)
        self.assertEqual(len(list((self.root/'.video-tasks').glob('*.media'))),1)
    def test_http_restart_keeps_owned_task_and_source_sampling_without_loading(self):
        import serve.server as server
        tok=ByteTokenizer();engine=MockEngine(tok,'no inference')
        vision=FakeVision(self.root);svc=Service(engine,tok,ChatTemplate(Path(server.__file__).with_name('chat_template.jinja')),vision=vision)
        svc.api_key='secret'
        video=self.root/'fixture.mp4';write_video(video,[i/24 for i in range(288)],rate=24)
        with mock.patch.object(server,'ROOT',self.root),mock.patch.object(engine,'generate',side_effect=AssertionError('must not infer')):
            http=serve(svc,port=0)
            def post(path,body,owner=OWNER,key='secret'):
                request=urllib.request.Request(f'http://127.0.0.1:{http.server_port}'+path,data=json.dumps({**body,'owner':owner}).encode(),
                    headers={'Content-Type':'application/json','Authorization':'Bearer '+key})
                try:
                    with urllib.request.urlopen(request,timeout=10) as response:return response.status,json.loads(response.read())
                except urllib.error.HTTPError as error:return error.code,json.loads(error.read())
            try:
                status,source=post('/v1/video/sources',{'data':base64.b64encode(video.read_bytes()).decode(),'persistent':True})
                self.assertEqual(status,200)
                status,task=post('/v1/video/tasks',{'source_id':source['id'],'config':{'plan':PLAN,'question':'describe'}})
                self.assertEqual(status,200)
                status,saved=post('/v1/video/tasks/checkpoint',{'id':task['id'],'revision':0,'state':self.state()})
                self.assertEqual(status,200,saved)
                self.assertEqual(post('/v1/video/tasks/get',{'id':task['id']},owner='b'*64)[0],400)
                self.assertEqual(post('/v1/video/tasks/get',{'id':task['id']},key='wrong')[0],401)
                for segment in PLAN['segments']:
                    status,result=post('/v1/video/sample',{'source_id':source['id'],**segment,'allow_empty_segment':True})
                    self.assertEqual(status,200,result)
                    self.assertAlmostEqual(result['manifest']['sampling']['end_s'],segment['end_s'],delta=1/24)
                http.shutdown();http.server_close();http=serve(svc,port=0)
                self.assertEqual(post('/v1/video/tasks/get',{'id':task['id']})[1]['state'],self.state())
                self.assertEqual(vision.calls,[])
            finally:http.shutdown();http.server_close()
    def test_adaptive_real_decode_keeps_coverage_and_brackets_a_scene_change(self):
        from fractions import Fraction
        import av
        import numpy as np
        path=self.root/'cut.mp4'
        with av.open(str(path),'w') as output:
            stream=output.add_stream('libx264',rate=24);stream.width=96;stream.height=64;stream.pix_fmt='yuv420p'
            stream.codec_context.options={'bf':'0','threads':'1','preset':'ultrafast'}
            for i in range(192):
                frame=av.VideoFrame.from_ndarray(np.full((64,96,3),30 if i<57 else 220,dtype=np.uint8),format='rgb24')
                frame.pts=i;frame.time_base=Fraction(1,24)
                for packet in stream.encode(frame):output.mux(packet)
            for packet in stream.encode():output.mux(packet)
        original=strata_video.sample_video(path,sampling_fps=1,max_frames=8)
        unchanged=strata_video.sample_video(path,sampling_fps=1,max_frames=8,sampling_strategy='uniform')
        self.assertEqual(original.manifest,unchanged.manifest)
        self.assertEqual([f.image.tobytes() for f in original.frames],[f.image.tobytes() for f in unchanged.frames])
        adaptive=strata_video.sample_video(path,sampling_fps=1,max_frames=8,sampling_strategy='adaptive')
        strata_video.validate_manifest(adaptive.manifest,8)
        times=[f.source_timestamp_s for f in adaptive.frames]
        self.assertTrue(any(2.1<t<2.375 for t in times),times)
        self.assertTrue(any(2.375<=t<2.7 for t in times),times)
        self.assertGreater(times[-1],7.5)
        self.assertEqual(adaptive.manifest['sampling']['end_s'],8)


    def test_third_audit_atomic_initial_transcript_survives_immediate_restart(self):
        source=self.store.upload(OWNER,base64.b64encode(b'original').decode(),persistent=True)
        config={'plan':PLAN,'question':'describe','asr':True}
        speech={'contract_version':1,'timeline':'input','status':'complete','source':'provided_subtitle',
                'timing_precision':'provided','cues':[{'id':'manual-1','start_s':1,'end_s':2,'text':'manual cue'}]}
        created=self.store.create(OWNER,source['id'],config,'engine-a',initial_speech=speech)
        self.assertEqual(created['revision'],0)
        restarted=VideoStore(self.root,clock=lambda:self.time[0])
        restored=restarted.get(OWNER,created['id'],'engine-a')
        self.assertEqual(restored['state']['speech'],speech)
        self.assertEqual(restored['state']['notes'],[])
        invalid={**speech,'cues':[dict(speech['cues'][0],end_s=0)]}
        with self.assertRaises(ValueError):
            self.store.create(OWNER,source['id'],config,'engine-a',initial_speech=invalid)
        self.assertEqual([row['id'] for row in self.store.list(OWNER)['tasks']],[created['id']])

    def test_third_audit_checkpoint_cannot_rewrite_confirmed_frame_times(self):
        _,task=self.create()
        saved=self.store.checkpoint(OWNER,task['id'],0,self.state(),'engine-a')
        state=self.state()
        state['times']=[.2,3.5]
        with self.assertRaisesRegex(ValueError,'frame times cannot be rewritten'):
            self.store.checkpoint(OWNER,task['id'],1,state,'engine-a')
        self.assertEqual(self.store.get(OWNER,task['id'],'engine-a')['state'],saved['state'])

    def test_third_audit_completed_checkpoint_cannot_lose_evidence(self):
        _,task=self.create()
        state={'notes':[{'start_s':s['start_s'],'end_s':s['end_s'],'frames':1,'text':'confirmed'} for s in PLAN['segments']],
               'times':[0,4,8],'empty_segments':0,'phase':'complete','evidence':'full video evidence'}
        self.store.checkpoint(OWNER,task['id'],0,state,'engine-a')
        reverted={k:v for k,v in state.items() if k!='evidence'}
        reverted['phase']='observe'
        with self.assertRaisesRegex(ValueError,'Completed video evidence cannot be rewritten'):
            self.store.checkpoint(OWNER,task['id'],1,reverted,'engine-a')
        actual=self.store.get(OWNER,task['id'],'engine-a')
        self.assertEqual(actual['state'],state)
        self.assertEqual(actual['revision'],1)



    def test_third_audit_initial_speech_is_published_via_http_before_any_checkpoint(self):
        import serve.server as server
        tokenizer=ByteTokenizer()
        engine=MockEngine(tokenizer,'must not infer')
        service=Service(engine,tokenizer,ChatTemplate(Path(server.__file__).with_name('chat_template.jinja')))
        service.api_key='fixture-secret'
        speech={'contract_version':1,'timeline':'input','status':'complete','source':'provided_subtitle',
                'timing_precision':'provided','cues':[{'id':'cue-1','start_s':1,'end_s':2,'text':'retained via HTTP'}]}
        with mock.patch.object(server,'ROOT',self.root),mock.patch.object(engine,'generate',side_effect=AssertionError('must not infer')):
            http=serve(service,port=0)
            def post(path,body):
                request=urllib.request.Request(f'http://127.0.0.1:{http.server_port}/v1/video/'+path,
                    data=json.dumps({**body,'owner':OWNER}).encode(),
                    headers={'Content-Type':'application/json','Authorization':'Bearer fixture-secret'})
                try:
                    with urllib.request.urlopen(request,timeout=10) as response:
                        return response.status,json.loads(response.read())
                except urllib.error.HTTPError as error:
                    return error.code,json.loads(error.read())
            try:
                status,source=post('sources',{'data':base64.b64encode(b'original').decode()})
                self.assertEqual(status,200)
                status,task=post('tasks',{'source_id':source['id'],'config':{'plan':PLAN,'asr':True},'initial_speech':speech})
                self.assertEqual(status,200,task)
                status,saved=post('tasks/get',{'id':task['id']})
                self.assertEqual(status,200,saved)
                self.assertEqual(saved['revision'],0)
                self.assertEqual(saved['state']['speech'],speech)
                wrong=copy.deepcopy(saved['state'])
                wrong['speech']['cues'][0]['text']='incorrect replacement'
                status,rejected=post('tasks/checkpoint',{'id':task['id'],'revision':0,'state':wrong})
                self.assertEqual(status,400,rejected)
                self.assertIn('Committed speech evidence',rejected['error']['message'])
                self.assertEqual(post('tasks/get',{'id':task['id']})[1]['state']['speech'],speech)
            finally:
                http.shutdown()
                http.server_close()

    def test_fifth_audit_fusion_reduction_checkpoint_survives_restart_and_checks_shape(self):
        _, task=self.create()
        records=['result '+str(i)+'x'*2990 for i in range(4)]
        notes=[{'start_s':s['start_s'],'end_s':s['end_s'],'frames':1,'text':'observed'} for s in PLAN['segments']]
        state={'notes':notes,'times':[0,4,8],'empty_segments':0,'phase':'fusion','evidence':'old visual notes',
               'fusion':records,'fusion_reduce':{'round':0,'next':['already reduced']}}
        saved=self.store.checkpoint(OWNER,task['id'],0,state,'engine-a')
        restarted=VideoStore(self.root,clock=lambda:self.time[0])
        self.assertEqual(restarted.get(OWNER,task['id'],'engine-a')['state'],saved['state'])
        invalid=copy.deepcopy(state)
        invalid['fusion_reduce']['next']=['one','two','surplus result']
        with self.assertRaisesRegex(ValueError,'Invalid audio fusion reduction'):
            self.store.checkpoint(OWNER,task['id'],1,invalid,'engine-a')
        self.assertEqual(restarted.get(OWNER,task['id'],'engine-a')['revision'],1)

    def test_fifth_boundary_fusion_revision_keeps_audio_and_final_evidence(self):
        source=self.store.upload(OWNER,base64.b64encode(b'source').decode())
        speech={'contract_version':1,'timeline':'input','status':'complete','source':'provided_subtitle',
                'timing_precision':'provided','cues':[{'id':'s1','start_s':1,'end_s':2,'text':'timed dialogue'}]}
        task=self.store.create(OWNER,source['id'],{'plan':PLAN,'asr':True},'engine-a',initial_speech=speech)
        notes=[{'start_s':s['start_s'],'end_s':s['end_s'],'frames':1,'text':'record'} for s in PLAN['segments']]
        state={'notes':notes,'times':[0,4,8],'empty_segments':0,'phase':'fusion','evidence':'visual','speech':speech,
               'fusion':['group '+str(i) for i in range(7)],
               'fusion_reduce':{'round':1,'records':['p1','p2','p3','p4'],'next':['accepted pair']}}
        first=self.store.checkpoint(OWNER,task['id'],0,state,'engine-a')
        self.assertEqual(first['state']['fusion_reduce']['records'],['p1','p2','p3','p4'])
        bad=copy.deepcopy(state)
        bad['fusion_reduce']['round']=2
        with self.assertRaisesRegex(ValueError,'Invalid audio fusion reduction'):
            self.store.checkpoint(OWNER,task['id'],1,bad,'engine-a')
        completed={k:v for k,v in state.items() if k not in ('fusion','fusion_reduce')}
        completed.update(phase='complete',evidence='final with timed dialogue')
        self.store.checkpoint(OWNER,task['id'],1,completed,'engine-a')
        self.assertEqual(self.store.get(OWNER,task['id'],'engine-a')['state'],completed)

    def test_sixth_audit_persisted_fusion_cannot_be_rewritten_or_reverted(self):
        _,task=self.create()
        notes=[{'start_s':s['start_s'],'end_s':s['end_s'],'frames':1,'text':'observed'} for s in PLAN['segments']]
        original={'notes':notes,'times':[0,4,8],'empty_segments':0,'phase':'fusion','evidence':'visual',
                  'fusion':['good 1','good 2','good 3','good 4'],
                  'fusion_reduce':{'round':0,'next':['accepted pair']}}
        self.store.checkpoint(OWNER,task['id'],0,original,'engine-a')
        for variant in ('replace accepted','replace raw group','step backwards','skip pending pair'):
            with self.subTest(variant=variant):
                _,trial=self.create()
                self.store.checkpoint(OWNER,trial['id'],0,original,'engine-a')
                bad=copy.deepcopy(original)
                if variant=='replace accepted':bad['fusion_reduce']['next'][0]='different'
                if variant=='replace raw group':bad['fusion'][0]='different'
                if variant=='step backwards':bad.update(phase='merge');bad.pop('fusion_reduce')
                if variant=='skip pending pair':bad['fusion_reduce']={'round':1,'records':['accepted pair','missing pair'],'next':[]}
                with self.assertRaisesRegex(ValueError,'Committed audio fusion'):
                    self.store.checkpoint(OWNER,trial['id'],1,bad,'engine-a')
                self.assertEqual(self.store.get(OWNER,trial['id'],'engine-a')['state'],original)
        second=copy.deepcopy(original);second['fusion_reduce']['next'].append('second pair')
        self.store.checkpoint(OWNER,task['id'],1,second,'engine-a')
        advanced=copy.deepcopy(second);advanced['fusion_reduce']={'round':1,'records':second['fusion_reduce']['next'],'next':['combined']}
        self.assertEqual(self.store.checkpoint(OWNER,task['id'],2,advanced,'engine-a')['revision'],3)

    def test_sixth_audit_asr_positive_offset_clips_only_the_out_of_day_audio(self):
        shifted=self.fixture_corrected_asr(.5,86399.25,86400)
        self.assertEqual([c['id'] for c in shifted['cues']],['speech-0'])
        self.assertAlmostEqual(shifted['cues'][0]['start_s'],86399.85)
        self.assertEqual(shifted['cues'][0]['end_s'],86400)
        self.assertEqual(shifted['cues'][0]['text'],'crosses boundary')
        self.assertTrue(shifted['requires_review'])
        self.assertEqual(shifted['time_correction'],{'clipped_cues':1,'dropped_cues':1})

    def fixture_corrected_asr(self,offset,start,end):
        import contextlib
        from types import SimpleNamespace
        import numpy
        from serve.asr import manager, config
        raw={'status':'finalized','text':'crosses boundary outside the bound','audio_samples_16k':12000,
             'segments':[{'segment_id':0,'start_sample':1600,'end_sample':7200,'text':'crosses boundary'},
                         {'segment_id':1,'start_sample':8000,'end_sample':10400,'text':'outside the bound'}]}
        clock={'status':'ready','window_start_s':start,'window_end_s':end,'pcm':numpy.zeros(12000,dtype=numpy.float32)}
        worker=manager.AsrManager(self.root)
        def spawn(argv,**kwargs):
            job=json.loads(Path(argv[-1]).read_text(encoding='utf-8'))
            Path(job['result']).write_text(json.dumps(raw),encoding='utf-8')
            return SimpleNamespace(poll=lambda:0,returncode=0)
        with contextlib.ExitStack() as stack:
            for path,value in (
                ('serve.media_jobs.extract_audio',clock), ('serve.asr.config.availability',{'supported':True}),
                ('serve.asr.manager.resource_lease',contextlib.nullcontext()),
            ):stack.enter_context(mock.patch(path,return_value=value))
            stack.enter_context(mock.patch.object(worker,'_signature',return_value={}))
            stack.enter_context(mock.patch.object(worker,'_runtime_signature',return_value='fixture-cpu'))
            stack.enter_context(mock.patch.object(manager.subprocess,'Popen',side_effect=spawn))
            stack.enter_context(mock.patch('serve.winjob.contain'))
            return worker.transcribe(__import__('io').BytesIO(b'synthetic wave'),{'offset_ms':round(offset*1000)})

    def test_sixth_boundary_negative_offset_keeps_overlap_and_reports_clipping(self):
        shifted=self.fixture_corrected_asr(-.5,.1,.85)
        self.assertEqual([c['id'] for c in shifted['cues']],['speech-0','speech-1'])
        self.assertAlmostEqual(shifted['cues'][0]['start_s'],0)
        self.assertAlmostEqual(shifted['cues'][0]['end_s'],.05)
        self.assertAlmostEqual(shifted['cues'][1]['start_s'],.1)
        self.assertEqual(shifted['time_correction'],{'clipped_cues':1,'dropped_cues':0})
        outside=self.fixture_corrected_asr(-.9,.2,.95)
        self.assertEqual(outside['cues'],[])
        self.assertTrue(outside['requires_review'])
        self.assertEqual(outside['time_correction'],{'clipped_cues':0,'dropped_cues':2})

    def test_sixth_boundary_srt_multiline_cue_round_trips_without_becoming_three_cues(self):
        import shutil
        import subprocess
        from serve.asr.contract import subtitle_text
        node=shutil.which('node')
        if node is None:self.skipTest('browser JS runtime is not installed')
        script=Path(__file__).with_name('web')/'speech-analysis.js'
        value={'contract_version':1,'timeline':'input','status':'complete',
               'cues':[{'id':'one','start_s':.0001,'end_s':.0002,'text':'first paragraph\r\n  \r\n \r\nsecond paragraph'}]}
        code="process.stdout.write(require(process.argv[1]).srt(JSON.parse(process.argv[2])));"
        payload=subprocess.check_output([node,'-e',code,str(script),json.dumps(value)],encoding='utf-8',timeout=20)
        got=subtitle_text(payload)
        self.assertEqual(len(got['cues']),1)
        self.assertEqual(got['cues'][0]['text'],'first paragraph\nsecond paragraph')
        self.assertEqual(got['cues'][0]['end_s'],.001)
    def test_eighth_audit_failed_task_publication_does_not_promote_private_video_retention(self):
        from serve import video_tasks
        uploaded=self.store.upload(OWNER,base64.b64encode(b'fixture original').decode(),persistent=False)
        marker=self.store.root/(uploaded['id']+'.source.json')
        before=marker.read_bytes()
        write=video_tasks._atomic
        def publish(path,data):
            if path.name.endswith('.task.json'):raise PermissionError('fixture cannot publish task')
            return write(path,data)
        with mock.patch.object(video_tasks,'_atomic',side_effect=publish):
            with self.assertRaisesRegex(PermissionError,'cannot publish task'):
                self.store.create(OWNER,uploaded['id'],{'plan':PLAN},'engine-a')
        self.assertEqual(marker.read_bytes(),before)
        self.assertEqual(self.store.list(OWNER),{'tasks':[]})
        task=self.store.create(OWNER,uploaded['id'],{'plan':PLAN},'engine-a')
        self.assertEqual(self.store.get(OWNER,task['id'],'engine-a')['revision'],0)
        self.assertTrue(json.loads(marker.read_bytes())['persistent'])

    def test_eighth_audit_locked_expired_task_is_not_advertised_as_recoverable(self):
        _,old=self.create()
        self.time[0]+=300
        _,latest=self.create()
        self.time[0]+=86401-300
        marker=self.store.root/(old['id']+'.task.json')
        remove=Path.unlink
        def unlink(path,*args,**kwargs):
            if path==marker:raise PermissionError('fixture expired task locked')
            return remove(path,*args,**kwargs)
        with mock.patch.object(Path,'unlink',new=unlink):
            visible=self.store.list(OWNER)['tasks']
            self.assertTrue(marker.is_file())
            self.assertEqual([t['id'] for t in visible],[latest['id']])
        self.store.cleanup()
        self.assertFalse(marker.exists())

    def test_eighth_audit_disappearing_sibling_during_quota_count_keeps_new_checkpoint(self):
        _,task=self.create()
        stale=self.store.root/'other-worker-finished.tmp'
        stale.write_bytes(b'not a saved document')
        old_lstat=Path.lstat
        deleted=False
        def lstat(path,*args,**kwargs):
            nonlocal deleted
            if path==stale and not deleted:
                deleted=True
                path.unlink()
                raise FileNotFoundError('fixture sibling vanished')
            return old_lstat(path,*args,**kwargs)
        with mock.patch.object(Path,'lstat',new=lstat):
            observed=self.store.checkpoint(OWNER,task['id'],0,self.state(),'engine-a')
        self.assertTrue(deleted)
        self.assertEqual(observed['revision'],1)
        self.assertEqual(self.store.get(OWNER,task['id'],'engine-a')['state'],self.state())



    def test_eighth_boundary_twelve_second_decode_checkpoints_retry_failed_commit(self):
        from serve import video_tasks
        path=self.root/'long-fixture.mp4'
        write_video(path,[i/24 for i in range(288)],rate=24)
        source=self.store.upload(OWNER,base64.b64encode(path.read_bytes()).decode(),persistent=False)
        task=self.store.create(OWNER,source['id'],{'plan':PLAN,'mode':'frames'},'engine-a')
        notes=[];times=[];revision=0
        for segment in PLAN['segments']:
            request={**segment,'mode':'frames','allow_empty_segment':True}
            with self.store.source(source['id'],OWNER) as (original,_):
                sampled=sample_video(original,sampling_options(request))
            origin=sampled['manifest']['source']['time_origin_s']
            frame_times=[row['source_timestamp_s']-origin for row in sampled['part']['frames']]
            notes.append({'start_s':segment['start_s'],'end_s':segment['end_s'],'frames':len(frame_times),'text':'fixture visible evidence'})
            times.extend(frame_times)
            checkpoint={'notes':notes,'times':times,'empty_segments':0,'phase':'observe'}
            if segment['index']==1:
                write=video_tasks._atomic
                def unavailable(record,state):
                    if record.name.endswith('.task.json'):raise PermissionError('fixture mid-video write blocked')
                    return write(record,state)
                with mock.patch.object(video_tasks,'_atomic',side_effect=unavailable):
                    with self.assertRaisesRegex(PermissionError,'mid-video write blocked'):
                        self.store.checkpoint(OWNER,task['id'],revision,checkpoint,'engine-a')
                previous=self.store.get(OWNER,task['id'],'engine-a')
                self.assertEqual(previous['revision'],revision)
                self.assertEqual(len(previous['state']['notes']),1)
            saved=self.store.checkpoint(OWNER,task['id'],revision,checkpoint,'engine-a')
            revision=saved['revision']
        final=self.store.get(OWNER,task['id'],'engine-a')
        self.assertEqual(final['revision'],3)
        self.assertEqual(len(final['state']['times']),24)
        self.assertEqual(final['state']['times'][0],0)
        self.assertGreater(final['state']['times'][-1],11)

    def test_eighth_boundary_real_windows_lock_keeps_expired_record_off_the_list(self):
        import os
        if os.name!='nt':self.skipTest('requires Windows file sharing semantics')
        _,old=self.create()
        marker=self.store.root/(old['id']+'.task.json')
        with marker.open('rb') as holding:
            self.time[0]+=86401
            self.assertEqual(self.store.list(OWNER)['tasks'],[])
            self.assertTrue(marker.is_file(),'this fixture must keep the expired record locked')
            self.assertGreater(len(holding.read()),0)
        self.store.cleanup()
        self.assertFalse(marker.exists())

if __name__=='__main__':unittest.main()
