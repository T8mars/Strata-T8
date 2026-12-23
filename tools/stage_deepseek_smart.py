"""Offline build helper. Stage only the pinned Windows CUDA 13 component."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import tarfile
import tempfile

if __package__:
    from . import portable_ds_smart as smart
else:
    import portable_ds_smart as smart


def _unpack(archive, folder):
    with Path(archive).open('rb') as stream:
        if hashlib.file_digest(stream, 'sha256').hexdigest() != smart.ARCHIVE_SHA256:
            raise ValueError('Incorrect DeepSeek Smart archive checksum')
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode='r:gz') as tar:
            pending = set(smart.FILES)
            for member in tar:
                if (member.name not in pending or not member.isreg()
                        or member.size != smart.FILES[member.name][0]):
                    raise ValueError('Unexpected Smart component file: ' + member.name)
                pending.remove(member.name)
                with tar.extractfile(member) as src, (folder/member.name).open('xb') as out:
                    shutil.copyfileobj(src, out)
            if pending:
                raise ValueError('Incomplete Smart component')


def stage(source, target):
    """Return a fully verified sibling, never replace an existing backend."""
    target = Path(target).absolute()
    dest = target / smart.FOLDER
    if dest.resolve() != dest or dest.exists() or dest.is_symlink():
        raise ValueError('Smart requires a new unlinked directory')
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target, prefix='.ds-stage-') as scratch:
        folder = Path(scratch)/smart.FOLDER
        (folder/'licenses').mkdir(parents=True)
        if Path(source).is_file():
            _unpack(source, folder)
        else:
            smart.verify_engine(source)
            for entry in smart.FILES:
                shutil.copy2(Path(source)/smart.FOLDER/entry, folder/entry)
        smart.verify_engine(scratch)
        folder.rename(dest)
    return smart.verify_engine(target)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help=smart.ASSET)
    args = parser.parse_args()
    print(stage(args.archive, Path(__file__).resolve().parents[1]/'.portable-build'))
