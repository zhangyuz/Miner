#!/usr/bin/python3
"""Copies the nightly intel backups to the external disk. Runs on the host, see README.md."""
import filecmp
import os
import re
import shutil
import sys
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


if __name__ == '__main__':
    mirror(Path.home() / 'miner-data/backups/intel', Path('/Volumes/Data/miner/backup'))
