"""Idempotent reads and writes of contracts. Callers pass the database explicitly.

Write paths:
- ``upsert``      whole-document replace (not for append-only specs such as items);
- ``insert_new``  insert if the key is missing, never touch an existing document;
- ``save_items``  insert new items, merge ``list_ids`` into stored ones;
- ``set_fields``  validated ``$set`` of named mutable fields (annotation, story, cursor, ...);
- ``increment``   atomic ``$inc`` of numeric fields, creating the document if missing;
- ``add_to_set``  atomic merge into list fields.
Every write first checks that the collection's unique key index exists (``ensure_indexes``).
"""
from __future__ import annotations

from collections.abc import Sequence
from enum import Enum
from functools import cache
from typing import Annotated, Any, TypeVar

from pydantic import BaseModel, TypeAdapter, ValidationError
from pymongo import UpdateOne
from pymongo.database import Database

from intel.contracts import Item
from intel.store.collections import SPECS, Spec

M = TypeVar('M', bound=BaseModel)

_indexed: set[tuple[str, str, str]] = set()


def _spec(db: Database, model: type[BaseModel]) -> Spec:
    """The model's spec, after checking (once per process) that its key index exists."""
    spec = SPECS[model]
    marker = (repr(db.client.address), db.name, spec.name)
    if marker not in _indexed:
        if spec.key_index_name not in db[spec.name].index_information():
            raise RuntimeError(f'{db.name}.{spec.name} lacks unique index {spec.key_index_name}; '
                               'run intel.store.ensure_indexes first')
        _indexed.add(marker)
    return spec


def _plain(value: Any) -> Any:
    """Enums to their values, recursively, so documents hold plain BSON types."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _doc(obj: BaseModel) -> dict:
    return _plain(obj.model_dump(mode='python'))


def _load(model: type[M], raw: dict) -> M:
    raw.pop('_id', None)
    return model.model_validate(raw)


@cache
def _adapter(model: type[BaseModel], field: str) -> TypeAdapter:
    info = model.model_fields[field]
    if info.metadata:
        return TypeAdapter(Annotated[info.annotation, *info.metadata])
    return TypeAdapter(info.annotation)


def _validated(spec: Spec, fields: dict[str, Any], *, allow_key: bool = False) -> dict[str, Any]:
    out = {}
    for name, value in fields.items():
        if name not in spec.model.model_fields:
            raise ValueError(f'{spec.model.__name__} has no field {name!r}')
        is_key = name in spec.key
        if (is_key and not allow_key) or (name in spec.immutable and not is_key):
            raise ValueError(f'{spec.model.__name__}.{name} cannot be changed')
        adapter = _adapter(spec.model, name)
        try:
            out[name] = _plain(adapter.dump_python(adapter.validate_python(value), mode='python'))
        except ValidationError as exc:
            raise ValueError(f'invalid {spec.model.__name__}.{name}: {exc}') from exc
    return out


def _key(spec: Spec, key: dict[str, Any]) -> dict[str, Any]:
    if set(key) != set(spec.key):
        raise ValueError(f'{spec.model.__name__} key is {spec.key}, got {tuple(key)}')
    return _validated(spec, key, allow_key=True)


def upsert(db: Database, obj: BaseModel) -> bool:
    """Write ``obj`` as the document for its key. Returns True if it was inserted."""
    spec = _spec(db, type(obj))
    if spec.immutable:
        raise ValueError(f'{spec.name} is append-only; use insert_new/save_items/set_fields')
    res = db[spec.name].replace_one(spec.key_filter(obj), _doc(obj), upsert=True)
    return res.upserted_id is not None


def insert_new(db: Database, objs: Sequence[BaseModel]) -> int:
    """Insert objects whose key is not stored yet; existing documents are left untouched."""
    if not objs:
        return 0
    by_collection: dict[str, list[UpdateOne]] = {}
    for obj in objs:
        spec = _spec(db, type(obj))
        by_collection.setdefault(spec.name, []).append(
            UpdateOne(spec.key_filter(obj), {'$setOnInsert': _doc(obj)}, upsert=True))
    return sum(db[name].bulk_write(ops, ordered=False).upserted_count
               for name, ops in by_collection.items())


def save_items(db: Database, items: Sequence[Item]) -> int:
    """Store new items; for stored ones only merge ``list_ids``. Returns the number inserted."""
    if not items:
        return 0
    spec = _spec(db, Item)
    ops = []
    for item in items:
        doc = _doc(item)
        list_ids = doc.pop('list_ids')
        update: dict[str, Any] = {'$setOnInsert': doc}
        if list_ids:
            update['$addToSet'] = {'list_ids': {'$each': list_ids}}
        else:
            doc['list_ids'] = []
        ops.append(UpdateOne({'item_id': item.item_id}, update, upsert=True))
    return db[spec.name].bulk_write(ops, ordered=False).upserted_count


def set_fields(db: Database, model: type[BaseModel], /, key: dict[str, Any], **fields) -> bool:
    """Validated ``$set`` of mutable fields on one stored document. Returns True if it exists.

    Field values are validated one by one; cross-field rules of the model are not re-checked,
    so callers changing related fields set them together and stay consistent.
    """
    spec = _spec(db, model)
    if not fields:
        raise ValueError('set_fields needs at least one field')
    res = db[spec.name].update_one(_key(spec, key), {'$set': _validated(spec, fields)})
    return res.matched_count == 1


def increment(db: Database, model: type[BaseModel], /, key: dict[str, Any], **deltas) -> None:
    """Atomically add ``deltas`` to numeric fields, creating the document if missing."""
    spec = _spec(db, model)
    for name, value in deltas.items():
        if name not in spec.model.model_fields or name in spec.key or name in spec.immutable:
            raise ValueError(f'{spec.model.__name__}.{name} cannot be incremented')
        if spec.model.model_fields[name].annotation not in (int, float) or \
                not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f'{spec.model.__name__}.{name} is not numeric')
    db[spec.name].update_one(_key(spec, key), {'$inc': deltas}, upsert=True)


def add_to_set(db: Database, model: type[BaseModel], /, key: dict[str, Any], **lists) -> bool:
    """Atomically merge values into list fields. Returns True if the document exists."""
    spec = _spec(db, model)
    values = _validated(spec, lists)
    if any(not isinstance(v, list) for v in values.values()):
        raise ValueError('add_to_set only merges into list fields')
    res = db[spec.name].update_one(_key(spec, key),
                                   {'$addToSet': {k: {'$each': v} for k, v in values.items()}})
    return res.matched_count == 1


def get(db: Database, model: type[M], /, **key) -> M | None:
    raw = db[SPECS[model].name].find_one(key)
    return None if raw is None else _load(model, raw)


def find(db: Database, model: type[M], filter: dict, sort=None, limit: int = 0,
         max_time_ms: int | None = None, omit: Sequence[str] = ()) -> list[M]:
    """Past ``max_time_ms`` the server stops and pymongo raises ``ExecutionTimeout``. ``omit``: heavy fields that
    are not read; the objects have their defaults instead, so they must not be written back."""
    cursor = db[SPECS[model].name].find(filter, dict.fromkeys(omit, 0) or None, sort=sort, limit=limit,
                                        max_time_ms=max_time_ms)
    return [_load(model, raw) for raw in cursor]
