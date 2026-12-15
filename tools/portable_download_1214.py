"""Resume the pinned OpenUncensored 1214 checkpoint. No code, edits, duplicated model or credentials."""
from __future__ import annotations
import argparse
import concurrent.futures
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import urllib.request
from urllib.parse import urlparse

ROOT=Path(__file__).resolve().parents[1]
DB=json.loads((ROOT/'data/deepseek1214.json').read_bytes())['OpenUncensored']
REV='9b1a13fd6656c47aab4b6e0031e504b1db046ad6'
REPO='OpenUncensored/DeepSeek-V4.1-Flash-1214-Uncensored'
HOSTS=('hf-mirror.com','huggingface.co')
SIZE=1024*1024
CHUNK=128*SIZE


def log(*args):
    print(time.strftime('%Y-%m-%d %H:%M:%S'),*args,flush=True)


def response(url,start,end,total):
    req=urllib.request.Request(url,headers={'User-Agent':'Strata-T8/1214 offline-prepare',
                   'Range':f'bytes={start}-{end}','Accept-Encoding':'identity'})
    stream=urllib.request.urlopen(req,timeout=90)
    if not (urlparse(stream.url).scheme=='https' and
            (stream.status==206 and stream.headers.get('Content-Range')==f'bytes {start}-{end}/{total}'
             or stream.status==200 and start==0 and end+1==total)):
        stream.close()
        raise ValueError('Wrong server byte range')
    return stream


def digest(path):
    h=hashlib.sha256()
    if path.exists():
        with path.open('rb') as f:
            for buf in iter(lambda:f.read(4*SIZE),b''):h.update(buf)
    return h


def fetch(folder,name,hosts):
    size,expected=DB['files'][name]
    dst=folder/name; part=folder/(name+'.partial')
    for file in (dst,part):
        if file.resolve()!=file or file.is_symlink() or (file==part and file.exists() and file.stat().st_nlink!=1):
            raise ValueError('Linked file: '+name)
    if dst.exists():
        if dst.stat().st_size!=size or digest(dst).hexdigest()!=expected:
            raise ValueError('Existing local file differs; will not overwrite: '+name)
        log('verified existing',name)
        return
    if not part.exists():part.touch(exist_ok=False)
    if part.stat().st_size>size:raise ValueError('Oversized partial: '+name)
    h=digest(part)
    failures=0;which=0
    with part.open('ab') as f:
        while f.tell()<size:
            start=f.tell();end=min(start+CHUNK,size)-1
            host=hosts[which%len(hosts)]
            try:
                url=f'https://{host}/{REPO}/resolve/{REV}/{name}'
                with response(url,start,end,size) as stream:
                    while f.tell()<=end:
                        buf=stream.read(min(SIZE,end+1-f.tell()))
                        if not buf:raise EOFError('short response')
                        if f.write(buf)!=len(buf):raise OSError('short write')
                        h.update(buf)
                    f.flush()
                if not start or f.tell()//(1024*SIZE)!=start//(1024*SIZE):
                    log(host,name,f.tell(),size)
                failures=0
            except (OSError,EOFError,ValueError,http.client.HTTPException) as exc:
                # A truncated chunked body raises IncompleteRead, not OSError.
                # Its partial chunk is not committed: resume only at f.tell().
                failures+=1;which+=1
                log('retry',name,host,type(exc).__name__,getattr(exc,'code',''),f.tell())
                if failures>=12:raise RuntimeError('Could not resume '+name) from None
                time.sleep(min(failures*2,30))
        f.flush();os.fsync(f.fileno())
    if h.hexdigest()!=expected:
        log('SHA256 mismatch; not installing',name)
        raise ValueError('Bad SHA256 for '+name)
    if dst.exists():raise FileExistsError(dst)
    part.rename(dst)
    log('SHA256 OK',name,expected)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('directory',type=Path)
    ap.add_argument('--workers',type=int,choices=range(1,13),default=6)
    ap.add_argument('--official-first',action='store_true')
    args=ap.parse_args()
    files=DB['files']
    allowed={'chat_template.jinja','tokenizer.json','tokenizer_config.json','config.json','model.safetensors.index.json'} | {
        f'model-{i:05d}-of-00048.safetensors' for i in range(1,49)}
    if DB['revision']!=REV or DB['repository']!=REPO or set(files)!=allowed:
        raise ValueError('Unexpected model manifest')
    folder=args.directory.absolute()
    if folder.resolve()!=folder:raise ValueError('Select a directory without links')
    folder.mkdir(exist_ok=True)
    total=sum(size for size,_ in files.values())
    done=sum(min(size,max((p.stat().st_size for p in (folder/n,folder/(n+'.partial')) if p.is_file()),default=0)) for n,(size,_) in files.items())
    if shutil.disk_usage(folder).free<total-done+10*1024*SIZE:raise ValueError('Insufficient space')
    lock=folder/'.download.lock'
    with lock.open('a+b') as handle:
        if os.name=='nt':
            import msvcrt
            handle.seek(0);msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
        log('start',REPO,REV,'bytes',total,'existing',done,'workers',args.workers)
        order=sorted(files,key=lambda n:(n.endswith('.safetensors'),0 if '00001-of' in n else 1,-files[n][0]))
        hosts=HOSTS[::-1] if args.official_first else HOSTS
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            jobs=[pool.submit(fetch,folder,n,hosts) for n in order]
            try:
                for job in concurrent.futures.as_completed(jobs):job.result()
            except BaseException:
                for job in jobs:job.cancel()
                raise
        log('VERIFIED ALL',len(files),total)


if __name__=='__main__':
    main()
