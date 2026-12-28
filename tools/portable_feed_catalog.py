"""Authenticated Windows engine catalogue. No downloads, no model installation at import."""
from __future__ import annotations
import datetime as dt
import json
import hashlib
import re
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
SOURCE = 'https://github.com/Niko1221/Strata/releases/download/'
TAG = 'v0.2.26'
SHA = re.compile(r'[a-f0-9]{64}')
VERSION = re.compile(r'[0-9]+(?:\.[0-9]+){2,3}')
IDENTITY = {'glimmer': 'strata-glimmer', 'engine': 'strata-engine', 'dsv41': 'strata-dsv41', 'q4_lite': 'strata-q4-lite',
            'ling32': 'strata-ling32', 'inkling2': 'strata-inkling', 'hy4': 'strata-hy4'}


# From v0.2.34 the signed feed carries two generations of some Q4 builds.
# For a mixed feed keep the exact archive reviewed for T8, independent of
# feed order. A higher Control floor alone does not certify SQV1 support.
_REVIEWED_Q4 = {
    ('q4_lite', 'cuda', 'cuda12'): '54c7c99d548f90021e8a748838bc98f1cebdd483348ece4e32679f1a0b9915d5',
    ('q4_lite', 'cuda', 'cuda13'): 'b0c3e95ac45bc3dd25aa7139e426fb53cc9fbbe9b3ca7d05f73c95d927d90425',
    ('q4_lite', 'sycl', ''): 'b823e518d0bb9fc8d43ddf9e453036146b7aa3ef18205f92ab420661237b563a',
}


# The signed 0.2.44 catalogue also carries a newer, unversioned-runtime
# Intel package. It is not a drop-in replacement for T8's reviewed Q4 reader.
_Q4_SYCL_0194 = 'b61c89ad31f5b68e8170c7cf06fb3651401c8f873253e11657354338c39efd45'


def _one_package(key, items):
    if len(items) == 1:
        return items[0]
    if len(items) == 2 and key in _REVIEWED_Q4:
        def version(row):
            parts = tuple(map(int, row['version'].split('.')))
            return parts + (0,) * (4 - len(parts))
        older, newer = sorted(items, key=version)
        floor = newer.get('min_runtime')
        known_sycl = (key == ('q4_lite', 'sycl', '') and floor is None
                      and newer['version'] == '0.1.94' and newer['sha256'] == _Q4_SYCL_0194)
        if (older['sha256'] == _REVIEWED_Q4[key] and older.get('min_runtime') is None
                and newer['sha256'] != older['sha256'] and version(newer) > version(older)
                and (known_sycl or (isinstance(floor, str) and VERSION.fullmatch(floor)))):
            return older
    raise ValueError('Ambiguous engine '+str(key))


def load_verified(raw, sig, tag, *, minimum_sequence=0, now=None):
    from strata_control import signing
    if len(raw)>4*1024**2 or len(sig)>4096:
        raise ValueError('Oversized signed feed')
    signing.verify_bytes(signing.load_trusted_keys(environ={}), raw, json.loads(sig))
    data = json.loads(raw)
    if (not isinstance(data,dict) or not isinstance(tag,str) or tag[:1]!='v' or not VERSION.fullmatch(tag[1:])
            or data.get('feed')!='strata-updates' or data.get('channel')!='stable' or data.get('schema_version')!=1
            or tag!='v'+str(data.get('app',{}).get('version')) or type(data.get('sequence')) is not int
            or data['sequence'] < minimum_sequence):
        raise ValueError('Wrong stable feed identity or sequence')
    expiry=data.get('expires_at')
    if expiry is not None and dt.datetime.fromisoformat(expiry.replace('Z','+00:00')) <= (now or dt.datetime.now(dt.timezone.utc)):
        raise ValueError('Expired signed feed')
    catalog={}
    for section in ('engine','dsv41','shape_engines'):
        for item in data[section]['packages']:
            if item['platform']!='windows-x86_64':
                continue
            shape=item['shape'] if section=='shape_engines' else section
            # Shape packages may now also be named dsv41. They use a different
            # launch contract; only the dedicated sections supply the existing
            # T8 base and DeepSeek engines. Never alias one to a shape package.
            if section == 'shape_engines' and shape in ('engine', 'dsv41'):
                continue
            # A new family requires a reviewed entrypoint/manifest contract.
            if shape not in IDENTITY:
                continue
            backend=item['backend']; variant=item.get('variant') or ''
            ver=item['version']
            if not VERSION.fullmatch(ver) or backend not in ('cuda','hip','sycl') or not re.fullmatch('[a-z0-9_-]*',variant):
                raise ValueError('Invalid package variant')
            basename=f'{IDENTITY[shape]}-{ver}-windows-x86_64-{backend}'+('-'+variant if variant else '')+'.tar.gz'
            url=item['url']
            if url==basename:
                url=SOURCE+tag+'/'+basename
            if not url.startswith(SOURCE) or not re.fullmatch(r'v[0-9]+(?:\.[0-9]+){2,3}/'+re.escape(basename),url[len(SOURCE):]):
                raise ValueError('Unexpected package origin or identity')
            if (item['format']!='tar.gz' or not SHA.fullmatch(item['sha256']) or not SHA.fullmatch(item['manifest_sha256'])
                    or any(type(item[k]) is not int or item[k]<=0 for k in ('size','installed_bytes'))):
                raise ValueError('Invalid signed package metadata')
            key=(shape,backend,variant)
            row={**item,'url':url,'shape':shape,'name':basename,'source_tag':urlsplit(url).path.split('/')[-2]}
            catalog.setdefault(key, []).append(row)
    return {k: _one_package(k, rows) for k, rows in catalog.items()}


def frozen(root=ROOT):
    data=Path(root)/'data'; lock=json.loads((data/'portable-upstream.lock.json').read_text(encoding='utf-8'))
    tag=lock['stable_tag']
    if not isinstance(tag,str) or not VERSION.fullmatch(tag.removeprefix('v')) or not tag.startswith('v'):raise ValueError('Invalid locked tag')
    d=data/('upstream-'+tag);raw=(d/'strata-feed.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=lock['feed_sha256']:raise ValueError('Locked feed digest differs')
    return load_verified(raw,(d/'strata-feed.json.sig').read_bytes(),tag,minimum_sequence=lock['sequence'])


# A previous signed engine can still start a saved model after an app update.
# These feeds are validation-only; they are never used for new installs.
COMPATIBILITY_FEEDS = {
    'v0.2.31': ('16a9ec40780a95ba131a664d08d490df1fc9cdae60bf602056cc9479bb3aaa25', 156),
    'v0.2.30': ('7f8df825587ae65998cfa433cae0bdcaecb000b2e0d87020d2781e29f1d14bcf', 155),
    'v0.2.26': ('686f8679c94749551dede3e1e80a02c9160ecaa1bb099d2b4efdfbde3ac02fba', 142),
}


def legacy31(root=ROOT):
    tag = 'v0.2.31'
    digest, seq = COMPATIBILITY_FEEDS[tag]
    folder = Path(root)/'data'/('upstream-'+tag)
    raw = (folder/'strata-feed.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('Compatibility feed digest differs')
    return load_verified(raw, (folder/'strata-feed.json.sig').read_bytes(), tag, minimum_sequence=seq)


def saved_component(root, sha256, shape, backend):
    if not isinstance(sha256, str) or not SHA.fullmatch(sha256):
        raise ValueError('Invalid saved engine identity')
    root = Path(root)
    current = frozen(root)
    for item in current.values():
        if (item['sha256'], item['shape'], item['backend']) == (sha256, shape, backend):
            return item
    for tag, (digest, sequence) in COMPATIBILITY_FEEDS.items():
        folder = root/'data'/('upstream-'+tag)
        raw = (folder/'strata-feed.json').read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('Compatibility feed digest differs')
        catalog = load_verified(raw, (folder/'strata-feed.json.sig').read_bytes(), tag, minimum_sequence=sequence)
        for item in catalog.values():
            if (item['sha256'], item['shape'], item['backend']) == (sha256, shape, backend):
                return item
    raise ValueError('Saved engine is not in a trusted T8 feed')


def select(catalog,shape,backend,variant=None,*,arch=None,driver=None):
    """Select one explicit package; never substitute another family or driver build."""
    try: item=catalog[(shape,backend,variant or '')]
    except KeyError: raise ValueError(f'No released Windows component for {shape}/{backend}/{variant or "-"}') from None
    if arch and arch not in item['archs']:
        # NVIDIA cubins support the same major and >= their minor; PTX supports newer CC.
        def cc(v):return (int(v)//10,int(v)%10)
        wanted=cc(arch[3:]) if re.fullmatch(r'sm_[0-9]+',arch) else None
        if not wanted or not any((p.startswith('sm_') and cc(p[3:])[0]==wanted[0] and cc(p[3:])<=wanted)
                                 or (p.startswith('compute_') and cc(p[8:])<=wanted) for p in item['archs']):
            raise ValueError(f'Architecture {arch} is not supported by {item["name"]}')
    if driver and backend=='cuda':
        minimum=(item.get('min_driver') or {}).get('nvidia')
        if minimum and tuple(map(int,driver.split('.')))<tuple(map(int,minimum.split('.'))):
            raise ValueError('NVIDIA driver '+minimum+' or later is required')
    return item
