from __future__ import annotations

import hashlib
import os
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import DownloadKind, RoundResult, utcnow
from intel.fetch import fetch
from intel.ingest._downloads import Downloader, Refused, round_result
from intel.store import due_urls

PICTURES_DIR = Path('/home/miner/backups/pictures')
PER_ROUND = 200
AT_ONCE = 4
LONGEST_S = 240
MAX_PICTURE_BYTES = 20_000_000
UNFINISHED = '.part'
MOVE_MAY_LAG = timedelta(days=2)
NOT_MOVED_NOTE = 'pictures: some have waited two days for the external disk, or are damaged'


def _original_size(url: str) -> bytes:
    return fetch(url, MAX_PICTURE_BYTES)


def _suffix(body: bytes) -> str:
    if body.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if body.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if body[:4] == b'RIFF' and body[8:12] == b'WEBP':
        return 'webp'
    raise Refused('not a picture')


def _write(folder: Path, body: bytes, name: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    unfinished = folder / f'{uuid.uuid4().hex}{UNFINISHED}'
    with open(unfinished, 'wb') as file:
        file.write(body)
        file.flush()
        os.fsync(file.fileno())
    unfinished.rename(folder / name)


def run_pictures_round(db: Database, _settings: IntelSettings, folder: Path = PICTURES_DIR,
                       get: Callable[[str], bytes] = _original_size, now: datetime | None = None) -> RoundResult:
    now = now or utcnow()
    today = f'{now:%Y-%m-%d}'

    def read(url: str) -> tuple[str, bytes]:
        body = get(f'{url}?name=orig')
        return f'{hashlib.sha256(body).hexdigest()}.{_suffix(body)}', body

    def keep(picture: tuple[str, bytes]) -> dict[str, Any]:
        name, body = picture
        _write(folder / today, body, name)
        return {'path': f'{today}/{name}', 'size': len(body)}

    download = Downloader(db, DownloadKind.PICTURE, read, keep, now, time.monotonic() + LONGEST_S)
    with ThreadPoolExecutor(AT_ONCE) as pool:
        result = round_result(list(pool.map(download, due_urls(db, DownloadKind.PICTURE, now, PER_ROUND))))
    waiting = (p.parent.name for p in folder.glob('????-??-??/[!.]*') if p.suffix != UNFINISHED)
    if any(day <= f'{now - MOVE_MAY_LAG:%Y-%m-%d}' for day in waiting):
        result.skip(NOT_MOVED_NOTE)
    return result
