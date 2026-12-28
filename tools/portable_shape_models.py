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
    selected=folder if folder.is_file() else None
    if selected:folder=selected.parent
    matches=[r for r in (definitions() if rows is None else rows)
             if (not selected or (r['family']=='glimmer' and selected==folder/r['entry']))
             and (folder/r['entry']).is_file()]
    if not matches:return None
    if len(matches)>1:raise ValueError('Select a directory with one build; more than one model matches.')
    row=dict(matches[0])
    versions=row.get('primary_versions')
    if versions:
        current=(folder/row['entry']).stat().st_size
        known=[(version,spec) for version,spec in versions.items()
               if spec['file']==row['entry'] and spec['size']==current]
        if len(known)>1:
            raise ValueError('Ambiguous local model version')
        if known:
            row['model_file_version'],primary=known[0]
            row['files']=[primary,*row['files'][1:]]
        elif row['files'][0]['size']==current:
            row['model_file_version']='v2'
    alternate=row.get('ple_alternative')
    if alternate:
        primary,default=row['files']
        member(folder,primary)
        # A partly copied Q4 can exist even when the alternative Q8 is complete.
        # Check both on-disk contracts, preferring Q4 when it passes intake.
        try:
            member(folder,default)
        except (ValueError, FileNotFoundError) as preferred_error:
            try:
                member(folder,alternate)
            except (ValueError, FileNotFoundError) as alternate_error:
                raise ValueError(f'No complete PLE file: Q4: {preferred_error}; Q8: {alternate_error}') from alternate_error
            row.update(files=[primary,alternate],ple='q8')
        else:
            row['ple']='q4'
    else:
        for spec in row['files']:member(folder,spec)
    if row.get('draft') and row['family']=='glimmer':
        try:
            row['draft_available']=bool(member(folder,row['draft'],required=False))
        except (ValueError,OSError) as exc:
            row.update(draft_available=False,draft_issue=str(exc))
    visual=None
    if row.get('vision'):
        try:
            visual=member(folder,row['vision'],required=False)
        except (OSError, ValueError) as exc:
            # The projector is an optional add-on to a complete text model.
            # Report its problem without making the text weights unavailable.
            row['vision_issue']=str(exc)
    available=bool(visual) and row.get('windows_images',True)
    return {**row,'gguf_dir':'.','text_only':not available,'vision_available':available,'t8_shape_engine':True,
            'qwen4_sidecars':row['shape']=='q4_lite' and row.get('gguf_layout')!='single-file-ple'}
