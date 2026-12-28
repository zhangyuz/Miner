from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.contracts import Source
from intel.originals import Original, Reading
from intel.store.collections import SPECS
from intel.store.repo import insert_new

LONGEST_PAUSE = timedelta(hours=1)
_IDENTITY = ('item_id', 'part', 'source_key')

_log = logging.getLogger(__name__)


def _version(original: Original) -> str:
    return hashlib.sha256(f'{original.title}\0{original.text}'.encode(errors='surrogatepass')).hexdigest()[:16]


def _newest(db: Database, filter: dict) -> Iterator[Original]:
    for group in db[SPECS[Original].name].aggregate([
            {'$match': filter}, {'$sort': {'fetched_at': 1}},
            {'$group': {'_id': {name: f'${name}' for name in _IDENTITY}, 'newest': {'$last': '$$ROOT'}}},
            {'$sort': {'newest.fetched_at': 1}}, {'$unset': 'newest._id'}]):
        yield Original.model_validate(group['newest'])


def save_originals(db: Database, originals: Sequence[Original]) -> int:
    def identity(original: Original) -> tuple[str, ...]:
        return tuple(getattr(original, name) for name in _IDENTITY)
    known = {identity(o): o.version for o in _newest(db, {'item_id': {'$in': [o.item_id for o in originals]}})}
    versioned = [o.model_copy(update={'version': _version(o)}) for o in originals]
    first = {identity(o): o for o in reversed(versioned)}
    for other in versioned:
        if other.version != first[identity(other)].version:
            _log.warning('%s of %s: not kept, an entry before it has the same id', other.item_id, other.source_key)
    return insert_new(db, [o for key, o in first.items() if known.get(key) != o.version])


def originals_as_of(db: Database, at: datetime, after: datetime = datetime.min) -> Iterator[Original]:
    """What had been fetched by then; the stated publication time is no proof that a text was known."""
    return _newest(db, {'fetched_at': {'$gt': after, '$lte': at}})


def record_reading(db: Database, source: Source, at: datetime, complete: bool = True) -> None:
    pause = max(LONGEST_PAUSE, 2 * timedelta(minutes=source.fetch_minutes or 0))
    if not complete or not db[SPECS[Reading].name].find_one_and_update(
            {'source_key': source.key, 'until': {'$gte': at - pause}}, {'$max': {'until': at}}, sort=[('since', -1)]):
        insert_new(db, [Reading(source_key=source.key, since=at, until=at)])
