"""T8 endpoints used by both engine generations, after each server's ingress guards."""
import json
import threading
from serve import video as video_api
from serve.video_tasks import runtime_context

MEDIA_GET = frozenset(('/v1/video/capabilities','/v1/asr/capabilities','/v1/asr/status','/v1/asr/settings'))
MEDIA_POST = frozenset(('/v1/video/sources','/v1/video/sources/delete','/v1/video/tasks','/v1/video/tasks/list',
    '/v1/video/tasks/get','/v1/video/tasks/checkpoint','/v1/video/tasks/delete','/v1/video/sample',
    '/v1/video/transcribe','/v1/audio/transcribe','/v1/asr/settings','/v1/asr/transcript/parse'))


def reads_pictures(svc):
    # Upstream shape engines may read pictures in-process, without svc.vision.
    # Trust only the running engine's images=1, not the mere presence of a projector.
    capability=getattr(svc,'has_vision',None)
    return bool(capability()) if callable(capability) else getattr(svc,'vision',None) is not None


def media_get(self, path, svc, ROOT):
    if path == '/v1/video/capabilities':
        if self._authorized():
            self._json(200, {'contract_version':1, 'source_handles':True, 'checkpoints':True,
                             'max_source_bytes':128*1024**2, 'retention_s':86400,
                             'runtime_context':runtime_context(svc,ROOT)})
        return
    elif path in ('/v1/asr/capabilities', '/v1/asr/status', '/v1/asr/settings'):
        if self._authorized():
            from serve.asr import config as asr_config
            if path.endswith('/capabilities'):
                self._json(200, asr_config.availability(ROOT))
            elif path.endswith('/settings'):
                if not self._foreign_origin():
                    self._json(200,{'settings':asr_config.load(ROOT),'capabilities':asr_config.availability(ROOT)})
                else:
                    self._json(403,{'error':{'message':'ASR paths are only available to this server page or an authenticated non-browser client'}})
            else:
                worker = getattr(svc, 'asr_manager', None)
                self._json(200, worker.progress() if worker else {'phase':'idle'})


def media_post(self, path, req, svc, ROOT, video_store, RequestCancelled):
    if path in ('/v1/video/sources', '/v1/video/sources/delete', '/v1/video/tasks', '/v1/video/tasks/list',
                '/v1/video/tasks/get', '/v1/video/tasks/checkpoint', '/v1/video/tasks/delete'):
        if path == '/v1/video/sources':
            if set(req)-{'owner','data','persistent','name'}:
                raise ValueError('Invalid video source upload')
            self.cancel=threading.Event();self._watch_client(self.cancel)
            try:
                result = video_store.upload(req.get('owner'), req.get('data'),
                    persistent=req.get('persistent',False), name=req.get('name','video'),cancel=self.cancel)
            except InterruptedError:raise RequestCancelled()
        elif path == '/v1/video/tasks/list':
            result = video_store.list(req.get('owner'))
        elif path == '/v1/video/sources/delete':
            result = video_store.delete_source(req.get('owner'),req.get('source_id'))
        elif path == '/v1/video/tasks/get':
            result = video_store.get(req.get('owner'), req.get('id'), runtime_context(svc,ROOT))
        elif path == '/v1/video/tasks/delete':
            result = video_store.delete(req.get('owner'), req.get('id'))
        elif path == '/v1/video/tasks/checkpoint':
            result = video_store.checkpoint(req.get('owner'), req.get('id'), req.get('revision'),
                                            req.get('state'), runtime_context(svc,ROOT))
        else:
            result = video_store.create(req.get('owner'), req.get('source_id'), req.get('config'),
                                        runtime_context(svc,ROOT), initial_speech=req.get('initial_speech'))
        self._json(200,result)
        return
    if path in ('/v1/video/sample', '/v1/video/transcribe', '/v1/audio/transcribe'):
        self.cancel = threading.Event()
        self._watch_client(self.cancel)
    if path in ('/v1/video/transcribe','/v1/audio/transcribe'):
        from serve.asr.integration import manager as speech_manager, gpu_scope
        try:
            if path == '/v1/video/transcribe' and 'source_id' in req:
                if set(req)-{'source_id','owner','start_s','end_s','audio_track','channel','language','context','offset_ms','expected_device'}:
                    raise ValueError('Invalid ASR source settings')
                with video_store.source(req['source_id'],req.get('owner')) as (source,_):
                    options = {k:v for k,v in req.items() if k not in ('owner','source_id')}
                    result = speech_manager(svc,ROOT).transcribe(source, options, self.cancel, gpu_scope=lambda:gpu_scope(svc))
            else:
                result = speech_manager(svc, ROOT).upload(req, self.cancel, gpu_scope=lambda: gpu_scope(svc),
                    max_bytes=(256 if path=='/v1/audio/transcribe' else 128)*1024**2)
        except InterruptedError:
            raise RequestCancelled()
        except (RuntimeError, TimeoutError) as error:
            self._json(409, {'error': {'type':'asr_error','message':str(error)}})
            return
        self._json(200, result)
        return
    if path == '/v1/asr/settings':
        if not self._own_page('the ASR configuration can be changed'):
            return
        from serve.asr import config as asr_config
        self._json(200, {'settings':asr_config.save(ROOT,req),'capabilities':asr_config.availability(ROOT)})
        return
    if path == '/v1/asr/transcript/parse':
        from serve.asr import contract as speech_contract
        if set(req)-{'text','timeline','origin_s'} or not isinstance(req.get('text'),str):
            raise ValueError('Expected a timed subtitle text payload')
        text = req['text'].lstrip('\ufeff \t\r\n').strip()
        if len(text.encode('utf-8')) > speech_contract.MAX_BYTES:
            raise ValueError('Timed transcript exceeds 2 MiB')
        timeline = req.get('timeline','input')
        origin = speech_contract.number(req.get('origin_s',0),'subtitle origin')
        if text.startswith('{'):
            value = json.loads(text)
            if 'cues' in value:
                result = speech_contract.shift_timeline(speech_contract.transcript(value), origin)
            else:
                result = speech_contract.from_confucius(value,origin_s=origin,timeline=timeline)
        else:
            result = speech_contract.subtitle_text(text,offset_s=origin,timeline=timeline)
        self._json(200,result)
        return
    if path == '/v1/video/sample':
        if not reads_pictures(svc):
            raise ValueError('Video sampling requires a vision-enabled model')
        if req.get('mode') == 'native' and 'native' not in svc.v1_status()['capabilities']['video']['modes']:
            raise ValueError('Native video is not enabled in this server')
        try:
            if 'source_id' in req:
                if 'data' in req:
                    raise ValueError('Send one video source')
                from serve.media_jobs import sample_video
                with video_store.source(req['source_id'],req.get('owner')) as (source,_):
                    result = sample_video(source,video_api.sampling_options(req),cancel=self.cancel)
            else:
                result = video_api.sample_upload_isolated(req, cancel=self.cancel)
        except (video_api.VideoCancelled, InterruptedError):
            raise RequestCancelled()
        except TimeoutError as error:
            raise ValueError(str(error)) from error
        except RuntimeError as error:
            from serve.media_jobs import MediaWorkerError
            if not isinstance(error,MediaWorkerError):
                raise
            self._json(502,{'error':{'type':'media_decode_failed','message':str(error)}})
            return
        self._json(200, result)
        return
