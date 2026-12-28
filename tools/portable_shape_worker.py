"""Isolated offline model configuration worker for the versioned Strata Terminal."""
from __future__ import annotations
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import time

ROOT=Path(__file__).resolve().parents[1]
TERMINAL=ROOT/'vendor'/('strata031' if __name__=='__main__' and '--legacy31' in sys.argv else 'strata')/'terminal'
# Only the isolated command may select the vendored Control. Importing
# check_files in the parent must not redirect later imports to vendor/tools.
if __name__ == '__main__':
    sys.path[:0]=[str(TERMINAL),str(ROOT/'tools')]
    from portable_shape_models import inspect,member
    from portable_shape_component import location,verify
    from portable_feed_catalog import frozen,select,legacy31
    from portable_io import atomic_json
else:
    from tools.portable_shape_models import inspect,member
    from tools.portable_shape_component import location,verify
    from tools.portable_feed_catalog import frozen,select,legacy31
    from tools.portable_io import atomic_json

def hash_file(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def stamp(p):
    s=p.stat();return [str(p.resolve()),s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_ino]

def _input_stamps(receipt):
    """A damaged hash cache is a miss, not a reason to skip verification or refuse a real model."""
    try:
        if receipt.stat().st_size > 1024**2:
            return {}
        value = json.loads(receipt.read_bytes())
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def check_files(folder,model,cache,vision,verified=None):
    receipt=cache/'inputs.json'
    known=_input_stamps(receipt)
    current={}
    for spec in model['files']+([model['vision']] if vision else []):
        p=member(folder,spec); key=spec['sha256']; stat=stamp(p)
        # A same-size overwrite may retain both timestamps on Windows.
        # Never trust a cached stamp alone for a projector or small sidecar.
        fresh = model.get('family')=='glimmer' or (vision and spec is model['vision']) or stat[1] <= 1024**2
        if fresh or (known.get(key)!=stat and verified!=(key,stat)):
            if hash_file(p)!=key or stat!=stamp(p):raise ValueError('SHA256 mismatch or modified while reading: '+p.name)
        current[key]=stat
    atomic_json(receipt,current)

def prepare_qwen4_local(folder, source, pack, trunk_name):
    # The upstream install runner treats all subprocesses as acquisition. For
    # an explicit offline import, invoke only the two pinned local converters,
    # without enabling acquisition in this process or either child.
    tools=TERMINAL/'tools'
    trunk=folder/trunk_name
    env=dict(os.environ,STRATA_NO_ACQUIRE='1')
    commands=(
        ('qwen4_split_gguf.py','--gguf',source,'--out',trunk),
        ('iq_pack.py','--gguf',trunk,'--out',pack,'--compat-bf16'),
    )
    for name,*args in commands:
        subprocess.run([sys.executable,'-I','-B','-X','utf8',str(tools/name),*map(str,args)],
                       cwd=TERMINAL,env=env,check=True)
    return trunk


@contextlib.contextmanager
def qwen4_prepare_lock(cache, timeout=600):
    if os.name == 'nt':
        from strata_control.winproc import try_lock, unlock
    else:
        import fcntl
        def try_lock(fd, *, exclusive):
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                return False
        def unlock(fd):
            fcntl.flock(fd, fcntl.LOCK_UN)
    path=cache/'.qwen4-prepare.lock'
    if path.resolve()!=cache.resolve()/path.name:
        raise ValueError('Linked Qwen4 preparation lock')
    with path.open('a+b') as handle:
        deadline=time.monotonic()+timeout
        announced=False
        while not try_lock(handle.fileno(),exclusive=True):
            if time.monotonic()>=deadline:
                raise TimeoutError('Another Strata process is still preparing this Qwen4 cache; retry after it finishes.')
            if not announced:
                print('[Strata] Waiting for the other Qwen4 cache preparation ...',flush=True)
                announced=True
            time.sleep(.15)
        try:
            yield
        finally:
            unlock(handle.fileno())


def qwen4_pack(cache,folder,model,adopt=False):
    # GUI and managed nodes can use the same content-addressed cache. Recheck
    # the ready marker under the lock so a second process reuses the first pack.
    with qwen4_prepare_lock(cache):
        return _qwen4_pack(cache,folder,model,adopt)


def _usable_profile(path):
    # Match the engine's STRP v1 reader, including shorter learned rankings.
    if not path.is_file():
        return False
    with path.open('rb') as stream:
        header = stream.read(24)
        if len(header) != 24:
            return False
        magic, version, layers, experts, slots, count = struct.unpack('<4s5I', header)
        if (magic, version, layers, experts) != (b'STRP', 1, 40, 256) or not 0 < count <= slots <= 40 * 256:
            return False
        pairs = stream.read(4 * count)
    return len(pairs) == 4 * count and all(layer < 40 and expert < 256
                                         for layer, expert in struct.iter_unpack('<HH', pairs))


def _expert_profile(cache, q):
    profile = cache/q.GGUF_PROFILE_FILE
    if _usable_profile(profile):
        return profile
    if profile.exists() or profile.is_symlink():
        # Preserve the user's learned file, even if a previous write was interrupted.
        profile = profile.with_suffix('.recovered.bin')
        print('[Strata] Qwen4 专家缓存配置不完整，保留原文件并使用恢复配置。', file=sys.stderr)
        if _usable_profile(profile):
            return profile
    with tempfile.TemporaryDirectory(prefix='.profile-', dir=cache) as temp:
        staged = Path(temp)/profile.name
        q.write_uniform_profile(staged)
        if not _usable_profile(staged):
            raise ValueError('Invalid generated Qwen4 expert profile')
        staged.replace(profile)
    return profile


def _qwen4_pack(cache,folder,model,adopt=False):
    from strata_control import qwen4_family as q
    # The upstream recipe reads the real tensors and layout; the known build
    # key supplies only the names for the trunk and a conservative disk budget.
    build=q.GGUF_BUILD if model.get('gguf_layout')=='single-file-ple' else model['model']
    first=folder/model['entry']
    trunk=cache/q.gguf_trunk_view(build);pack=cache/'pack';marker=cache/'prepared.json'
    def outputs():
        files=[trunk,pack/'native_experts.txt',pack/'index.txt',pack/'dense.bin',pack/'tokenizer'/'vocab.json',pack/'tokenizer'/'merges.txt']
        if any(not p.is_file() or p.stat().st_size==0 for p in files):raise ValueError('Missing prepared Qwen4 pack file')
        return {str(p.relative_to(cache)):stamp(p) for p in files}
    def publish_marker():
        result=outputs()
        with trunk.open('rb') as f:
            if f.read(4)!=b'GGUF':raise ValueError('Invalid prepared GGUF')
        atomic_json(marker,{'input':model['files'][0]['sha256'],'outputs':result})

    if marker.is_file():
        known=json.loads(marker.read_text(encoding='utf-8'))
        if known!={'input':model['files'][0]['sha256'],'outputs':outputs()}:raise ValueError('Prepared model cache changed; select a clean cache and re-prepare.')
    elif adopt:
        # Never adopt unknown files on a normal launch.
        publish_marker()
    else:
        if trunk.exists() or pack.exists():raise ValueError('Incomplete model cache: choose a clean cache before retrying')
        if shutil.disk_usage(cache).free < int(q.GGUF_QUANTS[build]['extra_gb']*1e9):raise ValueError('Not enough space to prepare the Qwen4 GGUF')
        with tempfile.TemporaryDirectory(prefix='.prepare-',dir=cache) as t:
            temp=Path(t); tpack=temp/'pack'
            out=prepare_qwen4_local(temp,first,tpack,trunk.name)
            # Keep the staging directory until the marker commits. Move back
            # only files published by this attempt, under the same writer lock.
            published = []
            try:
                for staged, dest in ((out, trunk), (tpack, pack)):
                    staged.rename(dest)
                    published.append((staged, dest))
                publish_marker()
            except BaseException:
                if not marker.exists():
                    for staged, dest in reversed(published):
                        dest.rename(staged)
                raise
    return trunk,pack,_expert_profile(cache, q)


def local_qwen4_sidecars(a,d,model):
    from strata_control import qwen4_family as q
    if model.get('gguf_layout')=='single-file-ple':
        if a.qwen4_mtp=='on' or a.qwen4_loop=='on':
            raise ValueError('The single-file Qwen4 adapter does not support embedded MTP or Loop.')
        return None,None
    mtp=loop=None
    def verified(name):
        size,digest=q.FILES[name];p=member(d,{'file':name,'size':size})
        if hash_file(p)!=digest:raise ValueError('Incorrect Qwen4 sidecar SHA256: '+name)
        return p
    if a.qwen4_loop=='on':
        if not q.loop_ready(model['model'],a.backend):raise ValueError(q.loop_coming_note(model['model'],a.backend))
        loop=verified(q.LOOP_FILE)
    if a.qwen4_mtp=='on':
        if not q.mtp_ready(model['model'],a.backend) or q.loop_drops_mtp(model['model'],a.backend,loop):
            raise ValueError('These Qwen4 MTP/Loop options cannot run together on this engine.')
        if model['format']=='strata':mtp=verified(q.MTP_FILE)
        else:
            mtp=d/q.gguf_mtp_rt_name(model['model'])
            if not mtp.is_dir():mtp=d/q.GGUF_MTP_RT
            for name in ('dense.bin','dense.txt','experts.bin','experts.txt'):
                p=mtp/name
                if not p.is_file() or not p.resolve().is_relative_to(d.resolve()) or not p.stat().st_size:
                    raise ValueError('Missing prepared local Qwen4 MTP file: '+str(p))
    return mtp,loop


def configure(a):
    from strata_control import qwen4_family as q
    d=a.directory.resolve(); model=inspect(d)
    if not model:raise ValueError('No supported model variant here')
    if d.is_file():d=d.parent
    shape=model['shape']; cache_root=a.cache or (Path(os.environ['STRATA_T8_MODEL_CACHE']) if os.environ.get('STRATA_T8_MODEL_CACHE') else d.parent/'.strata-t8-cache')
    if not cache_root.is_absolute():raise ValueError('STRATA_T8_MODEL_CACHE must be an absolute path')
    verified=None
    # Same-size revisions must be distinguished by hash, not the name or size.
    if model.get('previous_primary'):
        primary=model['files'][0]; previous=model['previous_primary']
        path=member(d,primary); current=stamp(path)
        for spec in (primary,previous):
            receipt=cache_root/('qwen4-'+spec['sha256'][:16])/'inputs.json'
            if _input_stamps(receipt).get(spec['sha256'])==current:
                model['files']=[spec,*model['files'][1:]]
                break
        else:
            digest=hash_file(path)
            if stamp(path)!=current or digest not in (primary['sha256'],previous['sha256']):
                raise ValueError('Unexpected Qwen4 weights: '+path.name)
            model['files']=[primary if digest==primary['sha256'] else previous,*model['files'][1:]]
            verified=(digest,current)
    cache=cache_root/(('qwen4' if shape=='q4_lite' else shape)+'-'+model['files'][0]['sha256'][:16])
    if cache_root.is_symlink() or cache.is_symlink() or getattr(cache,'is_junction',lambda:False)():raise ValueError('Linked model cache')
    cache.mkdir(parents=True,exist_ok=True)
    vision=a.vision and model['vision_available']
    if a.vision and not vision:
        if model.get('vision_issue'):
            raise ValueError(model['vision_issue'])
        if not model.get('vision'):raise ValueError('This model is text only and has no supported vision projection.')
        raise ValueError('Missing matching vision file: '+model['vision']['file'])
    native=getattr(a,'qwen4_temporal',False)
    if native:
        from portable_qwen4_temporal_runtime import NATIVE_MODELS,files
        if model['model_name'] not in NATIVE_MODELS or not vision:raise ValueError('Qwen4 temporal mode requires a pinned Qwen4 model and its exact projector')
        native_exe,native_reader=files(ROOT,arch=a.gpu_arch,backend=a.backend,variant=a.variant)
    check_files(d,model,cache,vision,verified)
    if a.adopt_cache:
        if shape!='q4_lite' or model['format']!='gguf':raise ValueError('Not a prepared Qwen4 GGUF')
        qwen4_pack(cache,d,model,True);return
    if model.get('legacy31',False)!=getattr(a,'legacy31',False):
        raise ValueError('Wrong Hy4 generation')
    item=select(legacy31() if model.get('legacy31') else frozen(),shape,a.backend,a.variant,arch=a.gpu_arch,driver=a.driver)
    if model.get('allowed_components') and [a.backend,a.variant] not in model['allowed_components']:
        required=' or '.join(variant.upper() for _,variant in model['allowed_components'])
        raise ValueError('This model requires the Windows NVIDIA '+required+' engine')
    eng=location(a.store,item)
    if not eng.is_dir():raise ValueError(f"Missing {item['name']}. Install this signed engine from its release or import its offline archive: {item['url']}")
    verify(eng,item,full=False)
    mtp,loop=local_qwen4_sidecars(a,d,model) if shape=='q4_lite' else (None,None)
    if shape!='q4_lite' and (a.qwen4_mtp=='on' or a.qwen4_loop=='on'):raise ValueError('Not a Qwen4 model')
    if shape=='glimmer':
        if __name__=='__main__':from portable_glimmer import gguf_config
        else:from tools.portable_glimmer import gguf_config
        cfg=gguf_config(a,d,cache,model,eng,vision,TERMINAL)
    elif shape=='q4_lite' and model['format']=='gguf':
        trunk,pack,profile=qwen4_pack(cache,d,model)
        exe=eng/'strata.exe';reader=eng/'strata-vision.exe'
        if native:exe,reader=native_exe,native_reader
        if vision and not reader.is_file():raise ValueError('This engine has no Qwen4 vision reader')
        vpath=d/model['vision']['file'] if vision else None
        single=model.get('gguf_layout')=='single-file-ple'
        # The splitter strips PLE from the prepared trunk in both layouts.
        # For the monolith, the table stays in the original complete file.
        ple=d/(model['entry'] if single else model['files'][1]['file'])
        argv=q.gguf_engine_args(trunk,ple,pack=pack,profile=profile,mtp_rt=mtp,vision=vpath,loop=loop,ctx=a.context,
                kv=q.kv_default(q.GGUF_BUILD if single else model['model']),vram_gb=a.vram_gib,ram_gb=a.ram_gib,backend=a.backend)
        cfg=dict(exe=str(exe),cwd=str(TERMINAL),args=argv,tokenizer=str(pack/'tokenizer'),
                 drafting='off',effort='off',thinking='off')
        if single:cfg['t8_single_file_qwen4_gguf']=True
        if native:cfg['args'].append('--qwen4-video')
        if loop:cfg.update({q.LOOP_CONFIG_KEY:str(loop),q.LOOP_DIRECT_CONFIG_KEY:True})
        if mtp:cfg.update({q.MTP_CONFIG_KEY:str(mtp),q.MTP_MODE_KEY:'on',q.MTP_SPEC_CONFIG_KEY:3})
        if vision:cfg['vision']=dict(exe=str(reader),model=str(trunk),mmproj=str(vpath),gpu=False,max_tokens=512,threads=4)
        if native:cfg['vision']['qwen4_temporal']=True
    else:
        cfg=official_local_setup(a,d,cache,model,eng,item,vision)
    tok=Path(cfg.get('tokenizer') or cache/'missing-tokenizer')
    if not tok.is_dir() or not any((tok/name).is_file() for name in ('vocab.json','tokenizer.json','tokenizer.model')):
        raise ValueError('Missing prepared tokenizer: '+str(tok)+'. Supply the matching local tokenizer files beside the model; no weights were downloaded.')
    if not Path(cfg['exe']).is_file():raise ValueError('Missing model-specific executable: '+cfg['exe'])
    cfg.update(model_name=model['model_name'],arch=model['arch'],backend=a.backend,port=a.port,lib_dirs=[str(eng)],
               t8_runtime='strata-0.2.26',t8_shape=shape,t8_component_sha256=item['sha256'],open_browser=False,host='127.0.0.1')
    cfg['t8_control']='031' if model.get('legacy31') else '044'
    atomic_json(a.output,cfg)

def official_local_setup(a,d,cache,model,eng,item,vision):
    # All network acquisition is disabled here. Explicit downloads belong to a separate user action.
    os.environ.update(STRATA_CONTROL_INSTALL='1',STRATA_INSTALL_DIR=str(cache),STRATA_NO_ACQUIRE='1')
    if model['shape']=='q4_lite':
        from strata_control import qwen4_family as q
        standalone=q.has_q4lite(a.backend) and model['format']=='strata'
        os.environ['STRATA_QWEN4_ON_MAIN']='0' if standalone else '1'
    import setup as modern
    modern.CONTROL=True;modern.home=lambda:cache
    modern.settings_path=lambda:cache/'setup-settings.json'
    modern.data_folder=lambda requested,move=False,yes=True,set_default=False:(cache/'data',[])
    modern.other_installs=lambda settings:[]
    # Hardware queries are local. Cache the two exact upstream PS probes before
    # denying general-purpose download-capable child commands.
    real_out=modern.out
    hw_cache={}
    def capture(cmd):
        if Path(str(cmd[0])).stem.lower()=='powershell':
            text=cmd[-1]
            if text=='(Get-CimInstance Win32_Processor).Name' or text.startswith('[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; Get-CimInstance Win32_VideoController |'):
                hw_cache[tuple(cmd)]=real_out(cmd);return hw_cache[tuple(cmd)]
        return real_out(cmd)
    if os.name=='nt':
        modern.out=capture
        try:
            capture(['powershell','-NoProfile','-Command','(Get-CimInstance Win32_Processor).Name'])
            modern.win_video_rows()
        finally:
            modern.out=lambda cmd: hw_cache[tuple(cmd)] if tuple(cmd) in hw_cache else real_out(cmd)
    def guard(event,args):
        if event=='socket.connect':raise RuntimeError('Offline model setup cannot download missing files')
        if event=='subprocess.Popen' and Path(str(args[0])).stem.lower() in ('curl','wget','git','pip','powershell','pwsh'):
            raise RuntimeError('Offline model setup cannot launch a downloader')
    sys.addaudithook(guard)
    def offline(*args,**kwargs):
        raise ValueError('This installer uses local files only; supply the requested model component.')
    modern.download=modern.download_single=modern._urlopen=offline
    local_run=modern.run
    def prepare_local(cmd,*args,**kwargs):
        if Path(str(cmd[0])).resolve()==Path(sys.executable).resolve():
            scripts=[Path(str(v)).resolve() for v in cmd[1:] if str(v).lower().endswith('.py')]
            names={'iq_pack.py','strata_tokenizer.py','qwen4_split_gguf.py'}
            if model['shape']=='q4_lite':
                names.update({'qwen4_strata_to_gguf.py','qwen4_strata_pack_fix.py',
                              'qwen4_vision_strata_to_gguf.py','qwen4_neutral_profile.py',
                              'qwen4_mtp_strata_rt.py','qwen4_mtp_strata_to_gguf.py','qwen4_mtp_rt.py',
                              'mtp_qwen4_rt.py'})
            allowed={TERMINAL/'tools'/n for n in names}
            if len(scripts)!=1 or scripts[0] not in allowed:offline()
        return local_run(cmd,*args,**kwargs)
    modern.run=prepare_local
    (cache/'data').mkdir(exist_ok=True)
    modern.pip_install=lambda *args,**kwargs:None
    modern.engine_step=lambda args,gpu,hip,amd,cuda_tk,vision:(None,eng,{'version':item['version']},[str(eng)],gpu,vision)
    from strata_control import shape_engine
    modern.engine_exe=lambda directory:str(eng/(('strata-q4-lite.exe' if standalone else 'strata.exe') if model['shape']=='q4_lite' else shape_engine.exe_name(model['shape'])))
    argv=['setup.py','--setup','--yes','--no-start','--family',model['family'],'--model',model['model'],'--gguf-dir',str(d),
          '--data-dir',str(cache/'data'),'--context',str(a.context),'--backend',a.backend,'--port',str(a.port),'--vision','cpu' if vision else 'no']
    if model['shape']=='q4_lite':argv+=['--mtp',a.qwen4_mtp,'--loop',a.qwen4_loop]
    if model['shape']=='ling32':argv+=['--mtp','off']
    if model.get('ple'):argv+=['--ple',model['ple']]
    if model['shape']=='inkling2':argv+=['--drafter','off']
    if model['family']=='hy4-flash' and model['format']=='gguf':argv+=['--mtp','off']
    sys.argv=argv;code=modern.main()
    if code:raise ValueError('Local model preparation failed, status '+str(code))
    configs=[]
    for path in cache.glob('strata-*.json'):
        value=json.loads(path.read_text(encoding='utf-8-sig'))
        if value.get('arch')==model['arch'] and value.get('args') and value.get('exe'):configs.append(value)
    if len(configs)!=1:raise ValueError('Local setup did not produce exactly one matching model configuration')
    return configs[0]

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--directory',type=Path,required=True)
    p.add_argument('--output',type=Path);p.add_argument('--adopt-cache',action='store_true')
    p.add_argument('--store',type=Path,default=ROOT/'optional-engines');p.add_argument('--cache',type=Path)
    p.add_argument('--backend',default='cuda');p.add_argument('--variant',default='cuda13');p.add_argument('--vision',action='store_true')
    p.add_argument('--context',type=int,default=4096);p.add_argument('--port',type=int,default=8080)
    p.add_argument('--vram-gib',type=float);p.add_argument('--ram-gib',type=float);p.add_argument('--gpu-arch');p.add_argument('--driver')
    p.add_argument('--qwen4-mtp',choices=['on','off'],default='off')
    p.add_argument('--qwen4-temporal',action='store_true')
    p.add_argument('--qwen4-loop',choices=['on','off'],default='off')
    p.add_argument('--glimmer-draft',action='store_true')
    p.add_argument('--legacy31',action='store_true')
    a=p.parse_args()
    if not a.adopt_cache and not a.output:p.error('--output required')
    if not 1<=a.port<=65535 or not 128<=a.context<=1048576:p.error('Invalid port or context')
    configure(a)

if __name__=='__main__':main()
