"""Build the offline T8 import menu from the exact vendored Strata family pins."""
from pathlib import Path
import json
import re
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'vendor'/'strata'/'terminal'))
from strata_control import qwen4_family as q, inkling_family as i, hy4_family as h, ling32_family as l


def record(name,size,digest):
    if not digest or not size: raise ValueError('Unpinned model file: '+name)
    return dict(file=name,size=size,sha256=digest)


def build():
    allrows=[]
    def add(m,b,required,visual,fmt):
        primary=required[0]
        allrows.append(dict(family=m.FAMILY,shape=m.SHAPE,arch=m.ARCH,model=b,model_name=m.model_key(b),
                            title=m.TITLE,format=fmt,entry=primary['file'],files=required,vision=visual))
    for b in q.GGUF_BUILDS:
        f=q.gguf_files(b)
        add(q,b,[record(*f[k]) for k in ('shard1','shard2')],record(*f['mmproj']),'gguf')
    for m in (q,h,i,l):
        for b in (q.BUILDS if m is q else [l.BUILD] if m is l else m.BUILD_ABOUT):
            primary=m.build_file(b)
            # PLE Q4 is the default for .strata Qwen4; Hy4 needs its matching Engram.
            names=[primary,q.PLE_FILES['Q4']] if m is q else [primary,h.ENGRAM_FILE] if m is h else [primary]
            add(m,b,[record(n,*m.FILES[n]) for n in names],record(m.VISION_FILE,*m.FILES[m.VISION_FILE]),'gguf' if primary.lower().endswith('.gguf') else 'strata')
    from strata_control import hy4_gguf as hg
    # Hy4.1 split the projector out of the model repo. Never substitute
    # the older Hy4.0 reader or its generic CUDA-only engine contract.
    split_reader = hg.VISION_FILE not in hg.FILES
    vision_files = getattr(hg, 'COMPANION_FILES', {}) if split_reader else hg.FILES
    if hg.VISION_FILE not in vision_files:
        raise ValueError('Unpinned Hy4 projector: '+hg.VISION_FILE)
    for b in hg.ORDER:
        names=hg.shard_names(b)
        allrows.append(dict(family=h.FAMILY, shape=h.SHAPE if split_reader else 'engine', arch='hy4-flash', model=b,
            model_name=hg.model_key(b),title=h.TITLE,format='gguf',entry=names[0],
            files=[record(n,*hg.FILES[n]) for n in names],vision=record(hg.VISION_FILE,*vision_files[hg.VISION_FILE])))
        if not split_reader:
            allrows[-1]['allowed_components']=[['cuda','cuda13']]
    # Qwen3.6 and Ornith share an engine, not a tokenizer/projector identity.
    # Read only the literal catalog and pinned checksum tables; do not import the legacy setup.
    import ast
    tree=ast.parse((ROOT/'vendor/strata/terminal/setup.py').read_text(encoding='utf-8'))
    pins={n.targets[0].id:ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and
          isinstance(n.targets[0],ast.Name) and n.targets[0].id in ('QWEN36_FILES','ORNITH_FILES')}
    for fam,key,title,prefix,proj in [('qwen36','QWEN36_FILES','Qwen3.6-35B-A3B','Qwen3.6-35B-A3B-','mmproj-F16.gguf'),
                                     ('ornith','ORNITH_FILES','Ornith-1.5-35B-A3B','Ornith-1.5-35B-','mmproj-Ornith-1.5-35B-BF16.gguf')]:
        table=pins[key]
        for name,spec in table.items():
            if name==proj:continue
            assert name.startswith(prefix) and name.endswith('.gguf'),name
            quant=name[len(prefix):-5]
            allrows.append(dict(family=fam,shape='engine',arch='qwen35moe',model=quant,
                model_name=title.lower()+'-'+quant.lower(),title=title,format='gguf',entry=name,
                files=[record(name,*spec)],vision=record(proj,*table[proj])))
    for row in allrows:
        if row['shape']=='q4_lite' and row['format']=='strata':
            row['windows_images']=bool(q.vision_ready(row['model'],'cuda') or q.vision_ready(row['model'],'hip'))
            row['ple_alternative']=record(q.PLE_FILES['Q8'],*q.FILES[q.PLE_FILES['Q8']])
    compat=json.loads((ROOT/'data/portable-shape-compat.json').read_text(encoding='utf-8'))
    for row in allrows:
        prior=compat['previous'].get(row['model_name'])
        if not prior:continue
        current=row['files'][0]
        if current['file']!=prior['file']:raise ValueError('Review changed upstream file name')
        # Upstream 99c01cf004: ISTA-DASLab republished Q3_K(_XXS)
        # with unchanged sizes. Pin both revisions without accepting an
        # arbitrary replacement or changing shard 2 or the projector.
        published = compat.get('published_primary_sha256', {}).get(row['model_name'])
        if published:
            if (row['shape'] != 'q4_lite' or row['format'] != 'gguf'
                    or not re.fullmatch('[0-9a-f]{64}', published)
                    or current['size'] != prior['size']
                    or current['sha256'] not in (prior['sha256'], published)):
                raise ValueError('Unreviewed Qwen4 revision: '+row['model_name'])
            current = row['files'][0] = dict(current, sha256=published)
        if row['format']=='strata':
            row['primary_versions']={'v3':current}
            row['files'][0]=prior
        elif prior!=current:
            row['previous_primary']=prior
    allrows.extend(compat['single'])
    # Keep the two earlier AngelSlim IDs on the generation they were built for.
    if split_reader:
        allrows.extend(compat['hy40'])
    for row in allrows:
        if row['family']=='hy4-flash' and (row['shape']=='engine' or row['format']=='strata'):
            row.update(legacy31=True, title='Tencent Hy4-Flash')
    allrows.extend(json.loads((ROOT/'data/portable-glimmer.json').read_bytes()))
    for field in ('entry','model_name'):
        if len({r[field].casefold() for r in allrows})!=len(allrows):
            raise ValueError('Conflicting portable '+field)
    return allrows


def catalogue_changes(old_rows, new_rows):
    """Describe changes to offline import contracts, not just a row count."""
    def index(rows):
        table = {row['model_name']: row for row in rows}
        if len(table) != len(rows):
            raise ValueError('Duplicate model ID in portable catalogue')
        return table

    old, new = index(old_rows), index(new_rows)
    changes = {}
    for model in sorted(old.keys() & new.keys()):
        before, after = old[model], new[model]
        fields = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
        if fields:
            changes[model] = fields
    return {'before': len(old), 'after': len(new),
            'added': sorted(new.keys() - old.keys()),
            'removed': sorted(old.keys() - new.keys()), 'changed': changes}


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument('--check', action='store_true', help='Require the exact committed catalogue')
    flags.add_argument('--review', action='store_true', help='Print a read-only model compatibility diff')
    args = parser.parse_args()
    data=build()
    dest=ROOT/'data'/'portable-shape-models.json'
    text=json.dumps(data,indent=2,ensure_ascii=False)+'\n'
    prior = dest.read_text(encoding='utf-8') if dest.exists() else '[]'
    changes = catalogue_changes(json.loads(prior), data)
    if args.review or prior != text:
        print(json.dumps(changes, indent=2, ensure_ascii=False))
    if args.check:
        if prior != text:
            raise SystemExit('Shape catalogue drift; review all changes before promotion')
    elif not args.review:
        if changes['removed']:
            raise SystemExit('Refusing to drop existing models. Provide a compatibility path first.')
        dest.write_text(text,encoding='utf-8')
