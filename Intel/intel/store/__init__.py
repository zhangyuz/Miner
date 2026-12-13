"""Mongo storage for intel contracts (Mongo is the source of truth)."""
from pymongo.database import Database

from intel.store.collections import SETTINGS_COLLECTION, SPECS, Spec, ensure_indexes
from intel.store.repo import find, get, insert_new, save_items, upsert


def intel_db() -> Database:
    """The database of the default mongoengine connection (production callers only)."""
    from mongoengine.connection import get_db
    return get_db()


__all__ = ['SETTINGS_COLLECTION', 'SPECS', 'Spec', 'ensure_indexes', 'find', 'get', 'insert_new',
           'intel_db', 'save_items', 'upsert']
