#!/usr/bin/python3
"""Copies the nightly intel backups to the external disk and moves the pictures there. Runs on the host."""
import filecmp
import hashlib
import os
import re
import shutil
import sys
import tarfile
from datetime import datetime, timedelta, timezone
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



def digest(file):
    return hashlib.sha256(file.read()).hexdigest()


def digests(paths):
    found = {}
    for path in paths:
        with open(path, 'rb') as file:
            found[f'{path.parent.name}/{path.name}'] = digest(file)
    return found


def packed_digests(path):
    with tarfile.open(path) as tar:
        return {member.name: digest(tar.extractfile(member)) for member in tar}


def move(pictures, target, name):
    partial = target / 'partial.tar'
    with open(partial, 'wb') as file:
        with tarfile.open(fileobj=file, mode='w') as tar:
            for path in pictures:
                tar.add(path, arcname=f'{path.parent.name}/{path.name}')
        file.flush()
        os.fsync(file.fileno())
    if packed_digests(partial) != digests(pictures):
        sys.exit(f'{name}: the packed pictures differ')
    partial.rename(target / f'{name}.tar')
    for path in pictures:
        path.unlink()
    print(f'{name}: {len(pictures)} pictures moved and compared', flush=True)


def move_pictures(source, target, now):
    target.mkdir(exist_ok=True)
    for day in sorted(source.glob('????-??-??')):
        pictures = sorted(p for p in day.iterdir() if p.suffix != '.part')
        if pictures:
            move(pictures, target, f'{day.name}T{now:%H%M%S}')
        if day.name < f'{now - timedelta(days=1):%Y-%m-%d}':
            shutil.rmtree(day)


if __name__ == '__main__':
    BACKUPS, DISK = Path.home() / 'miner-data/backups/intel', Path('/Volumes/Data/miner')
    mirror(BACKUPS, DISK / 'backup')
    move_pictures(BACKUPS / 'pictures', DISK / 'pictures', datetime.now(timezone.utc))
