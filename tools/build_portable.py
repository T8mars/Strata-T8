"""Create audited portable editions with explicit main/MTP/vision weight roles."""
from __future__ import annotations
import hashlib
import argparse
import importlib.metadata
import json
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile
sys.path.insert(0, str(Path(__file__).resolve().parent))
from portable_version import metadata, source_version, archive_name
from portable_build_provenance import build_identity, validate_engine_build, engine_assets
from portable_weights import weight_declaration, MODEL_SUFFIXES, allowed_weight, allowed_runtime_data
from windows_utf8_manifest import patch_engine

ROOT = Path(__file__).resolve().parents[1]
META = metadata()
NAME = archive_name(META['version']).removesuffix('.zip')
OUT = ROOT/'dist'
TARGET = OUT/NAME

# These files are operational documentation, not local planning or benchmark data.
DOCS = (
    'INSTALL.md', 'AI_SETUP.md', 'MODELS.md', 'TROUBLESHOOTING.md', 'AMD_HIP.md',
    'AMD_HIP_PERFORMANCE.md', 'STRIX_HALO.md', 'RADEON_780M.md', 'OLDER_GPUS.md', 'NVIDIA_V100.md',
    'HOW_IT_WORKS.md', 'DETAILS.md', 'BATCHING.md', 'MULTI_GPU.md', 'SECOND_GPU.md',
    'EXCHANGE_ROTATION.md', 'BATCHED_DMA.md', 'DISJOINT_EXPERT_CACHE.md',
    'KV_PREFETCH.md', 'MESSAGE_BOUNDARY_CACHE.md', 'PROMPT_CACHE_TAIL.md',
    'MCP_SERVER.md', 'UNSLOTH_Q4.md', 'UNSLOTH_Q6.md', 'ORCA.md', 'ORCA_Q4_K_S.md',
    'QWEN36.md', 'EXPERTDEC.md', 'QSAROWS.md',
    'COMMUNITY_BENCHMARKS.md', 'INTEL.md', 'INTEL_ARC.md',
    'VRAM_ELASTIC.md', 'LLAMA_SWAP.md', 'RESEARCH_RUNS.md', 'LOGIT_BIAS.md',
    'UPDATING-T8.md', 'COMFYUI-T8.md', 'VALIDATION-T8.md', 'VALIDATION-COMFYUI-T8.md', 'AUDIT-20-T8.md',
    'AUDIT-20-ROUND2-T8.md', 'AUDIT-20-ROUND3-T8.md', 'AUDIT-20-ROUND4-T8.md',
    'AUDIT-20-ROUND5-T8.md', 'AUDIT-20-ROUND6-T8.md', 'AUDIT-20-ROUND7-T8.md', 'AUDIT-20-ROUND8-T8.md',
    'VALIDATION-UPSTREAM-0140-T8.md',
    'VALIDATION-UPSTREAM-01402-T8.md',
    'VALIDATION-UPSTREAM-01404-T8.md',
    'VALIDATION-UPSTREAM-0142-T8.md',
    'VALIDATION-UPSTREAM-01441-T8.md',
    'VALIDATION-UPSTREAM-0145-T8.md',
    'VIDEO-ANALYSIS.zh-CN.md',
    'VALIDATION-VIDEO-T8.md',
    'MODEL-SETUP.zh-CN.md',
    'VIDEO-SPEECH.zh-CN.md',
    'VALIDATION-VIDEO-SPEECH-T8.md',
    'VIDEO-PROGRESS.zh-CN.md',
    'COMPONENT-UPDATES.zh-CN.md',
    'QUANTS.md',
    'PREFILL_HEAD_ALIAS.md',
)
# Upstream split its installation guides in 0.2; include their tracked Markdown
# companions so links in the operational documentation stay usable offline.
DOCS = tuple(sorted(set(DOCS) | {Path(name).name for name in
    subprocess.check_output(['git', 'ls-files', '-z', '--', 'docs/*.md'], cwd=ROOT).decode('utf-8').split('\0')
    if name and Path(name).parent == Path('docs') and Path(name).name.casefold() != 'roadmap.md'}))


def private_plan(path):
    return any(part.casefold() == 'roadmap.md' for part in Path(path).parts)


def shipping_ignore(original):
    def ignore(directory, names):
        return set(original(directory, names)) | {name for name in names if private_plan(name)}
    return ignore


def copy_tree(relative, ignore=None):
    src = ROOT/relative
    if private_plan(relative):
        raise ValueError('Local roadmap is forbidden in distribution')
    shutil.copytree(src, TARGET/relative, dirs_exist_ok=True,
                    ignore=shipping_ignore(ignore or shutil.ignore_patterns('__pycache__', '*.pyc')))


def runtime_ignore(directory, names):
    """Preserve every audited ASR file, including dependency modules named test."""
    excluded = set(shutil.ignore_patterns('__pycache__', '*.pyc', '*.log', 'stop_local.ps1',
        'native-cuda', 'ASR-CUDA.json', 'ASR-RUNTIME.json')(directory, names))
    if Path(directory).resolve() == (ROOT/'runtime').resolve():
        # The opt-in Qwen4 binaries are staged from an exact allowlist below.
        excluded.update(('qwen4-temporal','qwen4-temporal-v2'))
    if not Path(directory).resolve().is_relative_to((ROOT/'runtime/asr').resolve()):
        excluded.update(shutil.ignore_patterns('test_*.py', '*_test.py')(directory, names))
    return excluded


def copy_source(relative, excluded=()):
    """Ship tracked application files; local profiles and download state stay local."""
    paths = subprocess.check_output(['git', 'ls-files', '-z', '--', relative], cwd=ROOT).decode('utf-8').split('\0')
    for name in paths:
        if not name or private_plan(name):
            continue
        path = Path(name)
        if any(part in excluded or part == '__pycache__' for part in path.parts):
            continue
        if path.name.startswith('test_') or path.name.endswith(('_test.py', '.pyc', '.log')) or path.name == 'stop_local.ps1':
            continue
        source = ROOT/path
        if source.is_symlink() or not source.resolve().is_relative_to(ROOT.resolve()):
            raise ValueError(f'Linked source file: {name}')
        destination = TARGET/path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def package_files():
    """Check the final tree before any manifest or ZIP can contain a local plan."""
    files = sorted(path for path in TARGET.rglob('*') if path.is_file())
    for path in files:
        if private_plan(path.relative_to(TARGET)):
            raise ValueError('Local roadmap is forbidden in distribution')
    return files


def stage_deepseek1214(source, target):
    # Only the pinned standalone program is distributable. Profiles come from Git.
    from portable_deepseek import verify_sprint_binary, check_quality_profile, check_turbo_profile, SPRINT_ENGINE
    source, target = Path(source).resolve(), Path(target).resolve()
    executable = verify_sprint_binary(source/'.portable-build')
    check_quality_profile(target)
    check_turbo_profile(target)
    dest = target/SPRINT_ENGINE
    if dest.resolve() != dest or dest.parent.exists():
        raise ValueError('DeepSeek accelerator requires a new unlinked directory')
    dest.parent.mkdir()
    shutil.copy2(executable, dest)
    verify_sprint_binary(target)


def main():
    global NAME, TARGET
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--edition', choices=['Portable-NoModels', 'VisionReady-NoMainModel'], default='VisionReady-NoMainModel')
    parser.add_argument('--folder-only', action='store_true', help='Build the complete offline folder; publish via bounded component assets')
    parser.add_argument('--include-qwen4-temporal', action='store_true',
                        help='Include the pinned experimental Windows CUDA 13 sm_86 + sm_89 + sm_120 Qwen4 video runtime')
    parser.add_argument('--include-deepseek1214', action='store_true',
                        help='Stage the pinned OpenUncensored 1214 CUDA 13 sm_89 + sm_120 text accelerator')
    parser.add_argument('--include-deepseek1214-smart', action='store_true',
                        help='Add the pinned DS 0.1.91 text engine alongside Full and T8 quality')
    options = parser.parse_args()
    if options.include_deepseek1214_smart:
        from stage_deepseek_smart import stage as stage_smart, smart
        smart.verify_engine(ROOT/'.portable-build')
        options.include_deepseek1214 = True
    edition = options.edition
    NAME = archive_name(META['version'], edition).removesuffix('.zip')
    TARGET = OUT/NAME
    weights = weight_declaration(edition)
    identity = build_identity(META, source_version())
    features = json.loads((ROOT/'features.json').read_text(encoding='utf-8'))
    if features.get('portable_exe_launcher'):
        from build_windows_launcher import verify as verify_launcher
        verify_launcher(ROOT)
    if features.get('video_sampling_cpu'):
        from prepare_video_runtime import verify as verify_video_runtime
        verify_video_runtime(ROOT)
    if options.include_qwen4_temporal:
        from portable_qwen4_temporal_runtime import PACKAGE_TARGET, files as qwen4_runtime_files, stage_for_package
        # Fail before touching any existing distribution target.
        qwen4_runtime_files(ROOT, **PACKAGE_TARGET)
    if options.include_deepseek1214:
        from portable_deepseek import verify_sprint_binary, check_quality_profile, check_turbo_profile
        verify_sprint_binary(ROOT/'.portable-build')
        check_quality_profile(ROOT)
        check_turbo_profile(ROOT)
    backends = list(engine_assets(META))
    for backend in backends:
        validate_engine_build(json.loads((ROOT/backend/'BUILD.json').read_text(encoding='utf-8')),
                              backend, META, identity['engine_version'], allow_vendor=False, root=ROOT)
    if TARGET.resolve().parent != OUT.resolve() or TARGET.name != NAME or TARGET.is_symlink():
        raise SystemExit('Refusing to rebuild outside the exact distribution directory')
    if TARGET.exists():
        shutil.rmtree(TARGET)
    TARGET.mkdir(parents=True)
    for name in ['runtime', *backends]:
        copy_tree(name, runtime_ignore)
    for name in ['serve', 'tools', 'ref', 'strata_control', 'strata_cli', 'bench/prompts']:
        copy_source(name)
    copy_source('licenses')
    if (ROOT/'data/portable-upstream.lock.json').is_file():
        from portable_vendor_payload import stage
        stage(ROOT,TARGET)
    if features.get('video_sampling_cpu'):
        verify_video_runtime(TARGET)
    if features.get('bundled_asr_cpu'):
        from stage_asr_runtime import verify
        verify(TARGET/'runtime/asr','cpu')
    # Patch staged copies too: locally cached vendor engines may predate bootstrap.
    for backend in backends:
        patch_engine(TARGET/backend)
    # This Windows edition contains CUDA/HIP only. The Intel-only routing
    # profile is unnecessary here and older Windows updaters do not allow it.
    copy_source('data', ('experimental-speed-projection', 'expert-profile-sycl.bin', 'dsv41'))
    # Routing statistics are small metadata, not model tensors. Use a distinct
    # suffix so existing update clients retain their strict .bin weight policy.
    for name in ('profile-2.00', 'profile-2.25'):
        (TARGET/'data/dsv41').mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT/f'data/dsv41/{name}.bin', TARGET/f'data/dsv41/{name}.profile')
    copy_source('vision', ('weights',))
    if weights['vision']:
        from prepare_portable_vision import verify
        weight = verify(ROOT)
        (TARGET/'vision/weights').mkdir()
        shutil.copy2(weight, TARGET/'vision/weights'/weight.name)
    for file in ['portable.py', 'setup.py', 'strata.py', 'requirements.txt', 'requirements-build.txt', 'requirements-monitor.txt', 'requirements-portable.txt', 'requirements-asr.txt', 'CMakeLists.txt', 'LICENSE', 'README.md', 'README-PORTABLE.zh-CN.md', 'meta.json', 'features.json', 'model-sources.json', 'START-PORTABLE.bat', 'CHECK-ENV.bat', 'IMPORT-MODEL.bat', 'PREPARE-MODEL.bat', 'UPDATE-PORTABLE.bat', 'INSTALL-VISION.bat', 'VERIFY-PACKAGE.bat']:
        shutil.copy2(ROOT/file, TARGET/file)
    (TARGET/'meta.json').write_text(json.dumps({**META, 'edition': edition, 'weights': weights, 'models_included': weights['vision']}, indent=2), encoding='utf-8')
    features['bundled_vision_weights'] = weights['vision']
    if options.include_deepseek1214:
        stage_deepseek1214(ROOT, TARGET)
        from portable_deepseek import SPRINT_ARCHS
        features['deepseek1214_accelerator'] = True
        features['deepseek1214_accelerator_archs'] = [f'sm_{a}' for a in SPRINT_ARCHS]
    if options.include_deepseek1214_smart:
        stage_smart(ROOT/'.portable-build', TARGET)
        features['deepseek1214_smart_engine'] = smart.VERSION
    if options.include_qwen4_temporal:
        features['qwen4_native_runtime'] = stage_for_package(ROOT,TARGET)
    (TARGET/'features.json').write_text(json.dumps(features, indent=2), encoding='utf-8')
    shutil.copy2(ROOT/'START-PORTABLE.bat', TARGET/'START-HERE.bat')
    if features.get('portable_exe_launcher'):
        for name in ('Strata-T8.exe','LAUNCHER-BUILD.json'):
            shutil.copy2(ROOT/name,TARGET/name)
    shutil.copy2(ROOT/'UPDATE-PORTABLE.bat', TARGET/'UPDATE.bat')
    for file in ['README-UPSTREAM.md']:
        shutil.copy2(ROOT/file, TARGET/file)
    # Only gguf-py is needed for preparing imported models. Never compile on recipients' PCs.
    copy_tree('third_party/llama.cpp/gguf-py', shutil.ignore_patterns('__pycache__', '*.pyc', 'tests', 'examples'))
    for rel in ['third_party/llama.cpp/LICENSE', 'third_party/llama.cpp/UPSTREAM.json']:
        shutil.copy2(ROOT/rel, TARGET/rel)
    (TARGET/'docs').mkdir()
    for name in DOCS:
        shutil.copy2(ROOT/'docs'/name, TARGET/'docs'/name)
    # Preserve third-party licensing; ROCm/wheels already carry their license directories.
    # A maintainer may invoke this script from Conda or another Python. The
    # manifest describes the copied runtime, never the workstation that built it.
    probe = ("import sys,json,importlib.metadata as m;"
             "print(json.dumps([sys.version,{d.metadata['Name']:d.version for d in m.distributions()}]))")
    runtime_python, versions = json.loads(subprocess.check_output(
        [str(TARGET/'runtime/python/python.exe'), '-I', '-B', '-X', 'utf8', '-c', probe], cwd=TARGET))
    if runtime_python.split()[0] != META['python_version']:
        raise ValueError('The packaged Python does not match the portable runtime pin')
    save = {'version': META['version'], **identity, 'source_commit': subprocess.check_output(['git','rev-parse','HEAD'], cwd=ROOT, text=True).strip(),
            'python': runtime_python, 'edition': edition, 'weights': weights, 'models_included': weights['vision'], 'dependencies': versions,
            'gguf_source': json.loads((TARGET/'third_party/llama.cpp/UPSTREAM.json').read_text(encoding='utf-8')),
            'engines': {backend: json.loads((TARGET/f'{backend}/BUILD.json').read_text()) for backend in backends},
            'files': []}
    for file in package_files():
        rel = file.relative_to(TARGET).as_posix()
        if file.relative_to(TARGET).parts[0].lower() in ['strata-data', 'models', 'packs', 'mtp']:
            raise SystemExit(f'Model data directory forbidden: {rel}')
        with file.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        entry = {'path': rel, 'size': file.stat().st_size, 'sha256': digest}
        if file.suffix.lower() in MODEL_SUFFIXES and not allowed_weight(entry, edition) and not allowed_runtime_data(entry):
            raise SystemExit(f'Model-like file forbidden in distribution: {rel}')
        save['files'].append(entry)
    (TARGET/'PACKAGE-MANIFEST.json').write_text(json.dumps(save, indent=2, ensure_ascii=False), encoding='utf-8')
    from portable_update import validate_manifest
    validate_manifest(TARGET, save, verify=False)
    if options.folder_only:
        print(json.dumps({'folder':str(TARGET),'files':len(save['files']),'weights':weights}), flush=True)
        return
    archive = OUT/(NAME+'.zip')
    print(json.dumps({'writing_archive': str(archive), 'files': len(save['files'])}), flush=True)
    # Keep complete offline environments below the per-asset limit without
    # changing ZIP compatibility with already distributed update clients.
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9, allowZip64=True) as z:
        for file in package_files():
            z.write(file, NAME+'/'+file.relative_to(TARGET).as_posix())
    with archive.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    archive.with_name(archive.name+'.sha256').write_text(f'{digest}  {archive.name}\n', encoding='ascii')
    with zipfile.ZipFile(archive) as z:
        bad = z.testzip()
        if bad:
            raise SystemExit(f'Archive CRC check failed: {bad}')
    if archive.stat().st_size >= 2*1024**3:
        from portable_release_parts import split, validate
        split(archive)
        assets, _ = validate(archive, digest)
        print(json.dumps({'release_parts':[p.name for p in assets]}), flush=True)
    print(json.dumps({'archive': str(archive), 'size': archive.stat().st_size, 'sha256': digest, 'files': len(save['files']), 'weights': weights}), flush=True)


if __name__ == '__main__':
    main()
