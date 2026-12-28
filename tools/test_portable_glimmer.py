"""CPU contracts only: synthetic weights, mock ComfyUI server, real local HTTP."""
from __future__ import annotations
from contextlib import contextmanager
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
from tools import portable_comfy_server as bridge
from tools import portable_feed_catalog as feed
from tools import portable_glimmer as gl
from tools import portable_shape_launch as launch
from tools import portable_shape_models as models
from tools import portable_shape_worker as worker

ROOT=Path(__file__).resolve().parents[1]
ROWS=[row for row in models.definitions() if row['family']=='glimmer']
COMFY=next(row for row in ROWS if row['model']=='w4a8')
GGUF=next(row for row in ROWS if row['model']=='IQ3_M')
NAME=COMFY['entry']


def small(folder,row,payload):
    name=row['entry']
    (folder/name).write_bytes(payload)
    return dict(row,files=[dict(file=name,size=len(payload),sha256=hashlib.sha256(payload).hexdigest())])


@contextmanager
def server(handler):
    with ThreadingHTTPServer(('127.0.0.1',0),handler) as http:
        job=threading.Thread(target=http.serve_forever,kwargs={'poll_interval':.02},daemon=True)
        job.start()
        try:yield http.server_port
        finally:
            http.shutdown()
            job.join(2)


def request(port,path,data=None,headers=None):
    c=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
    try:
        c.request('GET' if data is None else 'POST',path,None if data is None else json.dumps(data),
                  {'Content-Type':'application/json',**(headers or {})})
        resp=c.getresponse()
        payload=resp.read()
        if resp.getheader('Content-Type','').startswith('application/json'):
            payload=json.loads(payload)
        return resp.status,payload
    finally:c.close()


def info(names):
    def spec(fields):
        return dict(input=dict(required=fields))
    gen={k:['*'] for k in 'clip prompt max_length thinking use_default_template system_prompt sampling_mode'.split()}
    gen['mtp']=['COMBO',{'options':['off','dflash auto']}]
    return dict(CLIPLoader=spec(dict(clip_name=[names],type=[['stable_diffusion']])),
                TextGenerateV2=spec(gen),PreviewAny=spec(dict(source=['*'])))


class Fake(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def reply(self,obj):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(obj).encode())
    def do_GET(self):
        if self.path=='/object_info':return self.reply(info([NAME]))
        if self.path=='/history/test-01':
            return self.reply({'test-01':dict(outputs={'3':dict(text=['模拟返回：成功'])})})
        self.send_error(404)
    def do_POST(self):
        req=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path=='/prompt':
            self.server.last=req
            return self.reply({'prompt_id':'test-01'})
        self.send_error(400)


class Glimmer(unittest.TestCase):
    def test_catalog(self):
        self.assertEqual(ROWS,json.loads((ROOT/'data/portable-glimmer.json').read_bytes()))
        self.assertEqual((len(ROWS),len({r['model_name'] for r in ROWS})),(12,12))
        self.assertEqual(sum(r['format']=='comfy' for r in ROWS),6)
        self.assertEqual(sum(bool(r.get('vision_bundle')) for r in ROWS),3)
        for row in ROWS:
            self.assertRegex(row['files'][0]['sha256'],r'^[a-f0-9]{64}$')
            self.assertRegex(row['revision'],r'^[a-f0-9]{40}$')
        self.assertTrue(GGUF['vision']['sha256'].startswith('c4710bf6'))
        self.assertTrue(GGUF['draft']['sha256'].startswith('06617fd2'))

    def test_single_file_multiple_builds_and_corruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp)
            a=small(d,COMFY,b'1234')
            b=small(d,GGUF,b'GGUFtest')
            with self.assertRaises(ValueError):models.inspect(d,rows=[a,b])
            row=models.inspect(d/b['entry'],rows=[a,b])
            self.assertEqual(row['shape'],'glimmer')
            self.assertFalse(row['vision_available'] or row['draft_available'])
            self.assertEqual(models.inspect(d/NAME,rows=[a,b])['shape'],'comfy_glimmer')
            worker.check_files(d,row,d,False)
            (d/b['entry']).write_bytes(b'GGUFfail')
            with self.assertRaisesRegex(ValueError,'SHA256'):worker.check_files(d,row,d,False)
            self.assertIsNone(models.inspect(d/'other',rows=[a,b]))

    def test_comfy_schema(self):
        with patch.object(gl,'local',return_value=info([NAME,'more/'+NAME])):
            with self.assertRaises(ValueError):gl.probe(8188,NAME)
        with patch.object(gl,'local',return_value={}):
            with self.assertRaisesRegex(ValueError,'CLIPLoader'):gl.probe(8188,NAME)
        with self.assertRaises(ValueError):gl.local(0,'/object_info')
        with self.assertRaises(ValueError):gl.comfy_config(None,{},8188,4096,8188,False,'r')

    def test_text_and_cancellation(self):
        cfg=dict(comfy_name=NAME,comfy_draft=False,context=4096,comfy_port=8188)
        history=[dict(role='system',content='中文')]
        for i in range(10):
            history.append(dict(role='user',content='问题'+str(i)))
            wf=gl.graph(cfg,dict(messages=history))
            history.append(dict(role='assistant',content='回复'+str(i)))
        m=wf['2']['inputs']
        self.assertEqual(m['system_prompt'],'中文')
        self.assertIn('问题0',m['prompt'])
        self.assertIn('回复8',m['prompt'])
        self.assertEqual(m['mtp'],'off')
        self.assertEqual(set(x['class_type'] for x in wf.values()),{'CLIPLoader','TextGenerateV2','PreviewAny'})
        for bad in (dict(tools=[{}]),dict(messages=[dict(role='user',content=[dict(type='image_url')])]),
                    dict(messages=[dict(role='user',content='中'*2048)])):
            with self.assertRaises(ValueError):gl.graph(cfg,bad)
        with patch.object(gl,'local',return_value={'prompt_id':'owned'}) as call:
            with self.assertRaises(ConnectionAbortedError):
                gl.generate(cfg,wf,lambda:(_ for _ in ()).throw(ConnectionAbortedError()))
            self.assertEqual([c.args[1] for c in call.call_args_list],['/prompt','/queue'])
            self.assertEqual(call.call_args.args[2],{'delete':['owned']})

    def test_bad_history(self):
        for result in ({'status':{'status_str':'error'}},{'outputs':{'3':{'text':['']}}}):
            with patch.object(gl,'local',side_effect=[{'prompt_id':'abc'},{'abc':result},{}]):
                with self.assertRaises(ValueError):gl.generate({'comfy_port':8188},{},lambda:None)

    def test_local_bridge_http(self):
        with tempfile.TemporaryDirectory() as tmp,server(Fake) as cp:
            d=Path(tmp)
            row=small(d,COMFY,(2).to_bytes(8,'little')+b'{}')
            with patch.object(models,'definitions',return_value=[row]):
                import portable
                from serve.portable_ui import model_summary, ModelSetup
                summary=model_summary(d/NAME,portable)
                self.assertEqual(summary['glimmer'],'comfy')
                form=types.SimpleNamespace(portable=portable,vision_available=lambda:False)
                opts,_=ModelSetup._options(form,dict(path=str(d/NAME),vision='no',comfy_port=cp,glimmer_draft='on'))
                self.assertEqual(opts['context'],4096)
                cfg=launch.build_shape_config(portable,d/NAME,models.inspect(d/NAME),4096,None,'no',8080,False,None,
                        q4_sidecars={'comfy_port':cp,'glimmer_draft':'on'})
                launch.verify_saved_runtime(ROOT,cfg,{})
                self.assertTrue(cfg['comfy_draft'])
                self.assertEqual(launch.server_entry(ROOT,cfg).name,'portable_comfy_server.py')
                with server(bridge.handler({**cfg,'api_key':'test-only'})) as port:
                    auth={'Authorization':'Bearer test-only'}
                    self.assertEqual(request(port,'/')[0],200)
                    self.assertEqual(request(port,'/web/app.js')[0],200)
                    self.assertFalse(request(port,'/health')[1]['images'])
                    self.assertEqual(request(port,'/v1/models')[0],401)
                    self.assertEqual(request(port,'/v1/models',headers=auth)[1]['data'][0]['id'],row['model_name'])
                    status=request(port,'/v1/status',headers=auth)[1]
                    self.assertFalse(status['vision']['enabled'])
                    self.assertEqual(status['concurrency']['serving'],1)
                    self.assertEqual(status['activity']['in_flight'],0)
                    path='/v1/chat/completions'
                    body=dict(model=row['model_name'],messages=[dict(role='user',content='问题')])
                    self.assertEqual(request(port,path,body,{**auth,'Origin':'https://example.org'})[0],403)
                    status,response=request(port,path,body,auth)
                    self.assertEqual(status,200)
                    self.assertEqual(response['choices'][0]['message']['content'],'模拟返回：成功')
                    status,sse=request(port,path,{**body,'stream':True},auth)
                    self.assertEqual(status,200)
                    self.assertIn('模拟返回：成功'.encode(),sse)
                    self.assertTrue(sse.endswith(b'data: [DONE]\n\n'))
                    self.assertEqual(request(port,path,{**body,'tools':[{}]},auth)[0],400)
                (d/NAME).write_bytes(b'corrupt')
                with self.assertRaises(ValueError):gl.validate_comfy(cfg)

    def test_gguf_plan_and_isolation(self):
        # Isolated versioned Control and actual config keys; synthetic export, no GPU or weights.
        code=r"""
import sys,tempfile,types,hashlib
from pathlib import Path
root=Path.cwd()
term=root/'vendor/strata/terminal'
sys.path.insert(0,str(term))
import setup
from tools.portable_glimmer import gguf_config
from tools.portable_shape_models import definitions
model=next(m for m in definitions() if m['family']=='glimmer' and m['format']=='gguf')
with tempfile.TemporaryDirectory() as t:
    d=Path(t).resolve()
    a=types.SimpleNamespace(context=4096,ram_gib=64,vram_gib=16,glimmer_draft=False)
    (d/'tokenizer.json').write_text('{}')
    setup.glimmer_tokenizer_dir=lambda *args:d
    off=gguf_config(a,d,d,model,d,False,term)
    assert off['family']=='glimmer' and '--ctx' in off['args']
    assert '--mmproj' not in off['args'] and '--draft' not in off['args']
    a.glimmer_draft=True
    (d/model['draft']['file']).write_bytes(b'GGUF')
    model['draft'].update(size=4,sha256=hashlib.sha256(b'GGUF').hexdigest())
    on=gguf_config(a,d,d,model,d,True,term)
    assert on['glimmer_mmproj'] in on['args'] and on['glimmer_draft'] in on['args']
    assert on['glimmer_vision_device']=='cpu' and '--qwen4-video' not in on['args']
    a.ram_gib=2;a.vram_gib=1
    try:gguf_config(a,d,d,model,d,False,term)
    except ValueError:pass
    else:raise AssertionError('insufficient memory accepted')
"""
        subprocess.run([sys.executable,'-B','-c',code],cwd=ROOT,check=True)

    def test_signed_cuda_routes(self):
        catalog=feed.frozen()
        for arch in ('8.6','8.9','12.0'):
            for driver,variant in [('575.51','cuda12'),('580.65','cuda13')]:
                item,_,_=launch.hardware('cuda',GGUF,{'gpu':[dict(arch=arch,driver=driver)],'amd':[]},catalog)
                self.assertEqual((item['version'],item['variant']),('0.1.94',variant))
