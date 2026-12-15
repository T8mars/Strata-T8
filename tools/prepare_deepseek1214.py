"""Offline DeepSeek 1214 import. Check names/sizes first, never fetch a weight or copy GGUF."""
from __future__ import annotations
import argparse
import hashlib
import json
import locale
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
import portable_deepseek as ds

DATA=ROOT/'data'
CATALOG=json.loads((DATA/'deepseek1214.json').read_bytes())
RAW=('deepseek-ai','OpenUncensored')


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def inventory(provider,quant):
    pin=CATALOG[provider]
    if ds.REVISIONS.get(pin['repository'])!=pin['revision']:
        raise ValueError('Unrecognised model revision')
    if provider in RAW:
        if quant:raise ValueError('The original Safetensors checkpoint is not a GGUF quant')
        return pin['files']
    if not quant or quant not in {n.split('/')[0] for n in pin['files'] if '-of-' in n}:
        raise ValueError('Select one supported GGUF build with --quant')
    return {n.split('/',1)[1]:info for n,info in pin['files'].items()
            if n.startswith(quant+'/') and n.endswith('.gguf')}


def verify(folder,files,*,quick=False):
    if not files:raise ValueError('Empty delivery')
    stamps={}
    for name,(size,digest) in files.items():
        path=folder/name
        if not path.is_file() or path.resolve()!=path or path.stat().st_size!=size:
            raise ValueError(f'Missing or incomplete: {path} ({size:,} bytes)')
        stamps[path]=(size,path.stat().st_mtime_ns)
    if not quick:
        for name,(size,digest) in files.items():
            path=folder/name
            print('SHA256:',name,flush=True)
            if sha(path)!=digest:raise ValueError('SHA256 mismatch: '+name)
        unchanged(stamps)
    return stamps


def unchanged(stamps):
    for path,stamp in stamps.items():
        st=path.stat()
        if path.resolve()!=path or (st.st_size,st.st_mtime_ns)!=stamp:
            raise ValueError('Weight changed during preparation: '+path.name)


def link_tables(source,folder):
    # Hard links are separate directory entries: cleaning up the original after
    # acceptance cannot strand the pack. Never modify either linked file.
    paths=[]
    for i in (47,48):
        name=f'model-{i:05d}-of-00048.safetensors'
        original=source/name
        link=folder/name
        link.hardlink_to(original)
        if not link.samefile(original):raise ValueError('Unable to share '+name)
        paths.append(link)
    return paths


def convert_raw(source,provider,target,toolkit,shared=False):
    # Explicit, trusted local developer dependency, never imported from the weights.
    if toolkit is None or not (toolkit/'ds1017/convert.py').is_file():
        raise ValueError('Raw conversion needs --toolkit pointing to the local ds1017 developer checkout and its Python environment')
    if toolkit==source or toolkit.is_relative_to(source):
        raise ValueError('The converter must be outside the model directory')
    # The tokenizer must not load other (unverified) vocabulary files supplied
    # beside the pinned checkpoint, or local code from a model directory.
    extra={'tokenizer.model','special_tokens_map.json','added_tokens.json','vocab.json','merges.txt'}
    if any(f.suffix.lower()=='.py' or f.name.lower() in extra for f in source.iterdir()):
        raise ValueError('Unexpected code or conflicting tokenizer files in the raw checkpoint')
    sys.path.insert(0,str(toolkit))
    from ds1017 import convert as codec
    if Path(codec.__file__).resolve()!=toolkit/'ds1017/convert.py':
        raise ValueError('Unexpected converter module')
    config=json.loads((source/'config.json').read_bytes())
    # Only the text transformer is re-packed. Never apply edit.safetensors again.
    codec.torch.set_num_threads(8)
    model=codec.Dedicated1017Model(source,codec.gguf.LlamaFileType.MOSTLY_Q8_0,target,hparams=config)
    if any(model.gguf_writer.tensors):raise ValueError('Unexpected eager tensor write')
    pin=CATALOG[provider]
    if shared:
        # Only the large raw rows are referenced from the originals. The hash
        # tables, gates and WKV matrices still belong to the main GGUF.
        model._write_engram_rows=lambda:None
    with (codec.StreamWriter(target,'deepseek41') if shared else codec.TextBundleWriter(target)) as writer:
        writer.kv_data=model.gguf_writer.kv_data
        writer.add_custom_alignment(4096)
        writer.kv_data[0].pop('tokenizer.chat_template',None)
        model.gguf_writer=writer
        for output in ((writer,) if shared else (writer,writer.tables)):
            output.add_string('strata.source.repository',pin['repository'])
            output.add_string('strata.source.revision',pin['revision'])
        writer.add_string('ds1017.recipe','native-mxfp4-q8-dense-raw-engram-v1')
        model.prepare_tensors()
        model.prepare_metadata(vocab_only=False)
        if not writer.kv_data[0]['deepseek41.engram.present'].value:
            raise ValueError('Missing Engram')
        writer.kv_data[0].pop('tokenizer.chat_template',None)
        writer.finalize()


def sidecars(args,quick):
    extra=[]; stamps={}
    for kind,folder in [('vision',args.vision),('dspark',args.dspark)]:
        if not folder:continue
        folder=folder.resolve()
        if folder.is_file():
            name=folder.name
            if not name.startswith('mmproj-' if kind=='vision' else 'dspark-'):
                raise ValueError('Wrong sidecar type: '+name)
            spec=CATALOG['unsloth']['files'].get(name)
            if not spec:raise ValueError('Unknown 1214 sidecar: '+name)
            stamps.update(verify(folder.parent,{name:spec},quick=quick))
            extra+=['--mmproj' if kind=='vision' else '--dspark-gguf',str(folder)]
        else:
            stem='vision' if kind=='vision' else 'dspark-xs2'
            names=[stem+'.bin',stem+'.json']
            stamps.update(verify(folder,{n:CATALOG['peasantsmith']['files'][kind+'/'+n] for n in names},quick=quick))
            extra+=['--vision',str(folder)] if kind=='vision' else ['--drafter',str(folder/names[1])]
    return extra,stamps


def receipt(pack,pin,allowed):
    model_dir=Path(next(line.split(' ',1)[1] for line in (pack/'ds4.txt').read_text(encoding='utf-8').splitlines()
                        if line.startswith('model_dir ')))
    items=[]
    for line in (pack/'tensors.txt').read_text(encoding='utf-8').splitlines():
        if line.startswith('file '):
            path=(model_dir/line.split(' ',2)[2]).resolve()
            if path not in allowed:raise ValueError('Unverified pack input: '+str(path))
            stat=path.stat()
            items.append([path.name,stat.st_size,stat.st_mtime_ns])
    manifest=dict(schema=1,repository=pin['repository'],revision=pin['revision'],
                  index=ds.pack_digest(pack),files=items)
    (pack/'deepseek-source.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')


def diagnostic_bytes(text, encoding):
    try:
        raw = text.encode(encoding)
        if raw.decode(encoding) == text:
            return raw
    except UnicodeError:
        pass
    raise ValueError('This Windows engine cannot represent the path. Use a folder with an ASCII path.')


def check_native_index(engine, pack):
    """Check the same file paths with the Windows 0.1.59 pack-info reader.

    The runtime opens UTF-8 weight paths with CreateFileW. Its diagnostic instead
    uses narrow fopen. Give only that command a temporary local-codepage view of
    the two indexes, never changing the real receipt, metadata or weight files.
    """
    def run(folder):
        subprocess.run([str(engine),'--pack',str(folder),'--pack-info'],
                       cwd=engine.parent,check=True,timeout=180)
    encoding = locale.getencoding() if sys.platform == 'win32' else 'utf-8'
    indexes = {n:(pack/n).read_bytes() for n in ('ds4.txt','tensors.txt')}
    if encoding.lower() in ('cp65001','utf-8') or all(b.isascii() for b in indexes.values()):
        run(pack)
        return
    with tempfile.TemporaryDirectory(prefix='.check-1214-', dir=pack.parent) as temp:
        folder = Path(temp)
        for name, buf in indexes.items():
            (folder/name).write_bytes(diagnostic_bytes(buf.decode('utf-8'), encoding))
        run(folder)


def prepare(args):
    source=args.source.resolve(); out=args.out.resolve()
    if args.out.exists() or args.out.is_symlink() or not out.parent.is_dir():
        raise ValueError('Choose a new output folder under an existing directory')
    provider=args.provider; raw=provider in RAW
    if sys.platform == 'win32':
        # Narrow argv and pack-index opens in the pinned engine. Reject a lossy
        # path before doing any costly hashing or conversion.
        for path in (out, None if raw else source, args.vision, args.dspark):
            if path is not None:
                diagnostic_bytes(str(path.resolve()), locale.getencoding())
    required=inventory(provider,args.quant)
    total=sum(v[0] for v in required.values())
    if args.share_engram and not raw:
        raise ValueError('--share-engram is only for the original checkpoint')
    if args.share_engram and source.stat().st_dev!=out.parent.stat().st_dev:
        raise ValueError('Shared Engram requires a destination on the same volume')
    reserve=total+20*1024**3 if raw else 128*1024**2
    if args.share_engram:reserve-=sum(n*264 for n in (384006168,384016682))
    print(f'{provider}: {len(required)} inputs, {total:,} bytes; required free: {reserve:,} bytes',flush=True)
    if not args.check and shutil.disk_usage(out.parent).free<reserve:
        raise ValueError('Not enough output space; no data copied. Use a prepared GGUF or larger drive.')
    if not raw and args.draft_from_source:
        raise ValueError('--draft-from-source requires a full 1214 checkpoint')
    if args.draft_from_source and args.dspark:
        raise ValueError('Choose either a prepared drafter or the source draft')
    stamps=verify(source,required,quick=args.check)
    extras,side=sidecars(args,args.check)
    if args.check:
        print('Names and sizes only; no model loaded, no files written.')
        return
    for file,key in [('deepseek1214.jinja','chat_template.jinja'),('deepseek1214-config.json','config.json')]:
        if hashlib.sha256((DATA/file).read_text(encoding='utf-8').encode()).hexdigest()!=CATALOG['deepseek-ai']['files'][key][1]:
            raise ValueError('Changed 1214 metadata: '+file)
    with tempfile.TemporaryDirectory(prefix='.prepare1214-',dir=out.parent) as td:
        work=Path(td); pack=work/'pack'
        if raw:
            # Publish both shards together, never leave a visible half model.
            folder=pack/'weights';folder.mkdir(parents=True)
            linked=link_tables(source,folder) if args.share_engram else []
            entry=folder/(provider+('-1214.gguf' if linked else '-1214-00001-of-00002.gguf'))
            if not args.vision:
                from dsv41.vision_1214 import prepare as make_vision
                vdir=pack/'vision'
                make_vision(source,vdir)
                extras+=['--vision',str(vdir)]
                side[vdir/'vision.bin']=((vdir/'vision.bin').stat().st_size,(vdir/'vision.bin').stat().st_mtime_ns)
            if args.draft_from_source:
                draft=pack/'draft';draft.mkdir()
                subprocess.run([sys.executable,'-B',str(ROOT/'tools/dsv41/drafter_pack.py'),
                                '--dir',str(draft),'--source-dir',str(source)],check=True)
                extras+=['--drafter',str(draft/'dspark.json')]
                st=(draft/'dspark.bin').stat()
                side[draft/'dspark.bin']=(st.st_size,st.st_mtime_ns)
            convert_raw(source,provider,entry,args.toolkit.resolve() if args.toolkit else None,shared=bool(linked))
            if linked:extras.append('--shared-engram-1214')
            names=[entry.name] if linked else [entry.name,entry.name.replace('00001','00002')]
        else:
            folder=source;names=list(sorted(required))
        cmd=[sys.executable,'-B',str(ROOT/'tools/dsv41/pack_gguf.py'),'--model',str(folder),
             '--out',str(pack),'--chat-template',str(DATA/'deepseek1214.jinja'),
             '--config-json',str(DATA/'deepseek1214-config.json'),'--explicit-sidecars',
             '--shards',*names,*extras]
        if raw:cmd.append('--raw-engram')
        subprocess.run(cmd,check=True)
        unchanged({**stamps,**side})
        receipt(pack,CATALOG[provider],set(side)|{folder/n for n in names}|(set(linked) if raw else set()))
        model=ds.inspect_pack(pack)
        engine=ROOT/'engine-dsv41'/'strata-dsv41.exe'
        if engine.is_file() and sys.platform=='win32':
            check_native_index(engine,pack)
        if (raw or args.vision) and not model['vision_available']:raise ValueError('Vision tower incomplete')
        if (args.draft_from_source or args.dspark) and not model['dspark_available']:raise ValueError('Drafter incomplete')
        if raw:
            index=pack/'ds4.txt'
            text=index.read_text(encoding='utf-8')
            if 'model_dir '+str(folder) not in text:raise ValueError('Unexpected native model directory')
            index.write_text(text.replace('model_dir '+str(folder),'model_dir '+str(out/'weights')),encoding='utf-8')
            meta=pack/'deepseek-source.json'
            entry=json.loads(meta.read_bytes());entry['index']=ds.pack_digest(pack)
            meta.write_text(json.dumps(entry,indent=2),encoding='utf-8')
        if out.exists():raise FileExistsError(out)
        pack.rename(out)
    print(ds.inspect_pack(out)['model_name'],out)


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--source',type=Path,required=True)
    ap.add_argument('--out',type=Path,required=True)
    ap.add_argument('--provider',choices=sorted(CATALOG),required=True)
    ap.add_argument('--quant',help='e.g. Maya-XS, UD-IQ2_XXS (GGUF only)')
    ap.add_argument('--vision',type=Path,help='Verified Maya 1214 vision folder or Unsloth mmproj GGUF')
    ap.add_argument('--dspark',type=Path,help='Verified Maya 1214 DSpark folder or Unsloth Q8_0 GGUF')
    ap.add_argument('--share-engram',action='store_true',help='Use same-volume hard links for both 1214 Engram tables, saving ~203 GB')
    ap.add_argument('--draft-from-source',action='store_true',help='Extract an optional DSpark drafter from the verified raw checkpoint')
    ap.add_argument('--toolkit',type=Path,help='Trusted ds1017 checkout for raw sources only')
    ap.add_argument('--check',action='store_true',help='Check only names and byte sizes without writing')
    try:prepare(ap.parse_args())
    except (ValueError,RuntimeError,OSError,ImportError,subprocess.CalledProcessError) as exc:ap.error(str(exc))
