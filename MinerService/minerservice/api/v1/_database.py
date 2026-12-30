import logging
from collections.abc import Iterator

from detonator import make_db_connection
from fastapi import HTTPException
from mongoengine.connection import ConnectionFailure, get_db
from pymongo.database import Database
from pymongo.errors import PyMongoError

log = logging.getLogger(__name__)


def miner_db() -> Iterator[Database]:
    """The connection is lazy: a database that does not answer shows up in the query of the address."""
    try:
        make_db_connection()
        yield get_db()
    except (ConnectionFailure, PyMongoError) as error:
        log.exception('the database does not answer')
        raise HTTPException(status_code=503, detail='database unavailable') from error
