"""Recognise complete pinned local deliveries without importing another Control or scanning a drive."""
from __future__ import annotations
import json
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]


def definitions(root=ROOT):
    return json.loads((Path(root)/'data'/'portable-shape-models.json').read_text(encoding='utf-8'))


def member(folder, spec, *, required=True):
    p=folder/spec['file']
    if not p.is_file():
        if required:raise ValueError(f"Missing model file: {spec['file']} ({spec['size']:,} bytes)")
        return None
    if not p.resolve().is_relative_to(folder.resolve()) or p.stat().st_size!=spec['size']:
        raise ValueError('Incomplete or incorrect model file: '+p.name)
    if p.suffix.lower()=='.gguf':
        with p.open('rb') as f:
            if f.read(4)!=b'GGUF':raise ValueError('Not a GGUF file: '+p.name)
    return p


def inspect(folder,*,rows=None):
    folder=Path(folder)
    matches=[r for r in (definitions() if rows is None else rows) if (folder/r['entry']).is_file()]
    if not matches:return None
    if len(matches)>1:raise ValueError('Select a directory with one build; more than one model matches.')
    row=dict(matches[0])
    if row.get('ple_alternative'):
        primary,default=row['files']
        if not (folder/default['file']).exists() and (folder/row['ple_alternative']['file']).exists():
            row.update(files=[primary,row['ple_alternative']],ple='q8')
        else:
            row['ple']='q4'
    for spec in row['files']:member(folder,spec)
    visual=None
    if row.get('vision'):
        try:
            visual=member(folder,row['vision'],required=False)
        except (OSError, ValueError) as exc:
            if row.get('gguf_layout')!='single-file-ple':
                raise
            # The optional projector is not part of a Qwen4 text-only import.
            # Report it separately; never allow the invalid file into vision.
            row['vision_issue']=str(exc)
    available=bool(visual) and row.get('windows_images',True)
    return {**row,'gguf_dir':'.','text_only':not available,'vision_available':available,'t8_shape_engine':True,
            'qwen4_sidecars':row['shape']=='q4_lite' and row.get('gguf_layout')!='single-file-ple'}
