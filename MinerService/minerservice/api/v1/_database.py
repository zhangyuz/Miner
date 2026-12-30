from detonator import make_db_connection
from fastapi import HTTPException
from mongoengine.connection import get_db
from pymongo.database import Database


def miner_db() -> Database:
    """Any failure to connect (pymongo or mongoengine) is a 503. Tests override this dependency."""
    try:
        make_db_connection()
        return get_db()
    except Exception as error:
        raise HTTPException(status_code=503, detail='database unavailable') from error
