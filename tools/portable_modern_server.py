"""Run a signed shape engine behind the upstream API and the existing T8 media UI."""
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
TERMINAL = ROOT/'vendor'/'strata'/'terminal'
sys.path[:0] = [str(TERMINAL), str(TERMINAL/'tools'), str(ROOT)]
import serve
serve.__path__.append(str(ROOT/'serve'))  # only T8-only modules absent from the component service
from serve import server
from serve.portable_http_body import PortableBody
from serve.portable_media import MEDIA_GET, MEDIA_POST, media_get, media_post, reads_pictures
from serve.video_tasks import VideoStore
from serve.webfiles import subtree_file
from tools.portable_qwen4_temporal_runtime import NATIVE_MODELS

WEB = ROOT/'serve'/'web'
TYPES = {'.css':'text/css; charset=utf-8', '.js':'text/javascript; charset=utf-8', '.svg':'image/svg+xml'}


def asset(path):
    if path == '':
        return WEB/'index.html', 'text/html; charset=utf-8'
    if re.fullmatch(r'/fonts/[a-zA-Z0-9_.-]+\.woff2', path):
        return WEB/path.lstrip('/'), 'font/woff2'
    if re.fullmatch(r'/web/[a-zA-Z0-9_-]+\.(?:js|css|svg)', path):
        return WEB/path[5:], TYPES[Path(path).suffix]
    return subtree_file(path, WEB)


def launcher_fields():
    fields = {'portable_launcher_instance':os.environ.get('STRATA_PORTABLE_UI_ID','')}
    url = os.environ.get('STRATA_PORTABLE_UI_URL', '')
    if re.fullmatch(r'http://127\.0\.0\.1:[0-9]{1,5}/', url):
        try:
            if urlsplit(url).port:
                fields['portable_model_settings'] = url
        except ValueError:
            pass
    label = os.environ.get('STRATA_PORTABLE_MODEL_LABEL','')
    if label and len(label) <= 200 and label.isprintable():
        fields['portable_model_label'] = label
    return fields


def frame_messages(req, vision, qwen4_native=False):
    """Translate validated media; SQV1 temporal blocks never become independent pictures."""
    messages = req.get('messages')
    if not isinstance(messages, list):
        return req
    updated = []
    frame_count = 0
    for message in messages:
        content = message.get('content') if isinstance(message,dict) else None
        if not isinstance(content,list) or not any(isinstance(p,dict) and p.get('type')=='strata_video' for p in content):
            updated.append(message)
            continue
        from serve.video import video_part
        items = []
        for part in content:
            if not isinstance(part,dict) or part.get('type') != 'strata_video':
                items.append(part)
                continue
            if message.get('role') != 'user' or not vision:
                raise ValueError('Video frames require a user message and an enabled vision reader')
            value = video_part(part)
            frame_count += len(value['frames'])
            if frame_count > 64:
                raise ValueError('Request exceeds 64 total frames; use the segmented video route')
            if value['mode'] == 'native' and qwen4_native:
                from serve.qwen4_temporal import native_items
                items.extend(native_items(value, server.Vision.load))
                continue
            if value['mode'] != 'frames':
                raise ValueError('This engine supports sampled frames, not native temporal encoding')
            for frame in value['frames']:
                # All model-visible timestamps use the clip clock. Callers retain the
                # original presentation time separately and add the selected start once.
                items.append({'type':'text','text':f"Sampled video frame at clip time {frame['timestamp_s']:.3f} s:"})
                items.append({'type':'image_url','image_url':{'url':frame['source']}})
        updated.append({**message,'content':items})
    return {**req,'messages':updated}


def t8_service_status(root, svc, upstream):
    """Restore the T8 lifecycle contract without treating missing process state as idle."""
    def process_state(component, loaded):
        proc = getattr(component, 'proc', None)
        return {'pid': proc.pid if proc is not None else None,
                'running': proc is not None and proc.poll() is None,
                'starting': bool(getattr(component, 'starting', False)),
                'loaded': bool(loaded)}

    vis = getattr(svc, 'vision', None)
    live = getattr(vis, 'alive', None)
    vision_process = process_state(vis, callable(live) and live())
    try:
        version = json.loads((Path(root)/'meta.json').read_bytes()).get('version')
    except (OSError, ValueError, AttributeError):
        version = None
    return {**upstream,'protocol_version':1, 'package_version':version,
            'instance_id':os.environ.get('STRATA_INSTANCE_ID'),
            'processes':{'engine':process_state(svc.engine, upstream['loaded']), 'vision':vision_process},
            'vision':{**upstream['vision'],'loaded':vision_process['loaded']}}


def handler_factory(original):
    def build(svc):
        base = original(svc)
        store = VideoStore(ROOT)
        svc.t8_component_server = True
        def q4_requested():
            return (getattr(svc, "model", None) in NATIVE_MODELS
                    and getattr(getattr(svc,"vision",None),"qwen4_requested",False)
                    and not getattr(svc.engine,"batch",0))
        status = svc.v1_status
        def with_video():
            obj = t8_service_status(ROOT, svc, status())
            caps = dict(obj.get('capabilities') or {})
            caps['video'] = {
                'contract_version':1, 'modes':['frames'] if reads_pictures(svc) else [],
                'native_verified':False, 'limits':{'max_frames':64,'max_frame_pixels':589824,
                'max_input_bytes':128*1024**2,'max_duration_s':3600,'max_segment_frames':16}}
            if q4_requested() and reads_pictures(svc):
                v = caps['video']
                v['modes'].append('native')
                v['native_protocol'] = 'qwen4-sqv1'
                ctx=getattr(svc.engine,'max_context',0) or getattr(svc.engine,'known_ctx',0) or 4096
                per_pair=max(1,getattr(svc.vision,'max_tokens',0) or 512)
                v['limits']['max_segment_frames']=max(2,min(16,2*((max(0,ctx-1024))//(per_pair+16))))
                v['native_verified'] = bool(svc.loaded() and svc.vision.alive()
                    and getattr(svc.engine,'qwen4_temporal',False) and getattr(svc.vision,'qwen4_temporal',False))
                if getattr(svc.vision,'last_qwen4_grid',None):
                    v['last_native_grid']=dict(svc.vision.last_qwen4_grid)
            return {**obj, 'capabilities':caps}
        svc.v1_status = with_video

        class PortableHandler(PortableBody, base):
            body_error = server.BadBody
            media_store = store

            def _json(self,code,obj,*args,**kwargs):
                if (code == 200 and isinstance(obj,dict) and obj.get('service') == 'strata'
                    and urlsplit(self.path).path in ('/health','/api/health')):
                    obj = {**obj, **launcher_fields()}
                return super()._json(code,obj,*args,**kwargs)

            def do_GET(self):
                path = self.path.split('?',1)[0].rstrip('/')
                if path in MEDIA_GET:
                    if not self._foreign_page(body=False):
                        return media_get(self, path, svc, ROOT)
                    return
                if path == '' or path.startswith(('/web/', '/fonts/')):
                    item = asset(path)
                    if not item or not item[0].resolve().is_relative_to(WEB.resolve()) or not item[0].is_file():
                        return self._json(404, {'error':{'message':'not found'}})
                    data = item[0].read_bytes()
                    self.send_response(200)
                    self.send_header('Content-Type',item[1])
                    self.send_header('Cache-Control','no-cache')
                    self.send_header('X-Content-Type-Options','nosniff')
                    if not path:
                        self.send_header('Content-Security-Policy',server.PAGE_CSP)
                    self.send_header('Content-Length',str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                return super().do_GET()

            def _openai(self, req):
                return super()._openai(frame_messages(req, reads_pictures(svc), q4_requested()))

            def _post(self):
                path = self.path.split('?',1)[0].rstrip('/')
                if path not in MEDIA_POST:
                    return super()._post()
                if not self._authorized() or self._foreign_page():
                    return
                limit = (400*1024**2 if path == '/v1/audio/transcribe' else 65536 if path == '/v1/asr/settings'
                         else 2*1024**2+65536 if path == '/v1/asr/transcript/parse' else
                         max(server.body_limit(), 172*1024**2) if path in ('/v1/video/sample','/v1/video/sources','/v1/video/transcribe')
                         else 12*1024**2)
                self.request_body = self._read_body(limit)
                if self.request_body is None:
                    return
                try:
                    req = self._request_json()
                    if not isinstance(req,dict):
                        raise ValueError('send a JSON object')
                    return media_post(self, path, req, svc, ROOT, store, InterruptedError)
                except (ValueError, TypeError, KeyError, RecursionError, IndexError) as error:
                    return self._json(400, {'error':{'type':'invalid_request_error','message':str(error)}})
                except (InterruptedError, BrokenPipeError, ConnectionResetError):
                    return
                finally:
                    if self.watch_done is not None:
                        self.watch_done.set()
                    if self.cancel_event is not None:
                        with svc.status_lock:
                            svc.active_cancels.discard(self.cancel_event)
        return PortableHandler
    return build


if __name__ == '__main__':
    server.make_handler = handler_factory(server.make_handler)
    raise SystemExit(server.main())
