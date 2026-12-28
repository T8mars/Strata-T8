"""Local text-only OpenAI bridge to one pre-registered ComfyUI text encoder."""
import argparse
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import select
import sys
import threading
import time
import uuid
import webbrowser
from urllib.parse import urlsplit

if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from tools.portable_glimmer import graph, generate, validate_comfy
from tools.portable_web_assets import asset, launcher_fields, WEB


def handler(cfg, runner=None):
    mutex=threading.Lock()
    turns=getattr(runner,'turns',None)
    key=cfg.get('api_key') or os.getenv('STRATA_API_KEY') or ''
    model=cfg['model_name']
    class Bridge(BaseHTTPRequestHandler):
        timeout=20

        def log_message(self,*args):
            pass

        def reply(self,status,value,mime='application/json; charset=utf-8'):
            data=value if isinstance(value,bytes) else json.dumps(value,ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type',mime)
            self.send_header('Content-Length',str(len(data)))
            self.send_header('Cache-Control','no-store')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"frame-src 'none'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def error(self,status,message):
            self.reply(status,{'error':{'message':str(message)}})

        def allowed(self,public=False):
            host=self.headers.get('Host','').lower()
            origin=self.headers.get('Origin')
            if (host not in ('127.0.0.1:'+str(self.server.server_port),'localhost:'+str(self.server.server_port))
                    or origin is not None and origin!='http://'+host
                    or self.headers.get('Sec-Fetch-Site','')=='cross-site'):
                self.error(403,'Local same-origin access only')
                return False
            if not public and key and not hmac.compare_digest(self.headers.get('Authorization','').encode(),
                                                               ('Bearer '+key).encode()):
                self.error(401,'API key required')
                return False
            return True

        def do_GET(self):
            path=urlsplit(self.path).path.rstrip('/')
            item=asset(path)
            if not self.allowed(bool(item) or path=='/health'):return
            if item and item[0].is_file() and item[0].resolve().is_relative_to(WEB.resolve()):
                return self.reply(200,item[0].read_bytes(),item[1])
            live=dict(state='reading' if mutex.locked() else 'idle',queued=0)
            info=dict(service='strata',model=model,api_key=bool(key),images=False,max_context=cfg['context'],
                      t8_comfy=True,**launcher_fields())
            if runner is not None:
                info.update(t8_glimmer_cpu=True,glimmer_policy=runner.default,glimmer_turn_cache=bool(turns))
                acceleration=runner.status
            else:
                # The shared queue does not expose a verified DFlash counter.
                wanted=bool(cfg.get('comfy_draft'))
                acceleration=dict(requested='on' if wanted else 'off',
                                  actual='unconfirmed' if wanted else 'regular',verified_batches=None)
            if path=='/health':return self.reply(200,info)
            if path=='/v1/models':
                return self.reply(200,dict(object='list',data=[dict(id=model,object='model',owned_by='local')]))
            if path=='/v1/status':
                inactive=dict(running=False,loaded=False,starting=False,pid=None)
                return self.reply(200,dict(**info,instance_id=os.getenv('STRATA_INSTANCE_ID'),protocol_version=1,
                    loaded=runner is not None,external=True,glimmer_acceleration=acceleration,processes={'engine':inactive,'vision':inactive},
                    activity={'in_flight':int(mutex.locked())},concurrency={'serving':1},
                    vision={'enabled':False,'loaded':False},state=live['state'],
                    capabilities={'video':{'contract_version':1,'modes':[]},'tools':False}))
            if path=='/metrics':return self.reply(200,dict(live=live,requests=[],engine={'external':True,'glimmer_acceleration':acceleration}))
            if path=='/api/requests':return self.reply(200,dict(requests=[]))
            if path=='/mcp':return self.reply(200,dict(servers=[],tools=[]))
            self.error(404,'Unsupported route')

        def do_POST(self):
            if not self.allowed():return
            path=urlsplit(self.path).path.rstrip('/')
            forget=turns is not None and path=='/v1/glimmer/forget'
            if not forget and path!='/v1/chat/completions':
                return self.error(400,'请在 ComfyUI 管理此模型。')
            length=self.headers.get('Content-Length','')
            if (self.headers.get_content_type()!='application/json' or self.headers.get('Transfer-Encoding')
                    or len(self.headers.get_all('Content-Length',[]))!=1 or not length.isascii()
                    or not length.isdigit() or len(length)>7 or int(length)>1024**2):
                return self.error(400,'Expected a JSON body of at most 1 MiB')
            try:
                body=json.loads(self.rfile.read(int(length)))
                session=body.get('glimmer_cache_id') if isinstance(body,dict) else None
                if (forget or session is not None) and (not turns or not turns.valid(session)):
                    raise ValueError('Invalid or disabled glimmer_cache_id')
                if forget:
                    turns.expire(session)
                    return self.reply(200,{'ok':True})
                workflow=graph(cfg,body,exact_tokens=runner is not None)
                if body.get('model') not in (None,model,'strata','default','auto'):
                    raise ValueError('Select '+model)
            except (TypeError,ValueError,RecursionError) as exc:
                return self.error(400,exc)
            if not mutex.acquire(blocking=False):
                return self.error(409,'本地模型正在生成，请稍后再试。' if runner is not None else
                                  '已有请求正在等待 ComfyUI，请稍后再试。')
            stream=body.get('stream') is True
            try:
                if runner is not None:
                    try:
                        policy=body.get('glimmer_draft',runner.default)
                        prepared=(runner.prepare(workflow,policy,session=session) if session
                                  else runner.prepare(workflow,policy))
                    except (ValueError,TypeError) as exc:
                        return self.error(400,exc)
                    except (RuntimeError,OSError):
                        return self.error(503,'无法读取本地模型，请检查文件后重新启动。')
                if stream:
                    self.send_response(200)
                    self.send_header('Content-Type','text/event-stream')
                    self.send_header('Cache-Control','no-cache')
                    self.end_headers()
                def tick():
                    if select.select([self.connection],[],[],0)[0]:
                        raise ConnectionAbortedError()
                    if stream:
                        self.wfile.write(b': glimmer cpu\n\n' if runner is not None else b': waiting for ComfyUI\n\n')
                def emit(obj):
                    self.wfile.write(b'data: '+json.dumps(obj,ensure_ascii=False).encode()+b'\n\n')
                result=dict(id='chatcmpl-'+uuid.uuid4().hex,created=int(time.time()),model=model)
                started=False
                def delta(text):
                    nonlocal started
                    if stream and text:
                        message=dict(content=text)
                        if not started:message['role']='assistant'
                        started=True
                        emit(dict(**result,object='chat.completion.chunk',
                                  choices=[dict(index=0,delta=message,finish_reason=None)]))
                if runner is None:
                    answer=generate(cfg,workflow,tick)
                    delta(answer)
                    finish='stop'
                    meta={}
                else:
                    output=runner.run(prepared,tick,delta)
                    answer,finish=output['answer'],output['finish_reason']
                    meta=dict(usage=output['usage'],glimmer_acceleration=output['glimmer_acceleration'])
                if stream:
                    emit(dict(**result,**meta,object='chat.completion.chunk',
                              choices=[dict(index=0,delta={},finish_reason=finish)]))
                    self.wfile.write(b'data: [DONE]\n\n')
                else:
                    self.reply(200,dict(**result,**meta,object='chat.completion',
                                        choices=[dict(index=0,message=dict(role='assistant',content=answer),
                                                      finish_reason=finish)]))
            except (ConnectionError,TimeoutError):
                pass
            except (ValueError,TypeError,AttributeError,RuntimeError,OSError) as exc:
                message=str(exc)
                if runner is not None and not isinstance(exc,ValueError):
                    print('Glimmer CPU error:',type(exc).__name__,str(exc)[:280],file=sys.stderr)
                    message='本地 CPU 生成异常，本次缓存已清空；请检查启动窗口。'
                if stream:emit({'error':{'message':message}})
                else:self.error(502,message)
            finally:
                mutex.release()
    return Bridge


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--engine',choices=['strata'])
    parser.add_argument('--config',type=Path,required=True)
    parser.add_argument('--host')
    parser.add_argument('--port',type=int,required=True)
    parser.add_argument('--lazy',action='store_true')
    parser.add_argument('--open',action='store_true')
    args=parser.parse_args()
    cfg=json.loads(args.config.read_text('utf-8-sig'))
    if args.host not in (None,'127.0.0.1') or args.port==cfg['comfy_port']:
        parser.error('Use loopback and different ports for ComfyUI and Strata')
    validate_comfy(cfg)
    with ThreadingHTTPServer(('127.0.0.1',args.port),handler(cfg)) as http:
        if args.open:webbrowser.open('http://127.0.0.1:'+str(args.port)+'/')
        http.serve_forever()


if __name__=='__main__':
    main()
