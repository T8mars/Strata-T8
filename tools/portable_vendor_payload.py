"""Select only installed runtime sources from the pristine upstream namespace."""
from pathlib import Path, PurePosixPath
import shutil
import subprocess

PREFIX = 'vendor/strata/'
CORE = ('terminal/strata_cli/', 'terminal/strata_control/', 'terminal/serve/', 'terminal/tools/',
        'terminal/ref/', 'engine/third_party/strata-gguf-py/gguf/')
SINGLE = {'LICENSE','engine/CMakeLists.txt','engine/third_party/strata-gguf-py/LICENSE',
          'engine/third_party/strata-gguf-py/UPSTREAM.md','terminal/setup.py','terminal/strata.py',
          'terminal/requirements.txt','terminal/serve/fixtures/hy4_flash/chat_template.jinja'}
RUNTIME_DATA = {'glimmer-sources.json','gguf_fingerprints.json','hy4-sources.json','inkling-sources.json',
                'ling32-ranks.json','ling32-sources.json','qwen4-sources.json','settings-register.json'}


def include(name):
    if name.startswith('vendor/strata031/'):
        name = PREFIX+name[len('vendor/strata031/'):]
    if not name.startswith(PREFIX):
        return False
    rel = name[len(PREFIX):]
    path = PurePosixPath(rel)
    if rel in SINGLE:
        return True
    if path.parent == PurePosixPath('terminal/data'):
        return path.name in RUNTIME_DATA
    if set(path.parts) & {'__pycache__','tests','fixtures','examples','bench'} or path.name.startswith('test_'):
        return False
    if not rel.startswith(CORE):
        return False
    if rel.startswith('terminal/serve/web/'):
        return path.suffix in {'.html','.css','.js','.woff2','.json','.svg','.txt','.md'} or path.name in {'LICENSE','OFL'}
    return path.suffix in {'.py','.json','.jinja','.jinja2','.pem','.yaml','.toml'}


def stage(root, dest):
    root, dest = Path(root).resolve(), Path(dest).resolve()
    names = subprocess.check_output(['git','ls-files','-z','--',PREFIX,'vendor/strata031/'],cwd=root).decode().split('\0')
    copied = []
    for name in names:
        if not include(name):
            continue
        src, out = root/name, dest/name
        if not src.is_file() or src.is_symlink() or not src.resolve().is_relative_to(root/'vendor') or src.resolve()!=src:
            raise ValueError('Untrusted source: '+name)
        out.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(src,out)
        copied.append(name)
    required = {'terminal/serve/server.py','terminal/strata_control/update_keys.json','terminal/data/qwen4-sources.json',
                'terminal/tools/qwen4_split_gguf.py','terminal/tools/iq_pack.py','terminal/serve/chat_template.jinja'}
    if not all(prefix+p in copied for prefix in (PREFIX,'vendor/strata031/') for p in required):
        raise ValueError('Both current and compatible component controllers are required')
    if not all(PREFIX+p in copied for p in ('terminal/data/glimmer-sources.json',
            'terminal/serve/glimmer_dialect.py','terminal/serve/glimmer_images.py',
            'terminal/strata_control/glimmer_family.py')):
        raise ValueError('Component runtime source is incomplete')
    return copied
