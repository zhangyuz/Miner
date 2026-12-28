from __future__ import annotations

import os
import sys
from functools import cache

from detonator import is_prod, make_db_connection, resolve_mongo_connection
from mongoengine.connection import get_db
from pymongo.database import Database

from intel.store.collections import ensure_indexes


@cache
def _index_once(name: str) -> None:
    ensure_indexes(get_db())


def connect_db(indexes: bool = True) -> Database:
    make_db_connection()
    db = get_db()
    if indexes:
        _index_once(db.name)
    return db


def connect_for_command(indexes: bool = True) -> Database:
    name, host, port = resolve_mongo_connection()
    print(f'database {name}@{host}:{port}', file=sys.stderr)
    named = 'MONGO_HOST' in os.environ or 'MONGO_PORT' in os.environ
    if port == 27017 and not is_prod() and not named:
        sys.exit('error: port 27017 is the production server: run the command in the intel container, or set '
                 'MONGO_HOST/MONGO_PORT')
    return connect_db(indexes)
