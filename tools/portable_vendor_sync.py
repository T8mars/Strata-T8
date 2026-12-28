"""Produce an isolated review candidate from a signed feed and complete upstream Git tree.

No untrusted application file runs here. All index construction is off-worktree.
Only the final ff-only operation touches the checked-out *candidate* branch.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

LOCK='data/portable-upstream.lock.json'

def cmd(root,*args,env=None,input=None):
    return subprocess.check_output(['git',*args],cwd=root,env=env,input=input)

def g(root,*args,**kw):return cmd(root,*args,**kw).decode().strip()

# The upstream tree is always the unmodified object. Only the reviewed T8
# video integration is allowed to differ, pinned by its own Git tree ID.
VIDEO_OVERLAY = frozenset(('engine/src/program/generate.cpp',
                           'terminal/serve/qwen4_kind.py', 'terminal/serve/server.py'))


def _align_video_anchors(name, incoming, base, t8):
    """Carry two reviewed one-line edits through adjacent upstream changes.

    Do not select a whole side of a conflict. Only normalize unique anchors
    from the old SQV1 patch, then let merge-file reject all other conflicts.
    """
    if name == 'engine/src/program/generate.cpp':
        # Newer upstream initializes the conversation copy stream immediately
        # before READY. Keep that block AND the negotiated, opt-in flags.
        plain = br'std::printf("READY %lld stop hold holdb\n", (long long) o.max_context);'
        marked = (br'std::printf("READY %lld stop hold holdb%s\n", (long long) o.max_context, '
                  br'o.qwen4_temporal ? " qwen4_temporal=1 sqv=1" : "");')
        if (base.count(plain) == incoming.count(plain) == t8.count(marked) == 1
                and marked not in incoming and marked not in base and plain not in t8):
            base = base.replace(plain, marked)
            incoming = incoming.replace(plain, marked)
    elif name == 'terminal/serve/server.py':
        # Only the generation path gained strict cache validation. Leave the
        # new token-count path and every unrelated cache check as upstream wrote it.
        old = b'not (hasattr(self.vision, "all_cached") and self.vision.all_cached(images)):'
        new = b'not self._vision_all_cached(images, strict=True):'
        if (base.count(old) == t8.count(old) == incoming.count(new) == 1
                and b'if temporal or ' + old in t8 and b'if ' + new in incoming
                and new not in base and new not in t8):
            base = base.replace(old, new)
            t8 = t8.replace(old, new)
    return incoming, base, t8


def rebase_video(root, previous, overlay, incoming):
    """Apply the released SQV1 delta by three-way merge, never by replacing upstream files."""
    if previous == overlay:
        return {}
    paths = g(root, 'diff', '--no-renames', '--name-only', previous, overlay).splitlines()
    if not paths or not set(paths) <= VIDEO_OVERLAY:
        raise ValueError('Unexpected file in the T8 video overlay')
    result = {}
    with tempfile.TemporaryDirectory(prefix='strata-video-merge-') as work:
        inputs = [Path(work)/n for n in ('upstream', 'base', 't8')]
        for name in paths:
            versions = []
            for tree in (incoming, previous, overlay):
                if not g(root, 'ls-tree', tree, '--', name).startswith('100644 blob '):
                    raise ValueError('Missing or non-regular video overlay input: '+name)
                versions.append(cmd(root, 'cat-file', 'blob', tree+':'+name))
            for dest, content in zip(inputs, _align_video_anchors(name, *versions)):
                dest.write_bytes(content)
            merge = subprocess.run(['git','merge-file','-p',*inputs],cwd=root,capture_output=True)
            if merge.returncode:
                raise ValueError('T8 video overlay conflict, manual review needed: '+name)
            result[name] = merge.stdout
    return result


def append_candidate(root,base,old,src,stable,tag,raw,sig,*,mode):
    try:from .portable_feed_catalog import load_verified
    except ImportError:from portable_feed_catalog import load_verified
    from check_private_paths import private_paths
    root=Path(root)
    if old.get('schema')!=1 or old.get('source_path')!='vendor/strata' or old['repository']!='Niko1221/Strata':
        raise ValueError('Unexpected vendor namespace')
    installed = g(root,'rev-parse',base+':vendor/strata')
    if installed != old.get('overlay_tree',old['source_tree']):
        raise ValueError('Local vendor tree is not the locked tree')
    if old['source_tree'] != g(root, 'rev-parse', old['source_commit']+'^{tree}'):
        raise ValueError('Upstream tree does not match the locked source')
    if private_paths(root,src):raise ValueError('Upstream includes a private planning path')
    def require_desc(oldid,newid):
        if subprocess.run(['git','merge-base','--is-ancestor',oldid,newid],cwd=root).returncode:
            raise ValueError('Upstream history rewound or diverged; manual review required')
    require_desc(old['stable_commit'],stable)
    require_desc(old['source_commit'],src)
    require_desc(stable,src)
    load_verified(raw,sig,tag,minimum_sequence=old['sequence'])
    sha=hashlib.sha256(raw).hexdigest();feed=json.loads(raw)
    if (old['stable_tag']==tag or feed['sequence']==old['sequence']) and sha!=old['feed_sha256']:
        raise ValueError('Stable tag or feed sequence unexpectedly changed')
    if old['stable_tag']==tag and old['stable_commit']!=stable:raise ValueError('Stable tag moved')
    tree=g(root,'rev-parse',src+'^{tree}')
    lock={**old,'source_commit':src,'source_tree':tree,'stable_tag':tag,'stable_commit':stable,'feed_sha256':sha,'sequence':feed['sequence']}
    merged = rebase_video(root, old['source_tree'], installed, tree)
    if lock==old:return {'changed':False,'upstream_commit':src}
    branch=g(root,'branch','--show-current')
    if not branch.startswith('codex/') or g(root,'status','--porcelain'):
        raise ValueError('Vendor updates require a clean codex/ review branch')
    with tempfile.TemporaryDirectory(prefix='strata-index-') as tmp:
        env={**os.environ,'GIT_INDEX_FILE':str(Path(tmp)/'index')}
        def ix(*a,**kw):return cmd(root,*a,env=env,**kw)
        # Replace the two directory entries, not thousands of index rows.
        # Some Windows Git builds abort in update-index --force-remove on
        # the full tree. Keep sibling blobs, links, modes and subtrees intact.
        def replace_tree(parent, child, replacement):
            rows = ix('ls-tree', '-z', parent).split(b'\0')
            matches = [i for i, row in enumerate(rows)
                       if row.startswith(b'040000 tree ') and row.partition(b'\t')[2] == child]
            if len(matches) != 1:
                raise ValueError('Missing or unexpected vendor directory')
            rows[matches[0]] = b'040000 tree ' + replacement.encode('ascii') + b'\t' + child
            return ix('mktree', '-z', input=b'\0'.join(rows)).decode('ascii').strip()
        vendor = replace_tree(base+':vendor', b'strata', tree)
        ix('read-tree', replace_tree(base, b'vendor', vendor))
        def stage(path,data):
            blob=ix('hash-object','-w','--stdin',input=data).decode().strip()
            ix('update-index','--add','--cacheinfo','100644,'+blob+','+path)
        for name, content in merged.items():
            stage('vendor/strata/'+name, content)
        if merged:
            snapshot=ix('write-tree').decode().strip()
            lock['overlay_tree']=g(root,'rev-parse',snapshot+':vendor/strata')
        stage(LOCK,(json.dumps(lock,indent=2)+'\n').encode())
        # A tracked, edited landing page describes the portable release, not
        # upstream's installers. Refresh only an absent or exact upstream mirror.
        # Compare Git blobs (not checked-out CRLFs). The full new README is
        # always available in vendor/strata/README.md.
        landing = 'README-UPSTREAM.md'
        if (not g(root, 'ls-tree', base, '--', landing)
                or g(root, 'rev-parse', base+':'+landing)
                == g(root, 'rev-parse', installed+':README.md')):
            stage(landing,cmd(root,'show',src+':README.md'))
        for name,body in [('strata-feed.json',raw),('strata-feed.json.sig',sig)]:
            stage('data/upstream-'+tag+'/'+name,body)
        desired=ix('write-tree').decode().strip()
        parents=['-p',base]
        if subprocess.run(['git','merge-base','--is-ancestor',src,base],cwd=root).returncode:parents+=['-p',src]
        commit=g(root,'commit-tree',desired,*parents,'-m','Review upstream '+mode+' '+tag+' at '+src[:12])
    if g(root,'rev-parse','HEAD')!=base or g(root,'status','--porcelain'):raise ValueError('Review branch changed while building candidate')
    # Refuse ignored collisions too (models, local binaries and planning files belong to the user).
    g(root,'merge','--ff-only','--no-overwrite-ignore',commit)
    return {'changed':True,'upstream_commit':src,'candidate':commit}

def fetch_candidate(root,mode):
    import urllib.request
    from sync_upstream import check_idle_checkout
    check_idle_checkout(root)
    if g(root,'status','--porcelain'):raise ValueError('Dirty worktree; refusing upstream synchronization')
    old=json.loads((Path(root)/LOCK).read_text(encoding='utf-8'));base=g(root,'rev-parse','HEAD')
    repo='Niko1221/Strata';release=json.loads(subprocess.check_output(['gh','api','repos/'+repo+'/releases/latest'],timeout=60))
    tag=release['tag_name']
    if not re.fullmatch(r'v[0-9]+(?:\.[0-9]+){2,3}',tag) or release['draft'] or release['prerelease']:raise ValueError('Expected stable tag')
    def get(name):
        a=next(v for v in release['assets'] if v['name']==name)
        u=f'https://github.com/{repo}/releases/download/{tag}/{name}'
        if a['browser_download_url']!=u or not 0<a['size']<=4*1024**2:raise ValueError('Invalid feed asset')
        with urllib.request.urlopen(u,timeout=60) as r:b=r.read(a['size']+1)
        if len(b)!=a['size'] or 'sha256:'+hashlib.sha256(b).hexdigest()!=a['digest']:raise ValueError('Feed asset checksum mismatch')
        return b
    raw=get('strata-feed.json');sig=get('strata-feed.json.sig')
    tagref='refs/t8-review/stable';headref='refs/t8-review/main'
    refs=['+refs/tags/'+tag+':'+tagref]
    if mode=='main':refs+=['+refs/heads/main:'+headref]
    g(root,'fetch','--no-tags','--no-write-fetch-head','https://github.com/'+repo+'.git',*refs)
    stable=g(root,'rev-parse',tagref+'^{commit}');src=g(root,'rev-parse',headref+'^{commit}') if mode=='main' else stable
    return append_candidate(root,base,old,src,stable,tag,raw,sig,mode=mode)
