"""Use only a local, pinned SQV1 engine pair; never replace a signed stock component."""
import hashlib
import json
from pathlib import Path
import shutil

MODEL = 'qwen4-35b-a3b-openuncensored-q4_k_m'
ATOMIC_MODEL = 'qwen4-35b-a3b-atomicchat-ad-q4_k_m'
NATIVE_MODELS = (MODEL, ATOMIC_MODEL)
PROTOCOL = 'qwen4-sqv1'
RUNTIME_DIR = Path('runtime/qwen4-temporal-v2')
PIN = Path('data/portable-qwen4-temporal.json')
# One reviewed fatbinary for these exact SMs; the companion reader is CPU-only.
NATIVE_ARCHS = ('sm_86', 'sm_89', 'sm_120')
PACKAGE_TARGET = {'arch': NATIVE_ARCHS[0], 'backend': 'cuda', 'variant': 'cuda13'}


def files(root, *, arch, backend, variant):
    root = Path(root).resolve()
    pin = root / PIN
    if pin.resolve() != pin or not pin.is_file():
        raise ValueError('Qwen4 native video runtime is not installed; sampled frames are a separate mode.')
    data = json.loads(pin.read_bytes())
    if (not isinstance(data, dict) or data.get('protocol') != PROTOCOL or data.get('geometry') != 'q4_lite'
            or data.get('vision_backend') != 'cpu' or data.get('variant') != 'cuda13'
            or data.get('archs') != list(NATIVE_ARCHS)):
        raise ValueError('SQV1 组件清单不匹配，请同时更新引擎和校验文件。')
    if backend != 'cuda' or variant != 'cuda13' or arch not in NATIVE_ARCHS:
        raise ValueError(f'Qwen4 native video runtime does not match this GPU/driver ({arch}, {variant}); '
                         'SQV1 需要兼容 CUDA 13 的驱动和 sm_86（RTX 30）、sm_89（RTX 40）或 sm_120（RTX 50）。不会自动切换为抽帧。')
    folder = root / RUNTIME_DIR
    found = []
    for name in ('strata.exe','strata-vision.exe'):
        p = folder/name
        if p.resolve() != p or not p.is_file():
            raise ValueError('Missing Qwen4 native runtime file: '+name)
        size, sha = data['files'][name]['size'], data['files'][name]['sha256']
        if p.stat().st_size != size:
            raise ValueError('Qwen4 native runtime size mismatch: '+name)
        with p.open('rb') as fd:
            if hashlib.file_digest(fd,'sha256').hexdigest() != sha:
                raise ValueError('Qwen4 native runtime SHA256 mismatch: '+name)
        found.append(p)
    return tuple(found)


def stage_for_package(source, target):
    """Copy the exact reviewed executables, not other contents of the build folder."""
    source, target = Path(source).resolve(), Path(target).resolve()
    if source == target or (target/RUNTIME_DIR).exists() or (target/RUNTIME_DIR).is_symlink():
        raise ValueError('Qwen4 native package staging requires a fresh runtime directory')
    verified = files(source, **PACKAGE_TARGET)
    expected_pin = (source/PIN).read_bytes()
    # The normal builder has already copied the tracked pin. An isolated staging
    # check can reuse this helper without constructing a full distribution.
    staged_pin = target/PIN
    if staged_pin.exists():
        if staged_pin.resolve() != staged_pin or staged_pin.read_bytes() != expected_pin:
            raise ValueError('Qwen4 native runtime pin differs in staging')
    else:
        staged_pin.parent.mkdir(parents=True, exist_ok=True)
        if staged_pin.resolve() != staged_pin:
            raise ValueError('Qwen4 native runtime pin path is linked')
        staged_pin.write_bytes(expected_pin)
    runtime = target/RUNTIME_DIR
    if runtime.resolve() != runtime:
        raise ValueError('Qwen4 native runtime stage path is linked')
    runtime.mkdir(parents=True, exist_ok=False)
    for original in verified:
        shutil.copy2(original, runtime/original.name)
    files(target, **PACKAGE_TARGET)
    return {'protocol':PROTOCOL, 'archs':list(NATIVE_ARCHS),
            'variant':PACKAGE_TARGET['variant'], 'experimental':True}
