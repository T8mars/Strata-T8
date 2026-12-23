"""Optional T8 Smart backend for the original OpenUncensored 1214 pack.

Only the process boundary translates the T8 marker. The saved profile keeps the
intent (including across unload/reload); no upstream downloader or model catalog.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re

MODEL = 'deepseek-v4.1-flash-1214-openuncensored'
VERSION = '0.1.91'
FOLDER = 'engine-dsv41-smart'
ENGINE = FOLDER + '/strata-dsv41.exe'
STABLE = 'engine-dsv41/strata-dsv41.exe'
STABLE_SHA256 = '0bfe5db49424d345e6ff56d0f2e96b12c0db0cabe5312d6d33ed9b1f75cf7d06'
PROFILE = 'data/deepseek1214-ou-quality.profile'
FLAG = '--t8-smart'
PREFIX_MIN = 32    # opt-in: shorter system prompts and user-turn checkpoints, RAM only
# Official Niko1221/Strata v0.2.39 Windows dsv41 CUDA 13 archive, also used by 0.2.40.
ASSET = 'strata-dsv41-0.1.91-windows-x86_64-cuda-cuda13.tar.gz'
ARCHIVE_SHA256 = 'aefc7445dee9afbdc5e1db84eec043f48b87499ffa17ed86e309c2aee3186ef8'
FILES = {
    'BUILD.json': (402, '65c6491185fe6bc6c7449e46cc4b57cf99a50319149272c102f32ad041bc048e'),
    'cublas64_13.dll': (51776624, 'b5846446f2a151ca24b74b8113d4ca32c52105ad89d4c2f1bc56a4ccffa9ea61'),
    'cublasLt64_13.dll': (478140016, '680561bdc5d8a8c921e9ae974e6b60a6608c9d9fca8c0fd125e9da08c5c33ff1'),
    'engine-component.json': (2434, 'f635c9982c81d4d8e1827a89826cf51c6bda0831c40a3cd0be92531cf85b4f08'),
    'MSVCP140.dll': (557728, '0f885b509a685d2bbfa652fed26b5fb31d88fbdab0a978c641d1c7b8aa460aa9'),
    'strata-dsv41.exe': (169579008, 'fda305ce78c9fcc93de777bad0995240b313dad0616b71d01473c8dbca11588c'),
    'VCRUNTIME140.dll': (124544, 'd5e4d9a3e835fa679450145d6a7d94e36573a509317111904d9b3712c30d9066'),
    'VCRUNTIME140_1.dll': (49792, '1f2d41c4aa5db0bc33ebf7b66d72943a817d7ce6cbe880502a9403823633093f'),
    'licenses/LICENSE-strata.txt': (1093, '949b9b0aada7476006469e58ee4ffb0e0f68c2d9137e90a356757b61a09d37f0'),
    'licenses/microsoft-vc-runtime.txt': (1270, 'e02e451759799a067911e6212514f734ed00f4a9b42d6808614f6b836b732725'),
    'licenses/NOTICE-dsv41.txt': (1058, 'be1f64d5551f96c60e443c078ccad65ba70d0504064a9557a6a59cca0ef9a337'),
    'licenses/nvidia-cuda-runtime.txt': (137241, '119821dbcfec261b8874373d9110615e93c0409aab5526fecdda0b0078289d9e'),
    'licenses/strata-static-components.txt': (4867, 'f97bbda06aaa8aac6160b93afbbf02f92b7982e02f837d5dcea71d8481e88107'),
}


@lru_cache(maxsize=64)
def _digest(path, identity):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _verify_file(path, expected, size=None):
    if path.resolve() != path.absolute() or not path.is_file():
        raise RuntimeError('DS 引擎文件缺失或路径异常：' + path.name)
    st = path.stat()
    if ((size is not None and st.st_size != size)
            or _digest(path, (st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size)) != expected):
        raise RuntimeError('DS 引擎校验失败：' + path.name)


def verify_engine(root):
    directory = Path(root) / FOLDER
    if not directory.is_dir() or directory.resolve() != directory.absolute():
        raise RuntimeError('缺少 T8 智能加速组件 0.1.91，请改用完整质量。')
    for subdir in (directory, directory / 'licenses'):
        if not subdir.is_dir() or subdir.resolve() != subdir.absolute():
            raise RuntimeError('智能加速组件目录不完整。')
        for path in subdir.iterdir():
            if path != directory / 'licenses' and path.relative_to(directory).as_posix() not in FILES:
                raise RuntimeError('智能加速目录包含额外文件：' + path.name)
    for member, (size, sha) in FILES.items():
        _verify_file(directory / member, sha, size)
    return Path(root) / ENGINE


def verify_pair(root):
    engine = verify_engine(root)
    # Fail before a switch, rather than discovering a broken fallback after
    # the user has already stopped their current service.
    _verify_file(Path(root) / STABLE, STABLE_SHA256)
    return engine


def audit_package(listed, version):
    prefix = FOLDER + '/'
    members = {p: (v.get('size'), v.get('sha256')) for p, v in listed.items()
               if p.casefold().startswith(prefix)}
    if version is None and not members:
        return
    if version != VERSION or members != {prefix + k: v for k, v in FILES.items()}:
        raise ValueError('Missing or unpinned T8 Smart component')
    if listed.get(STABLE, {}).get('sha256') != STABLE_SHA256:
        raise ValueError('Smart requires the pinned Full fallback engine')


def compatible_layout(geometry):
    # 3 draft layers have their own small experts; they never replace the six
    # routed by the main model. Required for the placement diagnostic below.
    expected = {'num_hidden_layers': '40', 'n_routed_experts': '384', 'num_experts_per_tok': '6',
                'dspark_block_size': '5', 'dspark_n_routed_experts': '128',
                'dspark_num_experts_per_tok': '3', 'dspark_target_layer_ids': '37,38,39'}
    return all(geometry.get(k) == v for k, v in expected.items())


def check_platform(card, arch):
    # CUDA 13: native SMs shipped in this exact pinned component.
    if arch not in (75, 80, 86, 89, 90, 120) or float(card.get('vram_gb', 0)) < 11.5:
        raise RuntimeError('智能加速需要受支持的 NVIDIA CUDA 13 显卡和至少 12 GB 显存。')
    driver = re.match(r'(\d+)\.(\d+)', str(card.get('driver') or card.get('driver_version') or ''))
    if driver and tuple(map(int, driver.groups())) < (580, 65):
        raise RuntimeError('智能加速需 NVIDIA 580.65 或更新驱动。')


# The child must not inherit a timing shortcut, an approximate expert selector,
# an unreviewed prompt skip or a different CUDA memory / kernel experiment.
_BLOCK = {'DS4_TOPK', 'DS4_LANE_SKIP', 'DS4_SKIP_CPU', 'DS4_YOCO_KEEP', 'DS4_YOCO',
          'STRATA_DS4_DISK_SKIP_W', 'STRATA_DS4_RAM_SKIP_W', 'STRATA_DS4_PROMPT_SKIP',
          'MAYA_DS4_PROMPT_SKIP', 'DS4_DEFAULTS', 'DS4_NO_DSPARK_BACKOFF'}


def _cache_size(value):
    # The C++ loader uses atof(): e.g. "0" turns the store off, "1_0" is
    # parsed differently in Python and C. Only accept positive decimal GB.
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,6})?', value) or float(value) < 1:
        raise RuntimeError('智能加速需要至少 1 GB 的有效专家缓存大小，或使用自动预算。')


def check_env(env):
    for key in env:
        if key.upper() == 'DS4_STORE_GB':
            _cache_size(env[key])
        if key.upper() in _BLOCK:
            raise RuntimeError('智能加速不允许覆盖完整计算或自动退避：' + key)


_VALUES = {'--pack', '--experts', '--dspark', '--vision', '--max-context', '--eos',
           '--expert-profile', '--gpu', '--gpus', '--parallel', '--reserve-mib',
           '--ssd-cache', '--ssd-policy', '--cpu-threads', '--prefill-chunk'}
_SWITCHES = {FLAG, '--profile-readonly', '--verbose'}


def options(args):
    """Strict grammar; never forward a stray T8, Qwen or Control flag to DS."""
    tokens = iter(args)
    result = {}
    for token in tokens:
        key, sep, value = token.partition('=')
        if key not in _VALUES and key not in _SWITCHES:
            raise RuntimeError('智能加速不支持启动参数：' + key)
        if key == '--gpu':
            key = '--gpus'
        if key in result:
            raise RuntimeError('智能加速启动参数重复：' + key)
        if key in _SWITCHES:
            if sep:
                raise RuntimeError('开关不能带值：' + key)
            result[key] = None
        else:
            if not sep:
                value = next(tokens, '')
            if not value or value.startswith('--'):
                raise RuntimeError('智能加速启动参数缺少值：' + key)
            result[key] = value
    exact = {'--experts': '6', '--dspark': 'on', '--vision': 'off', '--expert-profile': PROFILE}
    if (not {FLAG, '--profile-readonly', '--pack', '--max-context'} <= result.keys()
            or any(result.get(k) != v for k, v in exact.items())
            or result.get('--ssd-policy', 'lru') != 'lru' or result.get('--parallel', '1') != '1'
            or result.get('--eos', '1') != '1'):
        raise RuntimeError('智能加速仅限 1214 纯文本、单会话、6 专家、只读质量热度表和 DSpark。')
    if '--ssd-cache' in result:
        _cache_size(result['--ssd-cache'])
    for key, low, high in (('--gpus', 0, 255), ('--max-context', 512, 131072),
                           ('--reserve-mib', 0, 1048576), ('--prefill-chunk', 1, 131072),
                           ('--cpu-threads', 1, 1024)):
        if key in result:
            raw = result[key]
            if not re.fullmatch(r'[0-9]{1,8}', raw) or not low <= int(raw) <= high:
                raise RuntimeError('智能加速需要单卡和有效参数：' + key)
    return result


def valid_config(cfg, root):
    try:
        options(cfg['args'])
        return (bool(root) and not any(cfg.get(key) for key in
                                      ('user_args', 'split_fallback', 'replicas', 'layer_split_override'))
                and cfg.get('effort_position', 'start') == 'start'
                and cfg.get('arch') == 'deepseek41' and cfg.get('deepseek_release') == '1214'
                and cfg.get('model_name') == MODEL and cfg.get('parallel', 1) in (None, 1)
                and Path(cfg.get('cwd') or '') == Path(root)
                and Path(cfg.get('exe') or '') == Path(root) / ENGINE
                and cfg.get('lib_dirs') == [str(Path(root) / FOLDER)])
    except (AttributeError, KeyError, TypeError, ValueError, RuntimeError):
        return False


def translate(args, env):
    """Produce a fresh argv / environment for a single actual load, never persist them."""
    opts = options(args)
    check_env(env)
    opts.pop(FLAG)
    # Separate sources: DSpark while loaded, native suffix only in the low-memory path.
    opts['--suffix-lookahead'] = 'off'
    # GPU reserve from a previous vision profile can be too small for validation.
    opts['--reserve-mib'] = str(max(1250, int(opts.get('--reserve-mib', '0'))))
    opts['--ssd-policy'] = 'lru'
    if (os.cpu_count() or 0) >= 24:
        opts.setdefault('--cpu-threads', '16')
    child = _child_env(env)
    # Emit one effective cache budget so the status matches the engine.
    if 'DS4_STORE_GB' in child:
        opts['--ssd-cache'] = child.pop('DS4_STORE_GB')
    argv = [item for key, value in opts.items() for item in (key, value) if item is not None]
    if child.get('STRATA_DS4_REUSE') == '0':
        child['STRATA_DS4_PREFIX_KEEP'] = '0'
    child.setdefault('STRATA_DS4_PREFIX_MIN', str(PREFIX_MIN))
    return argv, child


def _child_env(env):
    check_env(env)
    child = dict(env)
    # Keep this pack's normal buffered overlapped I/O. Direct I/O regressed
    # MXFP8 dual-offset reads. Neither value should leak to another engine.
    for key in list(child):
        name = key.upper()
        if ((name.startswith('DS4_') and name != 'DS4_STORE_GB')
                or (name.startswith(('STRATA_DS4_', 'MAYA_DS4_'))
                    and name not in ('STRATA_DS4_SLOT_KEEP', 'STRATA_DS4_SLOT_GB', 'STRATA_DS4_SLOT_DIR',
                                     'STRATA_DS4_SLOT_MIN', 'STRATA_DS4_SLOT_CAP', 'STRATA_DS4_REUSE',
                                     'STRATA_DS4_RESTORE_POINTS', 'STRATA_DS4_PREFIX_KEEP',
                                     'STRATA_DS4_PREFIX_MIN', 'STRATA_DS4_PREFIX_GB'))):
            child.pop(key)
    child['DS4_EG_DIRECT'] = '0'
    return child


def isolated_env(env, root, pack_path, stable=False):
    # The engine otherwise writes slots next to the user's weights or reuses
    # snapshots created by an incompatible binary. Separate even on fallback.
    tag = hashlib.sha256(os.path.normcase(str(Path(pack_path).resolve())).encode()).hexdigest()[:16]
    path = Path(root) / (STABLE if stable else ENGINE)
    slots = Path(root) / '.strata-t8-cache' / ('ds4-full' if stable else 'ds4-smart-' + VERSION) / tag
    if slots.resolve() != slots.absolute():
        raise RuntimeError('模型运行缓存目录不允许使用链接。')
    others = {str((Path(root) / rel).parent).casefold() for rel in (ENGINE, STABLE)}
    dirs = [p for p in env.get('PATH', '').split(os.pathsep) if p and p.casefold() not in others]
    return dict(env, STRATA_DS4_SLOT_DIR=str(slots),
                PATH=os.pathsep.join([str(path.parent), *dirs]))


def local_log(root):
    """The GUI normally omits the engine log; keep placement diagnostics local."""
    path = Path(root) / '.strata-t8-cache' / 'ds4-smart' / 'engine.log'
    if path.resolve() != path.absolute() or path.is_symlink():
        raise RuntimeError('引擎日志目录不允许使用链接。')
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        st = path.stat()
        if not path.is_file() or st.st_nlink > 1:
            raise RuntimeError('引擎日志文件无效。')
        if st.st_size > 4 * 1024**2:
            previous = path.with_suffix('.log.1')
            if previous.resolve() != previous.absolute() or previous.is_symlink():
                raise RuntimeError('引擎历史日志路径无效。')
            path.replace(previous)
    return str(path)


def stable_start(root, args, env):
    """A single Full retry, only if no READY or token was emitted. Never load two engines."""
    path = Path(root) / STABLE
    _verify_file(path, STABLE_SHA256)
    opts = options(args)
    opts.pop(FLAG)
    opts['--dspark'] = 'none'
    child = isolated_env(_child_env(env), root, opts['--pack'], stable=True)
    argv = [item for key, value in opts.items() for item in (key, value) if item is not None]
    return str(path), argv, child


class Request:
    """One routing and accounting decision across API-internal continuations."""

    def __init__(self, thinking):
        self.thinking = thinking
        self.session = self.choice = self.first_body_s = None

    def select(self, session, max_new, greedy):
        # If a restarted backend is used, never carry its predecessor's choice.
        if self.session is not session:
            self.choice = session.choose(max_new, self.thinking, greedy=greedy)
            self.session = session
        return self.choice

    def settle(self, engine, stats, finish, *, first=None, elapsed=None):
        if self.session is not None and self.session is engine.t8_smart and stats:
            self.session.finish(self.choice, dict(stats, finish=finish))
            # Same monotonic clock and queue boundary for all three times.
            # Retain no prompt, generated text, reasoning or token IDs.
            self.session.state.update(last_request={
                'category': self.choice[2], 'finish': finish, 'first_token_s': first,
                'first_body_s': self.first_body_s, 'elapsed_s': elapsed})
            engine.info['t8_smart'] = self.session.state


class Session:
    """Single-stream request policy. No changes to tokens, sampling or reasoning.

    The upstream engine already compares rolling draft/verify and plain costs on
    small GPUs. We also isolate short requests and back off between requests when
    a saturated drafter keeps getting rejected. Only DONE is evidence of use.
    """
    def __init__(self):
        self.loaded = None
        self.cooldown = {}
        self.state = {'mode': 'smart', 'version': VERSION, 'experts': 6, 'draft_loaded': None,
                      'route': 'waiting', 'reason': 'not_loaded', 'offered': 0, 'accepted': 0}

    def plan(self, argv, free_mib):
        # Conservative MXFP4 guard, not a general VRAM estimator. The extra
        # drafter weights cost ~1.25 GB on this pack. Keep the six main routes.
        reserve = int(argv[argv.index('--reserve-mib') + 1])
        direct = free_mib is None or free_mib < 10750 + reserve
        self.state = dict(self.state, free_mib_before=free_mib, direct_for_memory=direct)
        if not direct:
            return argv
        actual = list(argv)
        actual[actual.index('--dspark') + 1] = 'none'
        if free_mib is not None and '--suffix-lookahead' in actual:
            # Automatic is important: the pinned engine allocates verification
            # buffers without DSpark only on its own tight-VRAM profile.
            i = actual.index('--suffix-lookahead')
            del actual[i:i + 2]
        message = 'free VRAM unknown' if free_mib is None else f'{free_mib} MiB free'
        print(f'[strata] T8 Smart: {message}; loading 6 experts without DSpark', flush=True)
        return actual

    def prefill(self, argv, env, gpu):
        """An independent prompt buffer only on the tested 16 GB configuration."""
        free = self.state.get('free_mib_before')
        if (free is None or self.state.get('direct_for_memory') or '--prefill-chunk' in argv
                or free < 13000 + int(argv[argv.index('--reserve-mib') + 1])
                or int(argv[argv.index('--max-context') + 1]) > 32768):
            return argv, env
        try:
            from serve.telemetry import gpu_reader
            reader = gpu_reader(gpu)
            if not reader.ok() or reader.name() != 'NVIDIA GeForce RTX 4060 Ti':
                return argv, env
            total = (reader.read().get('mem_total') or 0) >> 20
            if not 15360 <= total <= 16384:
                return argv, env
        except Exception:  # telemetry is optional; stay on the native planner
            return argv, env
        # With one hot slot per trunk layer, the default borrow strategy
        # cannot lend any slots and steps down to 16-token windows. Allocate
        # bounded scratch before placing hot experts; do not shrink reserve.
        self.state = dict(self.state, prefill_chunk=1536)
        return [*argv, '--prefill-chunk', '1536'], dict(env, DS4_BORROW='0')

    def ready(self, log, argv, info):
        counts = re.findall(r'(?m)^(?:ds4: )?experts per word:\s*(\d+)\b', log)
        if not counts or set(counts) != {'6'}:
            raise RuntimeError('无法确认当前引擎按 6 专家运行，已取消本次加载。请检查引擎日志。')
        placement = re.search(r'CUDA\d+ layers .*?\((\d+) of (\d+) in VRAM\)', log)
        if placement:
            # The pinned INFO implementation subtracts both CPU tiers from
            # main-only capacity. Use the actual single-card placement instead.
            info['expert_slots'] = int(placement[1])
            self.loaded = int(placement[2]) == 40 * 384 + 3 * 128
        if self.state.get('direct_for_memory') or 'DSpark not loaded' in log:
            self.loaded = False
        cache = argv[argv.index('--ssd-cache') + 1] if '--ssd-cache' in argv else None
        suffix = bool(self.state.get('direct_for_memory') and self.state.get('free_mib_before') is not None
                      and '--suffix-lookahead' not in argv
                      and re.search(r'(?m)^ds4: tight-VRAM profile: .*\bsuffix=1\b', log))
        self.state = dict(self.state, draft_loaded=self.loaded, route='ready', reason='ready',
                          expert_cache_gb=cache, verified_experts=True, suffix_ready=suffix)

    def fallback(self):
        self.loaded = False
        self.state = dict(self.state, version='0.1.59', draft_loaded=False,
                          route='full', reason='startup_failed', fallback=True,
                          suffix_ready=False, prefill_chunk=None)

    def restore_marks(self, pts, pref, shared=True):
        # DS4 treats pin=N as a shared checkpoint only from N=256 on.
        # pref is already resolved against the actual token IDs by the server.
        # Never send prompt data or force a disk-slot save for short prefixes.
        if not shared:
            return
        pinned = pref.get('tokens') if isinstance(pref, dict) else None
        if isinstance(pinned, int) and PREFIX_MIN <= pinned < 256:
            pts['shared'] = pinned

    def choose(self, max_new, thinking=None, *, greedy=True):
        key = 'thinking' if thinking else 'chat'
        if self.state.get('fallback'):
            return False, 'startup_failed', key
        suffix = self.state.get('suffix_ready') and greedy
        if self.state.get('direct_for_memory') and not suffix:
            return False, 'vram', key
        if self.loaded is False and not suffix:
            return False, 'draft_unavailable', key
        if greedy and 0 < max_new <= 64:
            return False, 'short', key
        if self.cooldown.get(key, 0):
            self.cooldown[key] -= 1
            return False, 'backoff', key
        return True, 'suffix' if suffix else 'verified', key

    def finish(self, decision, stats):
        requested, reason, key = decision
        offered = stats.get('drafts_offered') or 0
        accepted = stats.get('drafts_accepted') or 0
        if offered and reason != 'suffix':
            self.loaded = True
        if requested and not offered:
            reason = 'engine_direct'
        if requested and offered >= 16 and accepted * 4 < offered and stats.get('finish') in ('stop', 'length'):
            self.cooldown[key] = 2
        self.state = dict(self.state, draft_loaded=self.loaded, route='verified' if offered else 'full',
                          reason=reason, offered=offered, accepted=accepted,
                          reused=max(0, stats.get('reused') or 0),
                          backoff_next=self.cooldown.get(key, 0))
