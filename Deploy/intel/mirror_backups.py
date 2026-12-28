#!/usr/bin/python3
"""Copies the nightly intel backups to the external disk. Runs on the host, see README.md."""
import filecmp
import os
import re
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

NIGHT = re.compile(r'\d{4}-\d{2}-\d{2}')
KEPT = timedelta(days=14)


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
    newest = max(nights(source), default=None) or sys.exit('there is no backup to copy')
    target = disk / 'intel-nightly'
    target.mkdir(exist_ok=True)
    for name in sorted(nights(source) - nights(target)):
        copy(source / name, target)
    (source / 'mirrored').write_text(newest)
    oldest = f'{date.fromisoformat(newest) - KEPT:%Y-%m-%d}'
    for name in nights(target):
        if name < oldest and not name.endswith('-01'):
            shutil.rmtree(target / name)


if __name__ == '__main__':
    mirror(Path.home() / 'miner-data/backups/intel', Path('/Volumes/Data/miner/backup'))
