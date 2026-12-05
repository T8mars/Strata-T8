"""Use only a local, pinned SQV1 engine pair; never replace a signed stock component."""
import hashlib
import json
from pathlib import Path

MODEL = 'qwen4-35b-a3b-openuncensored-q4_k_m'
PROTOCOL = 'qwen4-sqv1'


def files(root, *, arch, backend, variant):
    root = Path(root).resolve()
    pin = root / 'data' / 'portable-qwen4-temporal.json'
    if not pin.is_file():
        raise ValueError('Qwen4 native video runtime is not installed; sampled frames are a separate mode.')
    data = json.loads(pin.read_bytes())
    if (data.get('protocol') != PROTOCOL or backend != 'cuda' or variant != data.get('variant')
        or arch not in data.get('archs', ())):
        raise ValueError('Qwen4 native video runtime does not match this GPU/driver; no automatic fallback.')
    folder = root/'runtime'/'qwen4-temporal'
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
