"""Idempotent reads and writes of contracts. Callers pass the database explicitly."""
from __future__ import annotations

from collections.abc import Sequence
from typing import TypeVar

from pydantic import BaseModel
from pymongo import UpdateOne
from pymongo.database import Database

from intel.contracts import Item
from intel.store.collections import SPECS

M = TypeVar('M', bound=BaseModel)


def _doc(obj: BaseModel) -> dict:
    return obj.model_dump(mode='python')


def _load(model: type[M], raw: dict) -> M:
    raw.pop('_id', None)
    return model.model_validate(raw)


def upsert(db: Database, obj: BaseModel) -> bool:
    """Write ``obj`` as the document for its key. Returns True if it was inserted."""
    spec = SPECS[type(obj)]
    res = db[spec.name].replace_one(spec.key_filter(obj), _doc(obj), upsert=True)
    return res.upserted_id is not None


def insert_new(db: Database, objs: Sequence[BaseModel]) -> int:
    """Insert objects whose key is not stored yet; existing documents are left untouched."""
    if not objs:
        return 0
    by_collection: dict[str, list[UpdateOne]] = {}
    for obj in objs:
        spec = SPECS[type(obj)]
        by_collection.setdefault(spec.name, []).append(
            UpdateOne(spec.key_filter(obj), {'$setOnInsert': _doc(obj)}, upsert=True))
    return sum(db[name].bulk_write(ops, ordered=False).upserted_count
               for name, ops in by_collection.items())


def save_items(db: Database, items: Sequence[Item]) -> int:
    """Store new items; for stored ones only merge ``list_ids``. Returns the number inserted."""
    if not items:
        return 0
    ops = []
    for item in items:
        doc = _doc(item)
        list_ids = doc.pop('list_ids')
        update = {'$setOnInsert': doc}
        if list_ids:
            update['$addToSet'] = {'list_ids': {'$each': list_ids}}
        else:
            doc['list_ids'] = []
        ops.append(UpdateOne({'item_id': item.item_id}, update, upsert=True))
    return db[SPECS[Item].name].bulk_write(ops, ordered=False).upserted_count


def get(db: Database, model: type[M], /, **key) -> M | None:
    raw = db[SPECS[model].name].find_one(key)
    return None if raw is None else _load(model, raw)


def find(db: Database, model: type[M], filter: dict, sort=None, limit: int = 0) -> list[M]:
    cursor = db[SPECS[model].name].find(filter, sort=sort, limit=limit)
    return [_load(model, raw) for raw in cursor]
