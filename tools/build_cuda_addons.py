"""Build or inspect the two T8 CUDA add-ons in a VS 2022 x64 developer shell.

This does not repin or install anything. Review the JSON, smoke-test the outputs,
then update the two SHA-256 pins. The stock DS engine and CPU reader stay intact.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

if __package__:
    from .windows_utf8_manifest import patch_executable
else:
    from windows_utf8_manifest import patch_executable

ROOT = Path(__file__).resolve().parents[1]
# Only SQV1 is rebuilt for Ampere. The DeepSeek accelerator has its own pin.
ARCHS = {'sqv': ('86', '89', '120'), 'ds': ('89', '120')}
TARGETS = {
    'sqv': (ROOT/'vendor/strata/engine', 'strata', '-DSTRATA_GEOMETRY=q4_lite'),
    'ds': (ROOT, 'strata-dsv41', '-DSTRATA_BUILD_DSV41=ON'),
}


def inspect_cuda(exe, tool='cuobjdump', *, target='sqv'):
    """Check native machine code, not PTX, compiler flags or a JSON claim."""
    raw = subprocess.check_output([tool, '--list-elf', str(exe)], text=True, errors='replace')
    entries = re.findall(r'\.sm_(\d+)\.cubin\b', raw)
    counts = {'sm_'+cc: entries.count(cc) for cc in ARCHS[target]}
    if not all(counts.values()) or len(set(counts.values())) != 1:
        raise ValueError(f'Incomplete CUDA architecture coverage: {exe} {counts}')
    return counts


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, default=ROOT/'.portable-build/cuda-addons')
    p.add_argument('--target', choices=tuple(TARGETS), action='append')
    p.add_argument('--jobs', type=int, default=4)
    p.add_argument('--inspect-only', action='store_true')
    args = p.parse_args()
    if not 1 <= args.jobs <= 32:
        p.error('jobs must be in 1..32')
    if not args.inspect_only:
        nvcc = shutil.which('nvcc')
        if not nvcc or not re.search(r'release 13\.', subprocess.check_output([nvcc,'--version'], text=True)):
            p.error('Use the CUDA 13 toolkit for the Windows release.')
    for kind in args.target or TARGETS:
        source, target, option = TARGETS[kind]
        build = args.output.resolve()/kind
        exe = build/(target+'.exe')
        if not args.inspect_only:
            subprocess.run(['cmake','-S',source,'-B',build,'-G','Ninja','-DCMAKE_BUILD_TYPE=Release',
                            '-DSTRATA_PORTABLE=ON','-DSTRATA_ENABLE_CUDA=ON','-DSTRATA_BUILD_TESTS=OFF',
                            '-DCMAKE_CUDA_COMPILER='+nvcc,
                            '-DCMAKE_CUDA_ARCHITECTURES='+';'.join(cc+'-real' for cc in ARCHS[kind]),option],
                           check=True)
            subprocess.run(['cmake','--build',build,'-j',str(args.jobs),'--target',target], check=True)
            patch_executable(exe)
        counts = inspect_cuda(exe, target=kind)
        with exe.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        print(json.dumps(dict(exe=str(exe), size=exe.stat().st_size, sha256=digest, cubins=counts)))


if __name__ == '__main__':
    main()
