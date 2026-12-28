"""Install or inspect an official engine from the locked feed; never acquire weights.

Run as an isolated helper so .26 and the legacy DeepSeek controller cannot import
each other's strata_control package. Installation accepts a local archive.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
TERMINAL=ROOT/'vendor'/'strata'/'terminal'
if __name__ == '__main__':
    sys.path[:0]=[str(TERMINAL),str(ROOT/'tools')]


def hash_file(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def location(root,item):
    root=Path(root)
    if root.is_symlink() or getattr(root,'is_junction',lambda:False)():raise ValueError('Linked engine store')
    return root/(item['name'].removesuffix('.tar.gz')+'-'+item['sha256'][:16])


def verify(folder,item,*,full):
    from strata_control import engine_component as ec, signing
    from portable_feed_catalog import IDENTITY
    manifest=folder/ec.MANIFEST
    if folder.is_symlink() or getattr(folder,'is_junction',lambda:False)() or not manifest.is_file() or hash_file(manifest)!=item['manifest_sha256']:
        raise ValueError('Missing or incorrect signed engine manifest: '+str(folder))
    family=item['shape']; shape=family if family not in ('engine','dsv41') else None
    m=ec.read_manifest(folder,IDENTITY[family] if shape else 'strata-engine')
    for key in ('version','platform','backend','variant','build_id','min_driver','min_runtime'):
        if getattr(m,key)!=item.get(key):raise ValueError('Engine manifest differs from feed: '+key)
    if (m.shape or None)!=shape or set(m.archs)!=set(item['archs']):raise ValueError('Wrong engine geometry or architecture')
    signing.install_component_verifier(signing.load_trusted_keys(environ={}))
    if ec.verify_signature(m,{ec.ENV_REQUIRE_SIGNED:'1'})!='verified':raise ValueError('Unverified engine signature')
    ec.verify(m,full=full)
    return m


def reusable(folder,item):
    if folder.is_symlink() or getattr(folder,'is_junction',lambda:False)():
        raise ValueError('Linked installed engine path')
    if not folder.exists():
        return False
    if not folder.is_dir():
        raise ValueError('The installed engine path is not a directory')
    try:
        verify(folder,item,full=True)
    except (ValueError, FileNotFoundError):
        return False
    return True


def publish_repair(stage,dst):
    # Stay on the same volume. Keep all bytes of the previous directory,
    # including any notes, and put it back if publication does not complete.
    backup=Path(tempfile.mkdtemp(prefix='.damaged-',dir=dst.parent))
    saved=backup/'engine'
    try:
        dst.rename(saved)
        stage.rename(dst)
    except BaseException:
        if saved.exists() and not dst.exists():
            try:
                saved.rename(dst)
            except OSError as error:
                raise RuntimeError(f'Engine repair could not restore the previous location; old files are at {saved}') from error
        if not saved.exists():
            backup.rmdir()
        raise
    print(f'[Strata] Previous engine files retained at {saved}',file=sys.stderr,flush=True)


def install(root,item,archive):
    from strata_control import updater
    root=Path(root);dst=location(root,item)
    root.mkdir(parents=True,exist_ok=True)
    root=root.resolve()
    dst=root/dst.name
    with updater.update_lock(root):
        if reusable(dst,item):
            return dst
        # Check the exact signed archive and unpack in a fresh staging folder
        # before moving the previous installation.
        with tempfile.TemporaryDirectory(prefix='.install-',dir=root) as tmp:
            stage=Path(tmp)/'engine'; file=Path(archive)
            if not file.is_file() or file.stat().st_size!=item['size'] or hash_file(file)!=item['sha256']:
                raise ValueError('Engine archive does not match signed feed')
            updater.extract(file,stage,item['format'],item['installed_bytes'])
            verify(stage,item,full=True)
            if dst.exists():
                if not reusable(dst,item):
                    publish_repair(stage,dst)
            else:
                try:stage.rename(dst)
                except FileExistsError:verify(dst,item,full=True)
    return dst


def main():
    from portable_feed_catalog import frozen,select,saved_component
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['list','verify','install','download'])
    p.add_argument('--store',type=Path,default=ROOT/'optional-engines');p.add_argument('--shape')
    p.add_argument('--backend',default='cuda');p.add_argument('--variant',default='cuda13');p.add_argument('--archive',type=Path)
    p.add_argument('--saved-sha256', help='Verify an already configured signed component, without downloading')
    p.add_argument('--legacy31',action='store_true')
    a=p.parse_args()
    if a.saved_sha256 is not None:
        if a.action!='verify':p.error('--saved-sha256 is for verification only')
        item=saved_component(ROOT,a.saved_sha256,a.shape,a.backend)
        path=location(a.store,item)
        manifest=verify(path,item,full=True)
        print(json.dumps({'directory':str(path),'asset':item['name'],'sha256':item['sha256'],
                          'executables':[name for name,_,_ in manifest.files if name.casefold().endswith('.exe')]}))
        return
    from portable_feed_catalog import legacy31
    c=legacy31() if a.legacy31 else frozen()
    if a.legacy31 and a.shape not in ('engine','hy4'):
        p.error('legacy installer is only for Hy4.0')
    if a.action=='list':print(json.dumps(list(c.values()),indent=2));return
    item=select(c,a.shape,a.backend,a.variant)
    if a.action=='download':
        # 'download' is an explicit user action. Reuse a locally verified component.
        dst=location(a.store,item)
        if reusable(dst,item):
            path=dst
        else:
            from portable_download import download
            cache=a.store/'.downloads'
            if cache.is_symlink() or getattr(cache,'is_junction',lambda:False)():
                raise ValueError('Linked engine download cache')
            archive=cache/item['name']
            print(f"Downloading {item['name']} ({item['size']:,} bytes)",flush=True)
            download(item['url'],archive,item['size'],item['sha256'],workers=4,chunk_mib=16)
            path=install(a.store,item,archive)
    elif a.action=='install':
        if not a.archive:p.error('install requires --archive; no file is downloaded automatically')
        path=install(a.store,item,a.archive)
    else:
        path=location(a.store,item);verify(path,item,full=True)
    print(json.dumps({'directory':str(path),'asset':item['name'],'sha256':item['sha256']}))

if __name__=='__main__':main()
