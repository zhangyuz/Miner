from __future__ import annotations

import gzip
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path

import bson
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import RoundResult, utcnow
from intel.store import SPECS

BACKUP_DIR = Path('/home/miner/backups')
KEPT_DAYS = 14
REPLACED = '.replaced'
MIRRORED, MIRROR_MAY_LAG = 'mirrored', timedelta(days=2)
NOT_MIRRORED_NOTE = 'backup: the external disk has had no new copy for more than two days'
_NIGHT = re.compile(r'\d{4}-\d{2}-\d{2}')


def _documents_in(path: Path) -> int:
    with gzip.open(path) as file:
        return sum(1 for _ in bson.decode_file_iter(file))


def _copy(db: Database, name: str, folder: Path) -> int:
    path, written = folder / f'{name}.bson.gz', 0
    with gzip.open(path, 'wb') as file:
        for document in db[name].find({}, batch_size=500):
            file.write(bson.encode(document))
            written += 1
    if (found := _documents_in(path)) != written:
        raise ValueError(f'backup of {name}: {found} of {written} documents can be read back')
    return written


def _remove_old(folder: Path, now: datetime) -> None:
    oldest = f'{now - timedelta(days=KEPT_DAYS):%Y-%m-%d}'
    for night in folder.iterdir():
        if night.is_dir() and _NIGHT.fullmatch(night.name) and night.name < oldest and not night.name.endswith('-01'):
            shutil.rmtree(night)


def _settle_replaced(folder: Path) -> None:
    for aside in folder.glob(f'*{REPLACED}'):
        night = aside.with_suffix('')
        if night.exists():
            shutil.rmtree(aside)
        else:
            aside.rename(night)


def _mirrored(folder: Path) -> str:
    noted = folder / MIRRORED
    return noted.read_text() if noted.exists() else ''


def run_backup_round(db: Database, _settings: IntelSettings, folder: Path = BACKUP_DIR,
                     now: datetime | None = None) -> RoundResult:
    now = now or utcnow()
    night, unfinished = folder / f'{now:%Y-%m-%d}', folder / 'unfinished'
    shutil.rmtree(unfinished, ignore_errors=True)
    unfinished.mkdir()
    _settle_replaced(folder)
    try:
        result = RoundResult(saved=sum(_copy(db, spec.name, unfinished) for spec in SPECS.values()))
        if night.exists():
            night.rename(folder / f'{night.name}{REPLACED}')
        unfinished.rename(night)
    finally:
        shutil.rmtree(unfinished, ignore_errors=True)
        _settle_replaced(folder)
    _remove_old(folder, now)
    if _mirrored(folder) < f'{now - MIRROR_MAY_LAG:%Y-%m-%d}':
        result.skip(NOT_MIRRORED_NOTE)
    return result
