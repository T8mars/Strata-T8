"""Pinned Muse-Glimmer adapters. No acquisition or user-supplied workflow execution."""
from __future__ import annotations
import hashlib
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import re
import time
import uuid


def local(port, route, payload=None, timeout=8):
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('Invalid local ComfyUI port')
    c = HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        data = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
        c.request('POST' if data else 'GET', route, data, {'Content-Type':'application/json'})
        response = c.getresponse()
        limit = 48*1024**2 if route.startswith('/object_info') else 4*1024**2
        raw = response.read(limit+1)
        if len(raw) > limit:
            raise ValueError('ComfyUI response is too large')
        if response.status != 200:
            raise ValueError(f'ComfyUI {route}: HTTP {response.status}. 请检查节点版本和本机队列。')
        result = json.loads(raw or b'{}')
        if not isinstance(result, dict):
            raise ValueError('Expected ComfyUI object')
        return result
    except (OSError, HTTPException, json.JSONDecodeError) as exc:
        raise ValueError(f'无法连接本机 ComfyUI 127.0.0.1:{port}，请先启动并检查端口。') from exc
    finally:
        c.close()


def _choices(spec):
    if not isinstance(spec,list) or not spec:
        return []
    if isinstance(spec[0],list):
        return spec[0]
    return spec[1].get('options',[]) if len(spec)>1 and isinstance(spec[1],dict) else []


def probe(port, filename, draft=False):
    info = local(port, '/object_info')
    def node(name, fields):
        inputs = info.get(name, {}).get('input', {})
        options = {**inputs.get('required',{}), **inputs.get('optional',{})}
        if not set(fields.split()) <= options.keys():
            raise ValueError(f'请升级 ComfyUI，缺少 {name} 或所需输入。')
        return options
    clip = node('CLIPLoader','clip_name type')
    gen = node('TextGenerateV2','clip prompt max_length sampling_mode thinking use_default_template mtp system_prompt')
    node('PreviewAny','source')
    if 'stable_diffusion' not in _choices(clip['type']):
        raise ValueError('CLIPLoader type mismatch')
    if ('dflash auto' if draft else 'off') not in _choices(gen['mtp']):
        raise ValueError('TextGenerateV2 不支持所选 DFlash 模式')
    names = [n for n in _choices(clip['clip_name']) if isinstance(n,str)
             and n.replace('\\','/').split('/')[-1].casefold()==filename.casefold()
             and not n.startswith(('/','\\')) and '..' not in n.replace('\\','/').split('/')]
    if len(names)!=1:
        raise ValueError('请在此 ComfyUI 的 models/text_encoders 注册唯一一份 '+filename+'，并刷新模型列表。')
    return names[0], all(name in info for name in ('Chat','ChatInput'))


def stamp(path):
    st = path.stat()
    return [st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_ino]


def checked(path, spec, *, progress=None):
    before = stamp(path)
    if before[0]!=spec['size']:
        raise ValueError('Wrong size: '+path.name)
    digest=hashlib.sha256()
    done=0
    milestone=10
    with path.open('rb') as f:
        for block in iter(lambda:f.read(4*1024**2),b''):
            digest.update(block)
            if progress is not None:
                done+=len(block)
                while milestone<100 and done*100>=before[0]*milestone:
                    progress(milestone)
                    milestone+=10
    if stamp(path)!=before or digest.hexdigest()!=spec['sha256']:
        raise ValueError('SHA256 mismatch: '+path.name)
    if progress is not None:
        progress(100)
    return before


def comfy_config(data,model,port,context,comfy_port,draft,runtime):
    if port==comfy_port or not 512<=context<=32768:
        raise ValueError('ComfyUI 和聊天端口不能相同；桥接输入预算为 512–32768。')
    p = data if data.is_file() else data/model['entry']
    name,chat = probe(comfy_port,p.name,draft)
    mark = checked(p,model['files'][0])
    with p.open('rb') as f:
        size = int.from_bytes(f.read(8),'little')
        if not 2<=size<=64*1024**2 or not isinstance(json.loads(f.read(size)),dict):
            raise ValueError('Invalid safetensors header')
    return dict(t8_shape='comfy_glimmer',t8_runtime=runtime,family='glimmer',arch=model['arch'],
                model_name=model['model_name'],host='127.0.0.1',port=port,lib_dirs=[],
                args=['--max-context',str(context)],context=context,comfy_port=comfy_port,
                comfy_name=name,comfy_path=str(p),comfy_stamp=mark,comfy_draft=draft,comfy_chat_nodes=chat)


def validate_comfy(cfg):
    from tools.portable_shape_models import inspect
    path=Path(cfg['comfy_path'])
    row=inspect(path)
    if (not row or row['shape']!='comfy_glimmer' or row['model_name']!=cfg['model_name']
            or cfg['comfy_port']==cfg['port'] or stamp(path)!=cfg['comfy_stamp']
            or cfg.get('host','127.0.0.1')!='127.0.0.1'):
        raise ValueError('请重新选择并校验 ComfyUI 本地模型；仅支持本机访问。')
    if probe(cfg['comfy_port'],path.name,cfg['comfy_draft'])[0]!=cfg['comfy_name']:
        raise ValueError('ComfyUI 注册路径已改变，请重新选择模型。')


def graph(cfg, req, *, exact_tokens=False):
    if not isinstance(req,dict) or req.get('tools') or req.get('functions') or req.get('n',1)!=1:
        raise ValueError('ComfyUI only supports single text completions without tools')
    messages=req.get('messages')
    if not isinstance(messages,list) or not messages:
        raise ValueError('Missing messages')
    system=[]; turns=[]
    for msg in messages:
        if not isinstance(msg,dict) or msg.get('role') not in ('system','developer','user','assistant'):
            raise ValueError('Unsupported message role')
        content=msg.get('content')
        if isinstance(content,list) and all(isinstance(x,dict) and x.get('type')=='text'
                                           and isinstance(x.get('text'),str) for x in content):
            content='\n'.join(x['text'] for x in content)
        if not isinstance(content,str):
            raise ValueError('当前 ComfyUI 通道只支持文本，不支持图片或视频。')
        if msg['role'] in ('system','developer'):
            system.append(content)
        else:
            turns.append({'role':msg['role'],'content':content})
    if not turns or turns[-1]['role']!='user' or not turns[-1]['content'].strip():
        raise ValueError('The last message must be a user question')
    prompt = turns[-1]['content']
    if len(turns)>1:
        prompt='Conversation history (JSON):\n'+json.dumps(turns[:-1],ensure_ascii=False)+'\nCurrent user:\n'+prompt
    # The local queue exposes no tokenizer. Limit input bytes conservatively; never drop turns.
    size=len((prompt+'\n'.join(system)).encode('utf-8'))
    if exact_tokens and size>8*cfg['context']:
        raise ValueError('本地单次文本请求超出字节预算。')
    # The private CPU runner counts the complete rendered template in prepare().
    room=cfg['context'] if exact_tokens else cfg['context']-size-128
    if room<1:
        raise ValueError('对话超过当前桥接输入预算，请增大上下文或新建分支。')
    cap=req.get('max_completion_tokens',req.get('max_tokens',8192))
    if type(cap) is not int or cap<1:
        raise ValueError('Invalid generation length')
    inputs=dict(clip=['1',0],prompt=prompt,max_length=min(cap,room,32768),sampling_mode='off',
                thinking=False,use_default_template=True,mtp='dflash auto' if cfg['comfy_draft'] else 'off')
    if system:inputs['system_prompt']='\n'.join(system)
    return {'1':dict(class_type='CLIPLoader',inputs=dict(clip_name=cfg['comfy_name'],type='stable_diffusion',device='default')),
            '2':dict(class_type='TextGenerateV2',inputs=inputs),
            '3':dict(class_type='PreviewAny',inputs=dict(source=['2',0]))}


def generate(cfg, workflow, progress, timeout=900):
    port=cfg['comfy_port']
    data=local(port,'/prompt',{'client_id':str(uuid.uuid4()),'prompt':workflow})
    pid=data.get('prompt_id')
    if not isinstance(pid,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',pid):
        raise ValueError('ComfyUI did not return a prompt ID')
    end=time.monotonic()+timeout
    try:
        while time.monotonic()<end:
            progress()
            result=local(port,'/history/'+pid).get(pid)
            if result:
                if result.get('status',{}).get('status_str')=='error':
                    raise ValueError('ComfyUI 生成失败，请检查量化算子、显存和队列日志。任务 '+pid)
                text=result.get('outputs',{}).get('3',{}).get('text')
                if isinstance(text,list) and text:text=text[0]
                if not isinstance(text,str) or not text.strip():
                    raise ValueError('ComfyUI returned no text')
                return text
            time.sleep(.45)
        raise ValueError('ComfyUI timed out; check queue '+pid)
    except Exception:
        # Never interrupt/free the shared instance. Only remove this queued item.
        try:local(port,'/queue',{'delete':[pid]},timeout=2)
        except ValueError:pass
        raise


def gguf_config(a, folder, cache, model, eng, vision, terminal):
    from strata_control import glimmer_family as family
    import setup as modern
    exe=eng/'strata-glimmer.exe'
    main=folder/model['entry']
    draft=getattr(a,'glimmer_draft',False)
    files=[model['files'][0]]
    if vision:files.append(model['vision'])
    if draft:files.append(model['draft'])
    needed=sum(x['size'] for x in files)/1024**3+2+a.context/4096*.5
    if a.ram_gib and (a.ram_gib+(a.vram_gib or 0))<needed:
        raise ValueError(f'Insufficient combined RAM/VRAM. Estimated minimum {needed:.1f} GiB')
    args=['--model',str(main),'--ctx',str(a.context),'--parallel','1','--kv','auto']
    cfg=dict(exe=str(exe),cwd=str(terminal),args=args,drafting='off',family='glimmer',
             sampling=dict(family.SAMPLING_DEFAULTS),reasoning_effort='medium')
    if draft:
        p=folder/model['draft']['file']
        if not p.is_file() or p.resolve()!=p:raise ValueError('Missing local DFlash Q4_K_M')
        checked(p,model['draft'])
        args+=['--draft',str(p)]
        cfg[family.DRAFT_CONFIG_KEY]=str(p)
    if vision:
        p=folder/model['vision']['file']
        args+=['--mmproj',str(p),'--vision-mode','cpu']
        cfg[family.VISION_CONFIG_KEY]=str(p)
        cfg[family.VISION_DEVICE_KEY]='cpu'
    modern.CONTROL=True
    tok=modern.glimmer_tokenizer_dir(main,cache/'tokenizer',exe,cache)
    if not tok or not (tok/'tokenizer.json').is_file():raise ValueError('Missing embedded Glimmer tokenizer')
    cfg['tokenizer']=str(tok)
    return cfg
