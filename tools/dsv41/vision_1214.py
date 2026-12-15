"""Read the exact 1214 image tower, markers and visual routing biases by index.
Called only after the source inventory and all checkpoint SHA256s are validated.
"""
import json
from math import prod
from pathlib import Path
import re
import struct
from collections import defaultdict

MARKS=('image_start','image_newline','image_end')


def select_tensors(index):
    names={k for k in index if k.startswith(('vision.','aligner.'))}
    names.update(MARKS)
    names.update(f'layers.{i}.ffn.gate.bias_vl' for i in range(40))
    if not names.issubset(index) or len(names)!=306:
        raise ValueError('Incomplete 1214 vision tower or visual router')
    grouped=defaultdict(list)
    for name in sorted(names):
        shard=index[name]
        if not re.fullmatch(r'model-\d{5}-of-00048\.safetensors',shard):
            raise ValueError('Unexpected vision shard name')
        grouped[shard].append(name)
    return grouped


def emit(path,keys,stream):
    with path.open('rb') as f:
        size=path.stat().st_size
        n=int.from_bytes(f.read(8),'little')
        if n<2 or n>min(64*1024**2,size-8):raise ValueError('Invalid Safetensors header length')
        header=json.loads(f.read(n))
        for name in keys:
            item=header[name]
            start,end=item['data_offsets']
            shape=item['shape'];dt=item['dtype']
            if (dt not in ('F32','BF16') or not shape or not all(type(x)==int and x>0 for x in shape)
                or not 0<=start<end<=size-8-n or end-start!=prod(shape)*(4 if dt=='F32' else 2)):
                raise ValueError('Bad tensor shape or offset: '+name)
            if name in MARKS and (dt!='BF16' or prod(shape)!=5120):
                raise ValueError('Incorrect image marker: '+name)
            if name.endswith('bias_vl') and prod(shape)!=384:raise ValueError('Incorrect vision router')
            f.seek(8+n+start)
            stream.write(bytes(-stream.tell()%256))
            pos=stream.tell()
            remaining=end-start
            while remaining:
                buf=f.read(min(remaining,1024**2))
                if not buf:raise ValueError('Truncated vision tensor: '+name)
                stream.write(buf)
                remaining-=len(buf)
            yield [name,dt,pos,end-start,[5120] if name in MARKS else shape]


def prepare(source,dest):
    index=json.loads((source/'model.safetensors.index.json').read_bytes())['weight_map']
    config=json.loads((source/'config.json').read_bytes())
    grouped=select_tensors(index)
    geo={'vision.'+k:v for k,v in config['vision_config'].items() if type(v) in (int,float)}
    geo['image_token_id']=config['image_token_id']
    dest.mkdir()
    with (dest/'vision.bin').open('xb') as out:
        entries=[row for shard,names in sorted(grouped.items()) for row in emit(source/shard,names,out)]
    (dest/'vision.json').write_text(json.dumps(dict(config=geo,tensors=entries)),encoding='utf-8')
    print('DeepSeek 1214: indexed',len(entries),'vision tensors from',len(grouped),'shards',flush=True)
