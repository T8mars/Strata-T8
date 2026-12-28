"""T8 launcher adapter for pinned upstream shape engines; the old DS/video lane is separate."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from tools.portable_feed_catalog import frozen,saved_component,select
from tools.portable_qwen4_temporal_runtime import MODEL as TEMPORAL_MODEL, NATIVE_MODELS, files as temporal_files

RUNTIME='strata-0.2.26'

def _check_temporal_route(cfg):
    vision = cfg.get('vision') if isinstance(cfg.get('vision'), dict) else {}
    args = cfg.get('args') or []
    reader = vision.get('qwen4_temporal') is True
    engine = '--qwen4-video' in args
    if not (reader or engine):
        return
    # The modern server also takes parallel slots from saved settings and
    # from --slots / --parallel. SQV1 has no batched engine protocol.
    flags = {arg.partition('=')[0] for arg in args if isinstance(arg, str)}
    parallel = cfg.get('parallel')
    if (not reader or not engine or cfg.get('t8_runtime') != RUNTIME
            or '--vision' not in args or flags.intersection({'--native-video', '--batch', '--slots', '--parallel'})
            or (parallel is not None and (type(parallel) is not int or parallel != 1))
            or vision.get('gpu') or vision.get('native_video')):
        raise ValueError('Qwen4 SQV1 引擎和视觉组件配置不一致。请在模型设置中重新选择原生视频并保存。')


def server_entry(root,cfg):
    root=Path(root)
    _check_temporal_route(cfg)
    if 't8_runtime' not in cfg:
        return root/'serve/server.py'
    if cfg['t8_runtime'] != RUNTIME:
        raise ValueError('Unsupported portable runtime: '+str(cfg['t8_runtime']))
    if cfg.get('t8_shape')=='comfy_glimmer':return root/'tools/portable_comfy_server.py'
    return root/'tools/portable_modern_server.py'

def hardware(backend,model,system,catalog):
    if model.get('legacy31'):
        from tools.portable_feed_catalog import legacy31
        catalog=legacy31()
    cards=system['gpu']; amd=system['amd']
    if backend in ('auto',None):backend='cuda' if cards else 'hip' if amd else None
    if backend=='cuda' and cards:
        g=cards[0];arch='sm_'+str(g['arch']).replace('sm_','').replace('.','')
        for variant in ('cuda13','cuda12'):
            try:item=select(catalog,model['shape'],backend,variant,arch=arch,driver=g['driver'])
            except ValueError:continue
            if not model.get('allowed_components') or [backend,variant] in model['allowed_components']:
                return item,g,arch
    if backend=='hip' and amd and not model.get('allowed_components'):
        g=amd[0];arch=g.get('arch','')
        for key,item in catalog.items():
            if key[:2]==(model['shape'],backend) and arch in item['archs']:return item,g,arch
    if backend=='sycl' and not model.get('allowed_components'):return select(catalog,model['shape'],'sycl'),{},None
    raise RuntimeError('No matching engine for this model / GPU / driver; check the signed component list.')

def saved_qwen4_options(data, model, cfg):
    """Only reuse opt-ins bound to this model and its resolved folder."""
    if cfg.get('model_name') != model.get('model_name'):
        return {}
    args = cfg.get('args', [])
    prefs = {}
    if model.get('format') == 'gguf' or '--ple-gguf' in args:
        if '--ple-gguf' not in args:
            return {}
        i = args.index('--ple-gguf') + 1
        if i >= len(args) or Path(args[i]).parent != data:
            return {}
    for key in ('mtp', 'loop'):
        path = cfg.get('qwen4_' + key)
        if isinstance(path, str) and path and Path(path).parent == data:
            prefs['qwen4_saved_' + key] = True
    if '--ple-gguf' not in args:
        return prefs
    # Match the launcher's argument order and both spellings of --max-context.
    for i, arg in enumerate(args):
        if arg == '--max-context' and i + 1 < len(args):
            raw = args[i+1]
        elif isinstance(arg, str) and arg.startswith('--max-context='):
            raw = arg.partition('=')[2]
        else:
            continue
        try:
            value = int(raw)
        except (ValueError, TypeError, OverflowError):
            continue
        if 512 <= value <= 131072:
            prefs['qwen4_saved_context'] = value
    # Ordinary Qwen4 GGUF packs also remember text vs. frames. Only the
    # temporal option is restricted to the native model allowlist.
    vision = cfg.get('vision') or {}
    if not isinstance(vision, dict):
        return prefs
    if not vision:
        prefs['qwen4_saved_mode'] = 'text'
    elif isinstance(vision.get('mmproj'), str) and Path(vision['mmproj']).parent == data:
        native = (model.get('model_name') in NATIVE_MODELS
                  and vision.get('qwen4_temporal') is True and '--qwen4-video' in args)
        prefs['qwen4_saved_mode'] = 'native' if native else 'frames'
    return prefs


def qwen4_sidecar_options(saved, explicit):
    """A single explicit opt-in supersedes the other stored opt-in, not another explicit flag."""
    choices = {}
    for key, other in (('mtp', 'loop'), ('loop', 'mtp')):
        choice = explicit.get(key)
        if choice is None:
            choice = 'on' if saved.get(key) and explicit.get(other) != 'on' else 'off'
        choices[key] = choice
    return choices


def temporal_settings(model, old, vision, requested):
    if model.get('model_name') in NATIVE_MODELS:
        previous = (old.get('vision') or {}).get('qwen4_temporal') is True
        if requested is None:
            requested = previous and vision != 'no'
        if requested and vision is None:
            vision = 'cpu'
    enabled = bool(requested and model.get('model_name') in NATIVE_MODELS
                   and model.get('vision_available') and vision in ('auto','cpu'))
    if requested and not enabled:
        raise ValueError('Native video requires a supported Qwen4 variant, its matching projector and CPU vision.')
    return vision, enabled


def preflight_temporal(portable, data, model, backend):
    root = portable.ROOT
    item, _, arch = hardware(backend, model, portable.fingerprint(data), frozen(root))
    temporal_files(root, arch=arch, backend=item['backend'], variant=item.get('variant'))


def saved_qwen4_cache(data, model, old):
    """Hint only: the worker still verifies the model and every prepared output."""
    if (os.environ.get('STRATA_T8_MODEL_CACHE') or model.get('shape') != 'q4_lite'
            or model.get('format') != 'gguf' or old.get('model_name') != model.get('model_name')
            or old.get('t8_shape') != 'q4_lite' or not isinstance(old.get('tokenizer'), str)):
        return None
    # Same-size GGUF revisions can share a model ID but never the prepared
    # pack. Consider both reviewed hashes before falling back to a new cache.
    digests = {model['files'][0]['sha256']}
    if model.get('previous_primary'):
        digests.add(model['previous_primary']['sha256'])
    tokenizer = Path(old['tokenizer'])
    if not tokenizer.is_absolute() or tokenizer.drive.startswith('\\\\') or '..' in tokenizer.parts:
        return None
    cache = tokenizer.parent.parent
    name = cache.name
    digests = {d for d in digests if name == 'qwen4-' + d[:16]}
    default = data.parent / '.strata-t8-cache' / name
    if not digests or cache == default or tokenizer.parts[-3:] != (name, 'pack', 'tokenizer'):
        return None
    try:
        if (default / 'prepared.json').is_file() or not tokenizer.is_dir():
            return None
        marker = cache / 'prepared.json'
        if (not marker.is_file() or marker.stat().st_size > 65536
                or any(p.resolve() != p for p in (marker, tokenizer))):
            return None
        saved = json.loads(marker.read_bytes())
        if (isinstance(saved, dict) and isinstance(saved.get('input'), str)
                and saved['input'] in digests and saved.get('outputs')):
            return cache.parent
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def build_shape_config(portable,data,model,context,backend,vision,port,native_video,speed,vision_tokens=None,
                       q4_sidecars=None, *, old=None, system=None):
    """Build an offline engine config without saving user settings or selecting a web model."""
    if speed:raise ValueError('This family does not use DeepSeek speed tuning')
    if vision=='gpu':raise ValueError('Use the model-specific CPU reader for this shape; GPU vision is not verified')
    root=portable.ROOT; data=Path(data).resolve()
    old = old or {}
    if model.get('family')=='glimmer':
        if native_video:raise ValueError('Muse-Glimmer does not implement SQV1 video')
        opts=q4_sidecars or {}
        if model['shape']=='comfy_glimmer':
            if vision not in (None,'no','auto'):raise ValueError('This ComfyUI adapter is text only')
            from tools.portable_glimmer import comfy_config
            return comfy_config(data,model,port or old.get('port',8080),context or 4096,
                                opts.get('comfy_port',old.get('comfy_port',8188)),
                                opts.get('glimmer_draft','off')=='on',RUNTIME)
        if 'comfy_port' in opts:raise ValueError('Comfy port is not a GGUF option')
        if vision is None:vision='no'
    saved = saved_qwen4_options(data, model, old) if model['shape'] == 'q4_lite' else {}
    if context is None:
        context = saved.get('qwen4_saved_context')
    # Changing only context/sidecars must not turn off the saved CPU reader.
    mode = saved.get('qwen4_saved_mode')
    if vision is None and mode in ('frames', 'native') and model.get('vision_available'):
        vision = 'cpu'
    prior = old if mode == 'native' else {}
    vision,q4_temporal=temporal_settings(model,prior,vision,native_video)
    if system is None:system=portable.fingerprint(data)
    item,card,arch=hardware(backend,model,system,frozen(root))
    with tempfile.TemporaryDirectory(prefix='.shape-config-',dir=root) as tmp:
        out=Path(tmp)/'configuration.json'
        cmd=[sys.executable,'-I','-B','-X','utf8','-u',str(root/'tools/portable_shape_worker.py'),'--directory',str(data),
             '--output',str(out),'--backend',item['backend'],'--variant',item.get('variant') or '',
             '--context',str(context or (32768 if model['shape']=='q4_lite' else 4096)),'--port',str(port or old.get('port',8080)),'--ram-gib',str(system['ram'])]
        if model['shape']=='q4_lite':
            previous = {key: saved.get('qwen4_saved_' + key) for key in ('mtp', 'loop')}
            for key, choice in qwen4_sidecar_options(previous, q4_sidecars or {}).items():
                cmd+=['--qwen4-'+key,choice]
        cache = saved_qwen4_cache(data, model, old)
        if cache is not None:cmd+=['--cache',str(cache)]
        if model['shape']=='glimmer' and opts.get('glimmer_draft')=='on':cmd+=['--glimmer-draft']
        if model.get('legacy31'):cmd.append('--legacy31')
        if q4_temporal:cmd+=['--qwen4-temporal']
        if arch:cmd+=['--gpu-arch',arch]
        if card.get('driver') and item['backend']=='cuda':cmd+=['--driver',str(card['driver'])]
        if card.get('vram_gb'):cmd+=['--vram-gib',str(card['vram_gb'])]
        if vision=='cpu' or (vision=='auto' and model['vision_available']):cmd+=['--vision']
        subprocess.run(cmd,cwd=root,check=True)
        cfg=portable.validate_config(portable.read_json(out),require_args=True)
    if cfg['model_name']!=model['model_name'] or cfg['t8_component_sha256']!=item['sha256']:
        raise ValueError('Configuration identity mismatch')
    if vision_tokens and 'vision' in cfg:cfg['vision']['max_tokens']=int(vision_tokens)
    return cfg


def configure_shape(portable,data,model,context,backend,vision,port,native_video,speed,vision_tokens=None,q4_sidecars=None):
    data=Path(data).resolve()
    state=portable.read_state();cfg_path=portable.config_path({'portable_config':'strata-'+model['model_name']+'.json'})
    old=portable.read_config(cfg_path) if cfg_path.exists() else {}
    system=portable.fingerprint(data)
    cfg=build_shape_config(portable,data,model,context,backend,vision,port,native_video,speed,vision_tokens,q4_sidecars,old=old,system=system)
    for name in ('api_key','host'):
        if name in old:cfg[name]=old[name]
    original=cfg_path.read_bytes() if cfg_path.is_file() else None
    try:
        portable.save_json(cfg_path,cfg)
        state.update(portable_data_dir=str(data),portable_config=cfg_path.name,portable_fingerprint=system)
        portable.save_json(portable.STATE,state)
    except BaseException:
        if original is None:cfg_path.unlink(missing_ok=True)
        else:portable.atomic_bytes(cfg_path,original)
        raise
    return 0,cfg_path

def standard_qwen(root, cfg, system, backend):
    """Mount the current general engine without moving any legacy pack or draft state."""
    root=Path(root)
    if (cfg.get('vision') or {}).get('native_video') or '--native-video' in cfg['args']:
        raise ValueError('Native GENIV uses the paired compatibility engine; turn it off for the current engine.')
    item,_,_=hardware(backend,{'shape':'engine'},system,frozen(root))
    import json
    output=subprocess.check_output([sys.executable,'-I','-B','-X','utf8',str(root/'tools/portable_shape_component.py'),
        'verify','--shape','engine','--backend',item['backend'],'--variant',item.get('variant') or ''],cwd=root)
    receipt=json.loads(output)
    eng=Path(receipt['directory']).resolve()
    if not eng.is_relative_to((root/'optional-engines').resolve()) or receipt['sha256']!=item['sha256'] or not (eng/'strata.exe').is_file():
        raise ValueError('Unexpected verified standard engine identity')
    cfg={**cfg,'t8_runtime':RUNTIME,'t8_control':'044','t8_shape':'engine','t8_legacy_delivery':True,
         't8_component_sha256':item['sha256'],'exe':str(eng/'strata.exe'),'lib_dirs':[str(eng)],'backend':item['backend']}
    if cfg.get('vision'):
        if not (eng/'strata-vision.exe').is_file():raise ValueError('This component has no matching image reader')
        cfg['vision']={**cfg['vision'],'exe':str(eng/'strata-vision.exe'),'native_video':False}
    return cfg


def verify_saved_runtime(root, cfg, system):
    _check_temporal_route(cfg)
    root=Path(root).resolve()
    shape, backend=cfg.get('t8_shape'), cfg.get('backend')
    if shape=='comfy_glimmer':
        from tools.portable_glimmer import validate_comfy
        validate_comfy(cfg)
        return
    pin=cfg.get('t8_component_sha256')
    item=saved_component(root,pin,shape,backend)
    variant=item.get('variant') or ''
    _,_,arch=hardware(backend, {'shape':shape}, system, {(shape,backend,variant):item})
    command=[sys.executable,'-I','-B','-X','utf8',str(root/'tools/portable_shape_component.py'),
             'verify','--shape',shape,'--backend',backend,'--saved-sha256',pin]
    result=subprocess.run(command,cwd=root,capture_output=True,text=True,encoding='utf-8',errors='replace')
    if result.returncode:
        raise ValueError(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else 'Signed engine verification failed')
    receipt=json.loads(result.stdout)
    folder=Path(receipt['directory']).resolve()
    expected=root/'optional-engines'/(item['name'].removesuffix('.tar.gz')+'-'+pin[:16])
    if (folder!=expected or receipt['sha256']!=pin or receipt['asset']!=item['name']
            or [Path(p).resolve() for p in cfg.get('lib_dirs',[])]!=[folder]):
        raise ValueError('Saved executable libraries do not match the signed component')
    signed={folder/name for name in receipt['executables']}
    vis=cfg.get('vision') or {}
    if vis.get('qwen4_temporal') is True:
        if shape!='q4_lite' or cfg.get('model_name') not in NATIVE_MODELS:
            raise ValueError('Unexpected saved Qwen4 temporal model')
        exe,reader=temporal_files(root,arch=arch,backend=backend,variant=variant)
        expected_exe,expected_vision={exe.resolve()},{reader.resolve()}
    else:
        expected_exe=expected_vision=signed
    if (Path(cfg['exe']).resolve() not in expected_exe or not Path(cfg['exe']).is_file()
            or (vis and (Path(vis['exe']).resolve() not in expected_vision or not Path(vis['exe']).is_file()))):
        raise ValueError('Saved engine or vision executable does not match the verified runtime')


def refresh_shape(portable,path,state,current):
    # A program update must not implicitly prepare a new model or force a new
    # optional engine. Explicit model/engine selection is the opt-in upgrade.
    cfg=portable.read_config(path)
    try:
        verify_saved_runtime(portable.ROOT,cfg,current)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError) as error:
        raise RuntimeError('已保留原模型、配置和缓存。请在设置页修复或安装匹配的引擎，再选择现有模型目录；无需重新下载模型。 '+str(error)) from error
    state['portable_fingerprint']=current
    portable.save_json(portable.STATE,state)
