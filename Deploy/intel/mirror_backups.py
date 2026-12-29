#!/usr/bin/python3
"""Copies the nightly intel backups to the external disk and moves the pictures there. Runs on the host."""
import fcntl
import filecmp
import hashlib
import os
import re
import shutil
import sys
import tarfile
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta, timezone
from itertools import filterfalse
from pathlib import Path

NIGHT = re.compile(r'\d{4}-\d{2}-\d{2}')
KEPT_NIGHTS = 14


def nights(folder):
    return {p.name for p in folder.iterdir() if p.is_dir() and NIGHT.fullmatch(p.name)}


def copy(night, target):
    partial = target / 'partial'
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir()
    names = [p.name for p in night.iterdir()]
    for name in names:
        shutil.copyfile(night / name, partial / name)
        with open(partial / name, 'rb') as copied:
            os.fsync(copied.fileno())
    if filecmp.cmpfiles(night, partial, names, shallow=False)[0] != names:
        sys.exit(f'{night.name}: the copy differs')
    partial.rename(target / night.name)
    print(f'{night.name}: {len(names)} files copied and compared', flush=True)


def mirror(source, disk):
    if not disk.is_dir():
        sys.exit('the external disk is not there; nothing copied')
    target = disk / 'intel-nightly'
    target.mkdir(exist_ok=True)
    for name in sorted(nights(source) - nights(target)):
        copy(source / name, target)
    mirrored = sorted(nights(target))
    (source / 'mirrored').write_text('\n'.join(mirrored))
    for name in mirrored[:-KEPT_NIGHTS]:
        if not name.endswith('-01'):
            shutil.rmtree(target / name)


def matches_its_name(name, body):
    return hashlib.sha256(body).hexdigest() == Path(name).stem


@contextmanager
def uncached(path, mode):
    """What is read back comes from the disk and not from memory."""
    with open(path, mode) as file:
        fcntl.fcntl(file.fileno(), fcntl.F_NOCACHE, 1)
        yield file


def flush_disk(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        fcntl.fcntl(descriptor, fcntl.F_FULLFSYNC)
    finally:
        os.close(descriptor)


def packed(path):
    with uncached(path, 'rb') as file, tarfile.open(fileobj=file) as tar:
        return [m.name for m in tar if matches_its_name(m.name, tar.extractfile(m).read())]


def move(pictures, target, name):
    pack, partial = target / f'{name}.tar', target / 'partial.tar'
    if pack.exists():
        sys.exit(f'{pack} is already there')
    names = [f'{path.parent.name}/{path.name}' for path in pictures]
    with uncached(partial, 'wb') as file, tarfile.open(fileobj=file, mode='w') as tar:
        for path, member in zip(pictures, names):
            tar.add(path, arcname=member)
    flush_disk(partial)
    if packed(partial) != names:
        sys.exit(f'{name}: the packed pictures differ')
    partial.rename(pack)
    flush_disk(target)
    for path in pictures:
        path.unlink()
    print(f'{name}: {len(pictures)} pictures moved and compared', flush=True)


def is_picture(path):
    return path.suffix != '.part' and not path.name.startswith('.')


def move_pictures(source, target, now):
    target.mkdir(exist_ok=True)
    for day in sorted(source.glob('????-??-??')):
        found = sorted(filter(is_picture, day.iterdir()))
        whole = [p for p in found if matches_its_name(p.name, p.read_bytes())]
        if whole:
            move(whole, target, f'{day.name}_{now:%Y-%m-%dT%H%M%S}')
        for path in set(found) - set(whole):
            print(f'{path}: damaged, left here', flush=True)
        if day.name < f'{now - timedelta(days=1):%Y-%m-%d}':
            for path in filterfalse(is_picture, list(day.iterdir())):
                path.unlink()
            with suppress(OSError):
                day.rmdir()


@contextmanager
def only_run(source):
    with open(source / 'mirror.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit('another run is at work')
        yield


def main(source, disk):
    with only_run(source):
        mirror(source, disk / 'backup')
        move_pictures(source / 'pictures', disk / 'pictures', datetime.now(timezone.utc))


if __name__ == '__main__':
    main(Path.home() / 'miner-data/backups/intel', Path('/Volumes/Data/miner'))
