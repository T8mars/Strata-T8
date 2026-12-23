"""Local DeepSeek pack discovery and portable configuration; never downloads weights."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re

if __package__:
    from . import portable_ds_smart as smart
else:
    import portable_ds_smart as smart


DEFAULT_CONTEXT = 8192
MAX_CONTEXT = 131072  # shared upper bound of the portable settings and chat UI


def small_text(path, limit=32*1024**2):
    if not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise RuntimeError('Missing or oversized DeepSeek metadata: '+path.name)
    return path.read_text(encoding='utf-8-sig')


TEMPLATE_1214 = "fdcec095c496ddd4f7bf5272d906814a2f59c781a9a5075feefa6eae337b9910"
REVISIONS = {
    "OpenUncensored/DeepSeek-V4.1-Flash-1214-Uncensored": "9b1a13fd6656c47aab4b6e0031e504b1db046ad6",
    "deepseek-ai/DeepSeek-V4.1-Flash-1214": "1589ebaad349c28fa53ee02584ff0b48c1728522",
    "unsloth/DeepSeek-V4.1-Flash-1214-GGUF": "d84dcdef7b153330554f89c54070152486b12b8f",
    "peasantsmith/DeepSeek-V4.1-Flash-1214-Maya-GGUF": "64e41a14661866722fed0836845e1f25a7e20e16",
}


class RawCheckpointError(RuntimeError):
    """A recognized raw download, not a directory the engine can launch."""


def _shared_output(directory):
    """Offer a hint only when the validated pack indexes both original Engram tables."""
    if not directory.name:
        return None
    out = directory.with_name(directory.name + '-native')
    try:
        if out.resolve() != out or not (out/'deepseek-source.json').is_file():
            return None
        model = inspect_pack(out)
        if model['ds_release'] != '1214':
            return None
        indexed = {Path(item['file']) for item in model['files']}
        for i in (47, 48):
            name = f'model-{i:05d}-of-00048.safetensors'
            table = out/'weights'/name
            if table not in indexed or not table.samefile(directory/name):
                return None
        return out
    except (OSError, ValueError, RuntimeError):
        return None


def raw_progress(directory):
    """Report bytes, not authenticity. Both 1214 sources have identical file sizes."""
    directory = Path(directory).resolve()
    config = directory/'config.json'
    index = directory/'model.safetensors.index.json'
    if not config.is_file() or not index.is_file() or config.stat().st_size > 65536:
        return None
    catalog = Path(__file__).resolve().parents[1]/'data/deepseek1214.json'
    files = json.loads(catalog.read_bytes())['deepseek-ai']['files']
    if (config.resolve()!=config or index.resolve()!=index
            or index.stat().st_size != files[index.name][0]
            or hashlib.sha256(config.read_bytes()).hexdigest()!=files[config.name][1]):
        return None
    received = total = shards = complete = 0
    for name, (size, _) in files.items():
        total += size
        final = directory/name
        partial = directory/(name+'.partial')
        for path in (final, partial):
            try:
                if not path.is_file():
                    continue
                if path.resolve()!=path:
                    return None
                length = path.stat().st_size
            except FileNotFoundError:  # download may have just promoted the file
                continue
            if length > size:
                return None
            received += length
            if path == final and length == size:
                complete += 1
                shards += name.endswith('.safetensors')
            break
    ready = complete == len(files)
    output = _shared_output(directory) if ready else None
    if output:
        message = f'DeepSeek 1214 已转换，无需重复操作。请选择「{output.name}」模型目录，不要选择原始目录。'
    elif ready:
        message = ('DeepSeek 1214 原始文件大小已齐。已转换请直接选择输出目录；'
                   '否则请用 tools/prepare_deepseek1214.py 校验并转换。')
    else:
        percent = min(99.99, received*100/total)
        message = (f'DeepSeek 1214 原始文件未就绪：{received/1e9:.2f} / {total/1e9:.2f} GB'
                   f'（{percent:.2f}%），大小完整的分片 {shards}/48。请等待下载和校验完成，再选择转换后的目录。')
    return dict(path=str(directory), received=received, total=total, shards=shards,
                sizes_complete=ready, message=message)


def pack_digest(directory):
    h = hashlib.sha256()
    for name in ('ds4.txt','tensors.txt','engram.bin','tokenizer/vocab.json',
                 'tokenizer/merges.txt','tokenizer/token_type.json','tokenizer/tokenizer.json',
                 'tokenizer/chat_template.jinja'):
        path = directory/name
        if path.stat().st_size>64*1024**2:
            raise RuntimeError('Oversized pack metadata: '+name)
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def pack_identity(directory, files, tensors, geometry, omitted=()):
    names = [p.name.lower() for p,_ in files.values()]
    path = directory/'deepseek-source.json'
    template = small_text(directory/'tokenizer/chat_template.jinja',1024*1024)
    modern = hashlib.sha256(template.encode()).hexdigest()==TEMPLATE_1214
    hints = names+[geometry.get('model_name',''),geometry.get('general.name','')]
    if not modern and not path.exists() and not any(re.search(r'(?<!\d)1214(?!\d)',n) for n in hints):
        return '1017','deepseek-v4.1-flash-1017'
    if not modern or any(re.search(r'(?<!\d)1017(?!\d)',n) for n in hints):
        raise RuntimeError('DeepSeek 1214 requires its own chat template and matching weights; do not reuse a 1017 pack')
    if not path.is_file():
        raise RuntimeError('1214: use tools/prepare_deepseek1214.py to verify source and prepare this pack')
    record=json.loads(small_text(path,65536))
    source=record.get('repository') if isinstance(record,dict) else None
    if (not isinstance(source,str) or source not in REVISIONS or record.get('revision')!=REVISIONS[source]
            or record.get('schema')!=1 or record.get('index')!=pack_digest(directory)
            or not isinstance(record.get('files'),list)
            or [row for i,row in enumerate(record['files']) if i not in omitted]
               !=[[p.name,s,p.stat().st_mtime_ns] for p,s in files.values()]):
        raise RuntimeError('DeepSeek 1214 pack changed or unknown source; re-import the original weights')
    required={'head.weight','norm.weight','layers.1.engram.embed.weight','layers.14.engram.embed.weight'}
    required.update(f'layers.{i}.attn_norm.weight' for i in range(40))
    if not required.issubset(tensors):
        raise RuntimeError('Incomplete DeepSeek 1214 layers, head or Engram')
    suffix='-openuncensored' if source.startswith('OpenUncensored/') else ''
    return '1214','deepseek-v4.1-flash-1214'+suffix


def selected_root(selection):
    """Map a selected weight back to its own prepared pack, never a sibling model."""
    path = Path(selection).expanduser().resolve()
    folder = path.parent if path.suffix.lower() == '.gguf' and path.is_file() else path
    if folder.name.lower() != 'weights':
        return path
    root = folder.parent
    if not (root/'ds4.txt').is_file() or not (root/'deepseek-source.json').is_file():
        return path
    try:
        headers = small_text(root/'tensors.txt').splitlines()
    except (OSError, UnicodeError, RuntimeError):
        return path
    if path != folder and not any(line.startswith('file ') and line.split(None, 2)[-1] == path.name
                                  for line in headers):
        return path
    return root


_OPTIONAL = {'../vision/vision.bin': 'vision', '../draft/dspark.bin': 'draft'}
_AUX = ('engram.bin', 'tokenizer/vocab.json', 'tokenizer/merges.txt',
        'tokenizer/token_type.json', 'tokenizer/tokenizer.json', 'tokenizer/chat_template.jinja')


def _local_index(directory, geometry, lines):
    """The converter owns weights/ in native packs. Never fall back to the author's drive."""
    names = [line.split(None, 2)[-1] for line in lines if line.startswith('file ')]
    if (not (directory/'deepseek-source.json').is_file() or
            geometry.get('model_dir','').replace('\\','/').rstrip('/').split('/')[-1].lower() != 'weights'
            or not names or not re.fullmatch(r'(?:OpenUncensored|deepseek-ai)-1214(?:-\d+-of-\d+)?\.gguf',names[0])):
        return None
    receipt = json.loads(small_text(directory/'deepseek-source.json',65536))
    rows = receipt.get('files') if isinstance(receipt,dict) else None
    if (not isinstance(rows,list) or len(rows)!=len(names) or receipt.get('index')!=pack_digest(directory)
            or len(set(names))!=len(names)):
        raise RuntimeError('DeepSeek 1214 pack changed: 请恢复原始索引文件。')
    base = directory/'weights'
    missing, omitted = [], set()
    for i, (name,row) in enumerate(zip(names,rows)):
        rel = name.replace('\\','/')
        role = _OPTIONAL.get(rel)
        if not role and not re.fullmatch(r'[A-Za-z0-9_.-]+\.(?:gguf|safetensors)', rel):
            # Existing imports may explicitly reference an external projector or drafter.
            # Only the original verified installation may use that legacy layout.
            if Path(geometry['model_dir']) == base:
                return None
            raise RuntimeError('原包引用外部配套文件，不能自动迁移。请使用配套文件重新导入。')
        file = directory/rel[3:] if role else base/rel
        if file.resolve()!=file or not isinstance(row,list) or len(row)!=3 or row[0]!=file.name:
            raise RuntimeError('DeepSeek 1214 pack changed: '+name)
        if not file.exists():
            if role:
                omitted.add(i)
            else:
                missing.append(('Engram' if name.endswith('.safetensors') else '主模型')+'：'+file.name)
        elif not file.is_file() or file.stat().st_size!=row[1] or file.stat().st_mtime_ns!=row[2]:
            raise RuntimeError('DeepSeek 1214 pack changed: 文件大小或修改时间不匹配：'+file.name+'。请保留原始文件时间重新解压。')
    if missing:
        raise RuntimeError('所选模型包的 weights 目录缺少必需文件：'+'；'.join(missing))
    roles = {_OPTIONAL[names[i].replace('\\','/')] for i in omitted}
    # Renumber both the file table and tensor references (e.g. vision after removing draft).
    mapping = {i:j for j,i in enumerate(i for i in range(len(names)) if i not in omitted)}
    result = []
    for line in lines:
        fields = line.split()
        if not fields:
            continue
        pos = 1 if fields[0]=='file' else 3
        if len(fields)<=pos or not fields[pos].isdecimal():
            raise RuntimeError('Invalid DeepSeek 1214 index')
        idx = int(fields[pos])
        if idx in omitted:
            if fields[0]=='t':
                role = _OPTIONAL[names[idx].replace('\\','/')]
                if not (fields[1].startswith('mtp.') if role=='draft' else
                        fields[1].startswith(('vision.', 'aligner.', 'image_')) or fields[1].endswith('.bias_vl')):
                    raise RuntimeError('Cannot omit a required DeepSeek tensor')
            continue
        if idx not in mapping:
            raise RuntimeError('Invalid DeepSeek 1214 file number')
        fields[pos] = str(mapping[idx])
        result.append(' '.join(fields))
    if 'draft' in roles:
        for key in list(geometry):
            if key.startswith('dspark_'):
                del geometry[key]
        geometry['compress_ratios'] = ','.join(geometry.get('compress_ratios','').split(',')[:40])
    if 'vision' in roles:
        for key in list(geometry):
            if key.startswith('vision.') or key == 'image_token_id':
                del geometry[key]
    remap = bool(roles) or Path(geometry['model_dir']) != base
    geometry['model_dir'] = str(base)
    return result, omitted, remap


def _projected_pack(directory, geometry, lines, cache=None):
    """Build a tiny, immutable launch index. Do not change the source receipt or link any weights."""
    blob = {'ds4.txt': ''.join(f'{k} {v}\n' for k,v in geometry.items()).encode(),
            'tensors.txt': ('\n'.join(lines)+'\n').encode()}
    digest = hashlib.sha256()
    for name in ('ds4.txt','tensors.txt',*_AUX):
        content = blob[name] if name in blob else (directory/name).read_bytes()
        digest.update(hashlib.sha256(content).digest())
    key = digest.hexdigest()
    if cache is None:
        return key
    import tempfile
    target = cache/key
    if target.resolve()!=target:
        raise RuntimeError('不支持链接的模型索引缓存目录。')
    cache.mkdir(parents=True,exist_ok=True)
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=cache) as td:
            tmp = Path(td)/'index'
            (tmp/'tokenizer').mkdir(parents=True)
            for name in (*blob,*_AUX):
                (tmp/name).write_bytes(blob[name] if name in blob else (directory/name).read_bytes())
            if pack_digest(tmp)!=key:
                raise RuntimeError('模型文件已变化，请重新检查目录。')
            try:
                tmp.rename(target)
            except FileExistsError:
                pass  # another launcher prepared the identical view
    if not _valid_view(target,key):
        raise RuntimeError('模型索引缓存异常，请移除该缓存后重试：'+str(target))
    return key


def _valid_view(folder, key):
    try:
        return (folder.resolve()==folder and all((folder/n).resolve()==folder/n for n in ('ds4.txt','tensors.txt',*_AUX))
                and pack_digest(folder)==key)
    except (OSError, RuntimeError):
        return False


def _cache(root):
    return Path(root)/'.strata-t8-cache'/'deepseek1214'




def _read_geometry(directory):
    geometry = {}
    for line in small_text(directory/'ds4.txt', 65536).splitlines():
        if line.strip():
            fields = line.split(None, 1)
            if len(fields) != 2:
                raise RuntimeError('Invalid DeepSeek geometry field')
            key, value = fields
            if key in geometry:
                raise RuntimeError('Duplicate DeepSeek geometry field: '+key)
            geometry[key] = value
    return geometry


def inspect_pack(directory, *, cache=None):
    """Check every indexed tensor's byte range without reading multi-GB weights."""
    directory = selected_root(directory)
    geometry = _read_geometry(directory)
    expected = {'hidden_size':'5120', 'num_hidden_layers':'40', 'vocab_size':'129280'}
    if any(geometry.get(k) != v for k, v in expected.items()):
        raise RuntimeError('This pack does not match DeepSeek V4.1 Flash (1017/1214)')
    limit = geometry.get('max_position_embeddings', str(MAX_CONTEXT))
    if not re.fullmatch(r'[0-9]{1,10}', limit) or int(limit) < 512:
        raise RuntimeError('Invalid DeepSeek max_position_embeddings in ds4.txt')
    context_limit = min(MAX_CONTEXT, int(limit))
    lines = small_text(directory/'tensors.txt').splitlines()
    local = _local_index(directory, geometry, lines)
    lines, omitted, remap = local or (lines, (), False)
    base = Path(geometry.get('model_dir', str(directory))).expanduser()
    base = (base if base.is_absolute() else directory/base).resolve()
    files, tensors = {}, set()
    for line in lines:
        if line.startswith('file '):
            _, index, name = line.split(None, 2)
            if not index.isdecimal() or int(index) in files or any(ord(c)<32 for c in name):
                raise RuntimeError('Invalid DeepSeek file index')
            path = (base/name).resolve()
            if not path.is_file() or not path.stat().st_size:
                raise RuntimeError('DeepSeek model file is missing: '+str(path))
            files[int(index)] = (path, path.stat().st_size)
        elif line.startswith('t '):
            fields = line.split()
            if len(fields) < 7:
                raise RuntimeError('Invalid DeepSeek tensor record')
            _, name, dtype, index, offset, count, *dims = fields
            if not all(v.isdecimal() for v in [index,offset,count,*dims]):
                raise RuntimeError('Invalid DeepSeek tensor byte range')
            index, offset, count = int(index), int(offset), int(count)
            if (name in tensors or index not in files or not count or min(map(int,dims))<1
                    or offset+count>files[index][1]):
                raise RuntimeError('Truncated or duplicate DeepSeek tensor: '+name)
            tensors.add(name)
        elif line.strip():
            raise RuntimeError('Unknown DeepSeek index record')
    if not files or not tensors or 'embed.weight' not in tensors:
        raise RuntimeError('Incomplete DeepSeek tensor index')
    for name in ('engram.bin', 'tokenizer/vocab.json', 'tokenizer/merges.txt',
                 'tokenizer/token_type.json', 'tokenizer/tokenizer.json', 'tokenizer/chat_template.jinja'):
        path = directory/name
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError('Missing DeepSeek auxiliary file: '+name)
    try:
        pictures = (int(geometry.get('vision.num_hidden_layers', '0')) > 0
                    and 0 <= int(geometry.get('image_token_id', '-1')) < 129280
                    and any(t.startswith('vision.') for t in tensors)
                    and any(t.startswith('aligner.') for t in tensors))
    except ValueError:
        pictures = False
    release,name=pack_identity(directory,files,tensors,geometry,omitted)
    projection = _projected_pack(directory,geometry,lines,cache) if remap else None
    draft=(all('mtp.'+str(i)+'.attn.wq_a.weight' in tensors for i in range(3))
           and geometry.get('dspark_block_size','0') not in ('','0')
           and len(geometry.get('compress_ratios','').split(','))==43)
    return {'family':'deepseek41','model':'LOCAL','model_name':name,'ds_release':release,
            'smart_layout':smart.compatible_layout(geometry),
            'context_limit':context_limit, 'dspark_available':draft and 'mtp.0.main_proj.weight' in tensors,
            'pack_dir':str(directory), 'text_only':not pictures, 'vision_available':pictures,
            **({'local_weights':True} if local else {}),
            **({'index_key':projection} if projection else {}),
            'files':[{'file':str(p), 'size':n} for p,n in files.values()]}


def _compute_capability(card):
    """nvidia-smi reports 12.0; setup and saved fingerprints also use 120 or sm_120."""
    value = str(card.get('arch', '')).removeprefix('sm_')
    if not re.fullmatch(r'[1-9][0-9]?\.?[0-9]', value):
        raise RuntimeError('无法识别 NVIDIA GPU 计算能力，请检查显卡驱动。')
    return int(value.replace('.', ''))


def check_hardware(portable, cfg):
    """Fail before replacing settings when the bundled CUDA engine cannot run."""
    args = cfg.get('args', [])
    index = 0
    for i, arg in enumerate(args):
        if arg in ('--gpu', '--gpus') and i + 1 < len(args): index = int(args[i + 1].split(',')[0])
        elif arg.startswith(('--gpu=', '--gpus=')): index = int(arg.split('=', 1)[1].split(',')[0])
    card = next((g for g in portable.upstream.gpus() if g['index'] == index), None)
    if card is None:
        raise RuntimeError('DeepSeek needs an NVIDIA GPU; no selected NVIDIA card was detected')
    build = portable.read_json(portable.ROOT/'engine-dsv41/BUILD.json')
    arch = _compute_capability(card); supported = portable.upstream.arch_numbers(build.get('archs'))
    compatible = any(arch // 10 == base // 10 and arch >= base for base in supported)
    compatible |= bool(supported and build.get('ptx') and arch >= max(supported))
    if not compatible or portable.upstream.driver_major(card) < 580:
        raise RuntimeError('This DeepSeek engine requires a compatible CUDA 13 GPU and NVIDIA driver 580 or later')
    if card.get('vram_gb', 0) < 11.5 or portable.upstream.ram_gb() < 46:
        raise RuntimeError('DeepSeek requires at least 12 GB VRAM and 46 GB system RAM; this native pack also needs fast SSD storage')
    return card


def matches_config(model, cfg):
    """A folder can be re-imported in place. Do not run a stale tokenizer or model ID."""
    if (model.get('family') != 'deepseek41' or cfg.get('arch') != 'deepseek41'
            or cfg.get('model_name') != model['model_name']
            or cfg.get('deepseek_release', '1017') != model['ds_release']):
        return False
    args = cfg.get('args', [])
    if retired_speed(args):
        return False
    speed = saved_speed(args)
    if profile_conflict(args, speed):
        return False
    if speed == 'smart':
        if not smart_capable(model) or not cfg.get('cwd') or not smart.valid_config(cfg, cfg['cwd']):
            return False
    elif Path(cfg.get('exe') or '').parent.name.lower() == smart.FOLDER:
        return False
    if speed == 'quality':
        if (not turbo_capable(model) or not valid_local_args(args, speed)
                or not cfg.get('cwd') or Path(cfg.get('exe') or '') != Path(cfg['cwd']) / SPRINT_ENGINE):
            return False
    if speed in REDUCED_MODES and (not turbo_capable(model) or not cfg.get('cwd')
                                 or not valid_reduced_mode(cfg, speed, cfg['cwd'])):
        return False
    packs = [args[i+1] if arg == '--pack' and i+1 < len(args) else arg.partition('=')[2]
             for i, arg in enumerate(args) if arg == '--pack' or arg.startswith('--pack=')]
    folder = Path(model['pack_dir'])
    tokenizer = cfg.get('tokenizer')
    expected = folder
    if _option(args, '--vision')=='on' and not model.get('vision_available'):
        return False
    if speed in ('dspark', *PROFILE_MODES) and not model.get('dspark_available'):
        return False
    if model.get('index_key'):
        if not isinstance(cfg.get('cwd'),str) or not cfg['cwd']:
            return False
        expected = _cache(cfg['cwd'])/model['index_key']
        if not _valid_view(expected,model['index_key']):
            return False
    return (len(packs) == 1 and Path(packs[0]) == expected
            and isinstance(tokenizer, str) and Path(tokenizer) == folder/'tokenizer')


def set_option(args, flag, value):
    """Replace a valued DeepSeek flag without discarding a following option."""
    kept = []
    skip = False
    for arg in args:
        if skip:
            skip = False
            if not arg.startswith('--'):
                continue
        if arg == flag:
            skip = True
        elif not arg.startswith(flag+'='):
            kept.append(arg)
    return kept+[flag, str(value)]


# 40 x 384 little-endian uint32 routing counts, not weights or conversation text.
# Relative to the engine cwd; the package may be moved between machines.
TURBO_PROFILE = 'data/deepseek1214-ou.profile'
TURBO_SHA256 = 'ee4f22bf9ec3a418505776736618e2c75ec10572f4edd1a02ff11d6f4a823019'
SPEEDS = {'full': (6, 'none'), 'faster': (5, 'none'), 'dspark': (6, 'on'),
          'balance4': (4, 'on'), 'light3': (3, 'on'), 'quality': (6, 'on'), 'smart': (6, 'on')}
QUALITY_PROFILE = smart.PROFILE
QUALITY_SHA256 = '6da5b3af79c45749cfee9a4fd16bcdfb5fad923ecd8241792cbf458c0f8f0254'
LOCAL_MODES = ('quality', 'smart')
REDUCED_MODES = ('balance4', 'light3')
PROFILE_MODES = (*REDUCED_MODES, *LOCAL_MODES)
# Local build, not a replacement for the bundled multi-architecture engine.
SPRINT_ARCHS = (89, 120)
SPRINT_ENGINE = 'engine-dsv41-sprint/strata-dsv41.exe'
SPRINT_SHA256 = '8d60b2383f575e26c2db54ef739d7ef8bda33de7fc0f2b3e5e05b3504c759325'


def available_store_bytes():
    """Free physical and commit space in this process, measured at engine load."""
    import ctypes
    class Memory(ctypes.Structure):
        _fields_ = [('size', ctypes.c_uint32), ('load', ctypes.c_uint32),
                    ('total', ctypes.c_uint64), ('available', ctypes.c_uint64),
                    ('commit', ctypes.c_uint64), ('remaining', ctypes.c_uint64),
                    ('virtual', ctypes.c_uint64 * 3)]
    info = Memory()
    info.size = ctypes.sizeof(info)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
        raise RuntimeError('无法读取可用内存，已暂停 DeepSeek 加载。请稍后重试。')
    return min(info.available, info.remaining)


def guard_store(args, env):
    """Limit the 1214 MXFP4 expert cache per start. No model, routing or config changes."""
    import math
    # The native flag is decimal GB. Keep room for the OS, pinned buffers,
    # runtime and prompt spikes. A zero store is not a small cache: it turns
    # the store off, so do not silently round low memory down to zero.
    free = available_store_bytes() / 1e9
    if free < 27:
        raise RuntimeError('DeepSeek 1214 可用内存或系统提交余量不足 27 GB，请释放其他模型再试。')
    # At 108 GB available, bound the store to 68 GB before pinned buffers.
    ceiling = int(free - min(40, max(23, free * 3 / 8)))
    override = env.get('DS4_STORE_GB')
    flag = _option(args, '--ssd-cache')
    explicit = override if override is not None else flag
    requested = -1.0
    if explicit is not None:
        try:
            requested = float(explicit)
        except ValueError:
            requested = float('nan')
        if not math.isfinite(requested):
            raise RuntimeError('无效的 DeepSeek 专家缓存大小。')
        if 0 <= requested <= ceiling:
            return args, env
    # Leave room for the native all-resident optimization on large hosts.
    if free >= 430 and requested < 0:
        return args, env
    if override is not None:
        env = dict(env)
        del env['DS4_STORE_GB']
    print(f'[strata] DeepSeek 1214: {free:.1f} GB available; expert cache limited to {ceiling} GB', flush=True)
    return set_option(args, '--ssd-cache', ceiling), env


def launch_1214(args, env):
    """Apply transient text tuning, never save it into a later Full/vision profile."""
    if retired_speed(args):
        raise RuntimeError('旧档位已移除，请重新选择 3 至 6 专家。')
    if smart.FLAG in args:
        args, env = smart.translate(args, env)
    elif '--t8-quality' in args:
        # Keep headroom for the Windows compositor during verification. Keep
        # the established LRU default. The reuse policy is opt-in.
        defaults = [('--reserve-mib', 1250), ('--ssd-policy', 'lru')]
        if (os.cpu_count() or 0) >= 24:
            defaults.append(('--cpu-threads', 16))
        for flag, value in defaults:
            if _option(args, flag) is None:
                args = [*args, flag, str(value)]
    return guard_store(args, env)


def valid_reduced_mode(cfg, speed, root):
    # These two modes use the stock dsv41 verifier, never Sprint's approximate binary.
    args = cfg.get('args', [])
    flags = [item.split('=', 1)[0] for item in args]
    vision = _option(args, '--vision')
    if vision not in ('off', 'on') or (vision == 'on' and speed != 'light3'):
        return False
    required = {'--expert-profile': TURBO_PROFILE, '--vision': vision,
                '--experts': str(SPEEDS[speed][0]), '--dspark': 'on'}
    return (Path(cfg.get('exe') or '') == Path(root)/'engine-dsv41/strata-dsv41.exe'
            and '--t8-quality' not in flags and '--t8-sprint' not in flags
            and flags.count('--profile-readonly') == 1 and '--profile-readonly' in args
            and all(flags.count(k) == 1 and _option(args, k) == v for k, v in required.items()))


def valid_local_args(args, speed):
    profile = QUALITY_PROFILE
    required = {'--expert-profile':profile, '--vision':'off', '--experts':str(SPEEDS[speed][0]), '--dspark':'on'}
    flags = [item.split('=', 1)[0] for item in args]
    return (args.count('--t8-' + speed) == 1 and flags.count('--profile-readonly') == 1 and '--profile-readonly' in args
            and flags.count('--t8-quality') + flags.count('--t8-sprint') + flags.count(smart.FLAG) == 1
            and _option(args, '--parallel') in (None, '1') and ',' not in (_option(args, '--gpus') or '')
            and all(flags.count(k) == 1 and _option(args, k) == v for k, v in required.items()))


def check_quality_profile(root):
    path = Path(root)/QUALITY_PROFILE
    if (not path.is_file() or path.stat().st_size != 40 * 384 * 4
            or hashlib.sha256(path.read_bytes()).hexdigest() != QUALITY_SHA256):
        raise RuntimeError('六专家路由统计文件缺失或损坏，请校验整合包或选择完整质量。')
    for key in ('DS4_TOPK','DS4_LANE_SKIP','DS4_SKIP_CPU','DS4_YOCO_KEEP','STRATA_DS4_DISK_SKIP_W',
                'STRATA_DS4_RAM_SKIP_W','STRATA_DS4_PROMPT_SKIP','DS4_YOCO'):
        if key in os.environ:
            raise RuntimeError('质量优先档禁止覆盖专家或提示词计算，请先移除环境变量 ' + key)


def check_smart_engine(root, card, env=None):
    smart.check_platform(card, _compute_capability(card))
    smart.check_env(os.environ)
    smart.check_env(env or {})
    return smart.verify_pair(root)


def check_sprint_engine(root, card):
    if _compute_capability(card) not in SPRINT_ARCHS:
        raise RuntimeError('本机加速引擎仅适用于 CUDA SM 8.9 或 12.0（RTX 5090），请改选轻量或完整质量。')
    return verify_sprint_binary(root)


def verify_sprint_binary(root):
    # Package staging validates the full fatbinary, not a fabricated local GPU.
    path = Path(root) / SPRINT_ENGINE
    if (not path.is_file() or path.resolve() != path.absolute()
            or not 0 < path.stat().st_size <= 128 * 1024**2
            or hashlib.sha256(path.read_bytes()).hexdigest() != SPRINT_SHA256):
        raise RuntimeError('本地加速引擎（质量优先）缺失或校验失败，请改选完整质量。')
    return path


def check_saved_speed(portable, cfg):
    speed = saved_speed(cfg.get('args', []))
    if retired_speed(cfg.get('args', [])):
        raise RuntimeError('旧档位已移除，请重新保存模型设置。')
    if profile_conflict(cfg.get('args', []), speed):
        raise RuntimeError('专家配置与推理档位不一致，请重新保存模型设置。')
    if speed in REDUCED_MODES:
        check_turbo_profile(portable.ROOT)
    if speed in REDUCED_MODES and not valid_reduced_mode(cfg, speed, portable.ROOT):
        raise RuntimeError('所选档位与引擎或专家数不一致，请重新保存。')
    if speed in LOCAL_MODES:
        check_quality_profile(portable.ROOT)
    if speed == 'smart':
        if not smart.valid_config(cfg, portable.ROOT):
            raise RuntimeError('智能加速仅适用于 1214 原模型、6 专家、单卡单会话，请重新保存设置。')
        check_smart_engine(portable.ROOT, check_hardware(portable, cfg), cfg.get('env'))
    elif Path(cfg.get('exe') or '').parent.name.lower() == smart.FOLDER:
        raise RuntimeError('智能加速组件与当前档位不匹配，请重新保存。')
    elif speed == 'quality':
        if not valid_local_args(cfg['args'], speed):
            raise RuntimeError('加速参数与所选档位不一致，请重新保存。')
        engine = check_sprint_engine(portable.ROOT, check_hardware(portable, cfg))
        if Path(cfg.get('exe') or '') != engine:
            raise RuntimeError('本地加速引擎与配置不一致，请重新保存。')


def turbo_capable(model):
    return (model.get('ds_release') == '1214' and model.get('dspark_available') is True
            and model.get('model_name') == 'deepseek-v4.1-flash-1214-openuncensored')


def smart_capable(model):
    return turbo_capable(model) and model.get('smart_layout') is True


def check_smart_launch(root, exe, args, env):
    if (not env or env.get('T8_DS1214_BOUND_STORE') != '1' or not root
            or Path(exe) != Path(root) / smart.ENGINE):
        raise RuntimeError('智能加速仅支持整合包内已验证的独立引擎。')
    opts = smart.options(args)
    smart.check_env(env)
    smart.verify_pair(root)
    check_quality_profile(root)
    # The portable may have built a local view of a relocated index. Recheck
    # its small geometry file, not hundreds of GB of weights, on every reload.
    if not smart.compatible_layout(_read_geometry(Path(opts['--pack']))):
        raise RuntimeError('智能加速只接受当前 1214 模型和配套 DSpark 结构。')
    return smart.isolated_env(env, root, opts['--pack'])


def check_turbo_profile(root):
    path = Path(root) / TURBO_PROFILE
    if (not path.is_file() or path.stat().st_size != 40 * 384 * 4
            or hashlib.sha256(path.read_bytes()).hexdigest() != TURBO_SHA256):
        raise RuntimeError('轻量和均衡档路由统计文件缺失或损坏，请校验整合包，或选择完整质量。')


def _option(args, name):
    for i in range(len(args)-1, -1, -1):
        if args[i].startswith(name + '='):
            return args[i].partition('=')[2]
        if args[i] == name and i+1 < len(args):
            return args[i+1]
    return None


def vision_enabled(args):
    # Match the launcher's last-value rule for both --vision=on and --vision on.
    return _option(args, '--vision') == 'on'


def retired_speed(args):
    # Inspect every occurrence, not just the last. Old profiles may use --experts=2.
    for i, arg in enumerate(args):
        key, sep, value = arg.partition('=')
        if key == '--t8-sprint':
            return True
        if key == '--experts':
            if not sep and i+1 < len(args):
                value = args[i+1]
            try:
                if int(value) == 2:
                    return True
            except ValueError:
                pass
    return False


def upgrade_retired(cfg, root):
    # Replace retired settings only; never change the selected pack, tokenizer or API.
    if cfg.get('arch') != 'deepseek41' or not retired_speed(cfg.get('args', [])):
        return cfg
    args = [a for a in cfg['args'] if a.partition('=')[0] not in ('--t8-sprint', '--t8-quality', smart.FLAG)]
    _speed_profile(args, 'full', root)
    args = set_option(set_option(args, '--experts', 6), '--dspark', 'none')
    engine = Path(root)/'engine-dsv41/strata-dsv41.exe'
    if not engine.is_file():
        raise RuntimeError('缺少 DeepSeek 标准引擎，请检查本地文件。')
    return dict(cfg, args=args, exe=str(engine), lib_dirs=[str(engine.parent)])


def profile_conflict(args, speed):
    """A later override must not make bundled T8 profile flags look like stock mode."""
    if any(arg.partition('=')[0] == smart.FLAG for arg in args) and speed != 'smart':
        return True
    if speed in PROFILE_MODES:
        return False  # These modes already validate every required flag and its count.
    for i, arg in enumerate(args):
        key, sep, value = arg.partition('=')
        if key == '--t8-quality':
            return True
        if key == '--expert-profile':
            if not sep and i + 1 < len(args):
                value = args[i + 1]
            if value in (TURBO_PROFILE, QUALITY_PROFILE):
                return True
    return False


def saved_speed(args):
    if retired_speed(args):
        return 'full'
    if smart.FLAG in args:
        return 'smart'
    if '--t8-quality' in args:
        return 'quality'
    if _option(args, '--dspark') == 'on':
        if _option(args, '--expert-profile') == TURBO_PROFILE:
            experts = _option(args, '--experts')
            if experts == '4':
                return 'balance4'
            if experts == '3':
                return 'light3'
        return 'dspark'
    return 'faster' if _option(args, '--experts') == '5' else 'full'


def _speed_profile(args, speed, root):
    # Only undo our own pair. Never replace a hand-picked expert profile, write
    # to the seed, or leave readonly enabled on the user's normal profile.
    for i in range(len(args)-1, -1, -1):
        if args[i] == '--expert-profile' and i+1 < len(args) and args[i+1] in (TURBO_PROFILE, QUALITY_PROFILE):
            del args[i:i+2]
        elif args[i] in ('--expert-profile=' + TURBO_PROFILE, '--expert-profile=' + QUALITY_PROFILE):
            del args[i]
        else:
            continue
        if args[i:i+1] == ['--profile-readonly']:
            del args[i]
    if speed in PROFILE_MODES:
        if speed in LOCAL_MODES:
            check_quality_profile(root)
        else:
            check_turbo_profile(root)
        if _option(args, '--expert-profile') is not None:
            raise RuntimeError('已配置自定义专家统计文件。请保留原模式或移除自定义 --expert-profile 后再启用内置加速档。')
        args.extend(['--expert-profile', QUALITY_PROFILE if speed in LOCAL_MODES else TURBO_PROFILE])
        if '--profile-readonly' not in args:
            args.append('--profile-readonly')


def profile_name(directory, release, model_name):
    key = os.path.normcase(str(Path(directory).resolve()))
    if release == '1214':
        key += ':' + model_name
    identity = hashlib.sha256(key.encode('utf-8')).hexdigest()[:12]
    return f'strata-deepseek41-{identity}.json'


def build_config(portable, directory, context=None, backend=None, vision=None, port=None, native_video=None, speed=None):
    """Build a validated profile without changing the web installation's files."""
    directory = selected_root(directory)
    model = inspect_pack(directory)
    if backend not in (None, 'auto', 'cuda'):
        raise RuntimeError('DeepSeek currently requires the NVIDIA CUDA engine in this portable edition')
    if vision not in (None, 'no', 'auto', 'gpu', 'cpu'):
        raise RuntimeError('Invalid DeepSeek vision setting')
    if native_video:
        raise RuntimeError('DeepSeek supports timestamped frames with GPU vision, not Qwen native temporal encoding')
    if vision not in (None, 'no', 'auto') and not model['vision_available']:
        raise RuntimeError('This DeepSeek pack is text-only; select Qwen for images and video')
    if vision == 'cpu':
        raise RuntimeError('DeepSeek pictures use its own CUDA vision tower; CPU vision is available for Qwen')
    if speed is not None and (not isinstance(speed,str) or speed not in SPEEDS):
        raise RuntimeError('Invalid DeepSeek speed: choose full, faster, dspark, balance4, light3, quality or smart')
    if speed in ('dspark', *PROFILE_MODES) and not model.get('dspark_available'):
        raise RuntimeError('DSpark requires a matching prepared drafter for this model')
    if speed in PROFILE_MODES and not turbo_capable(model):
        raise RuntimeError('加速档仅适用于带 DSpark 的 OpenUncensored 1214。')
    cfg_path = portable.ROOT / profile_name(directory, model.get('ds_release'), model.get('model_name'))
    if cfg_path.is_symlink():
        raise RuntimeError('Linked DeepSeek configuration is not supported')
    engine = portable.ROOT/'engine-dsv41/strata-dsv41.exe'
    if not engine.is_file():
        raise RuntimeError('The DeepSeek engine is missing; install the complete portable environment')
    cfg = portable.read_config(cfg_path) if cfg_path.exists() else {}
    card = check_hardware(portable, cfg)
    lib_dir = engine.parent
    args = list(cfg.get('args', []))
    limit = model.get('context_limit', MAX_CONTEXT)
    if context is None:
        context = min(DEFAULT_CONTEXT, limit)
        for i, arg in enumerate(args):
            if arg == '--max-context':
                try:
                    context = int(args[i+1])
                except (ValueError, IndexError) as error:
                    raise RuntimeError('Invalid saved DeepSeek context; set --context explicitly') from error
            elif arg.startswith('--max-context='):
                try:
                    context = int(arg.partition('=')[2])
                except ValueError as error:
                    raise RuntimeError('Invalid saved DeepSeek context; set --context explicitly') from error
    if type(context) is not int or not 512 <= context <= limit:
        raise RuntimeError(f'DeepSeek context must be between 512 and {limit}')
    def option(flag, value, only_missing=False):
        nonlocal args
        if only_missing and any(a==flag or a.startswith(flag+'=') for a in args):
            return
        args = set_option(args, flag, value)
    pack = model['pack_dir']
    if model.get('index_key'):
        cache = _cache(portable.ROOT)
        if inspect_pack(directory,cache=cache) != model:
            raise RuntimeError('模型文件已变化，请重新选择。')
        pack = str(cache/model['index_key'])
    option('--pack', pack); option('--max-context', context)
    for flag,value in (('--eos',1),('--experts',6),('--dspark','none')):
        option(flag,value,only_missing=True)
    # Older packs remain text-only. A tower is enabled only by an explicit choice.
    if speed is None and retired_speed(args):
        speed = 'full'
    previous_speed = saved_speed(args)
    if vision is None and model['vision_available'] and vision_enabled(args):
        vision = 'gpu'
    option('--vision','on' if vision == 'gpu' and model['vision_available'] else 'off')
    if vision == 'gpu' and model['vision_available']:
        option('--reserve-mib',900,only_missing=True)
    if speed is None and previous_speed == 'dspark' and not model.get('dspark_available'):
        speed = 'full'
    if speed is None and previous_speed in PROFILE_MODES:
        speed = previous_speed if turbo_capable(model) else 'full'
    if speed == 'balance4' and vision == 'gpu':
        raise RuntimeError('均衡档仅支持文本。图片与视频请选择轻量或完整质量。')
    if speed is not None:
        args = [x for x in args if x.partition('=')[0] not in ('--t8-sprint', '--t8-quality', smart.FLAG)]
        if speed in LOCAL_MODES:
            if vision == 'gpu':
                raise RuntimeError('本地加速档仅支持文本，请关闭视觉或选择轻量。')
            if (_option(args, '--parallel') not in (None, '1') or ',' in (_option(args, '--gpus') or '')):
                raise RuntimeError('本地加速档仅支持单卡、单会话。')
            if speed == 'smart':
                if not smart_capable(model):
                    raise RuntimeError('智能加速只支持带匹配 DSpark 的 OpenUncensored 1214，请选择完整质量。')
                engine = check_smart_engine(portable.ROOT, card, cfg.get('env'))
                lib_dir = engine.parent
            else:
                engine = check_sprint_engine(portable.ROOT, card)
            args.append('--t8-' + speed)
        _speed_profile(args, speed, portable.ROOT)
        experts, drafter = SPEEDS[speed]
        option('--experts', experts)
        option('--dspark', drafter)
    if not model.get('dspark_available'):
        option('--dspark','none')
    cfg.update(exe=str(engine),args=args,cwd=str(portable.ROOT),tokenizer=str(Path(model['pack_dir'])/'tokenizer'),
               arch='deepseek41',backend='cuda',model_name=model['model_name'],lib_dirs=[str(lib_dir)])
    if model.get('ds_release') == '1214':
        cfg['deepseek_release'] = '1214'
    else:
        cfg.pop('deepseek_release', None)
    # Set only a missing API default. Explicit per-request effort always wins.
    if cfg.pop('t8_quality_default_effort', False) and cfg.get('reasoning_effort') == 'high':
        cfg.pop('reasoning_effort')
    if speed == 'quality' and 'reasoning_effort' not in cfg:
        cfg.update(reasoning_effort='high', t8_quality_default_effort=True)
    if speed == 'smart':
        smart.options(args)
        if not smart.valid_config(cfg, portable.ROOT):
            raise RuntimeError('智能加速需要 1214 纯文本、单卡和单会话配置。')
    cfg.setdefault('engine_ready_s',3600)
    cfg.setdefault('fit_max_tokens',False)
    cfg['port'] = port if port is not None else cfg.get('port',8080)
    cfg.pop('vision',None)
    return cfg_path, portable.validate_config(cfg, require_args=True)


def configure(portable, directory, context=None, backend=None, vision=None, port=None, native_video=None, speed=None):
    directory = selected_root(directory)
    cfg_path, cfg = build_config(portable, directory, context, backend, vision, port, native_video, speed)
    state = portable.read_state()
    previous = {p:p.read_bytes() if p.exists() else None for p in (cfg_path, portable.STATE)}
    try:
        portable.save_json(cfg_path,cfg)
        state.update(portable_data_dir=str(Path(directory).resolve()),portable_config=cfg_path.name,
                     portable_fingerprint=portable.fingerprint(directory))
        portable.save_json(portable.STATE,state)
    except BaseException:
        for path, content in previous.items():
            if content is None: path.unlink(missing_ok=True)
            else: portable.atomic_bytes(path,content)
        raise
    return 0,cfg_path
