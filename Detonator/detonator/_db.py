import os
import time
from functools import wraps
from typing import Callable, Mapping, TypeVar

import pymongo.errors
from mongoengine import connect, disconnect, get_connection, get_db
from mongoengine.connection import DEFAULT_CONNECTION_NAME

from ._env import is_prod
from ._log import get_logger

DEF_MONGO_HOST = 'miner-mongodb'
DEF_MONGO_PORT = 27017
DEF_MONGO_DB = 'mongogo'
_logger = get_logger('db')

# Retry configuration for MongoDB operations
MONGO_RETRY_MAX_ATTEMPTS = 3
MONGO_RETRY_BASE_DELAY = 1.0  # seconds
MONGO_RETRY_MAX_DELAY = 10.0  # seconds

T = TypeVar('T')


def resolve_mongo_connection(
        *,
        db: str = DEF_MONGO_DB,
        host: str = DEF_MONGO_HOST,
        port: int = DEF_MONGO_PORT,
        environ: Mapping[str, str] | None = None,
) -> tuple[str, str, int]:
    values = os.environ if environ is None else environ
    runtime_env = values.get("RUNTIME_ENV", "PROD" if is_prod() else "DEV")
    if runtime_env not in {"PROD", "TEST", "DEV"}:
        raise ValueError(f"Unsupported RUNTIME_ENV: {runtime_env}")
    resolved_db = values["MONGO_DB"] if "MONGO_DB" in values else (
        db if runtime_env == "PROD" else "mongogo-test")
    resolved_host = values["MONGO_HOST"] if "MONGO_HOST" in values else (
        host if runtime_env == "PROD" else "localhost")
    raw_port = values["MONGO_PORT"] if "MONGO_PORT" in values else str(port)
    try:
        resolved_port = int(raw_port)
    except ValueError as error:
        raise ValueError("MONGO_PORT must be an integer") from error
    if not resolved_host or not resolved_db:
        raise ValueError("MONGO_HOST and MONGO_DB must be non-empty")
    if not 1 <= resolved_port <= 65535:
        raise ValueError("MONGO_PORT must be between 1 and 65535")
    if runtime_env in {"TEST", "DEV"} and resolved_db == "mongogo":
        raise ValueError("TEST and DEV cannot use mongogo")
    return resolved_db, resolved_host, resolved_port


def close_db_connection(alias: str = DEFAULT_CONNECTION_NAME):
    """
    Close MongoDB connection for the given alias.
    Useful for cleaning up stale connections after forking.
    """
    try:
        disconnect(alias=alias)
        _logger.debug(f'Closed MongoDB connection for alias: {alias}')
    except Exception as e:
        _logger.debug(f'Error closing MongoDB connection for alias {alias}: {e}')


def make_db_connection(db: str = DEF_MONGO_DB, host: str = DEF_MONGO_HOST, port=DEF_MONGO_PORT,
                       alias: str = DEFAULT_CONNECTION_NAME, force_reconnect: bool = False):
    """
    Create or get MongoDB connection. If force_reconnect is True, close existing connection first.
    
    Args:
        db: Database name
        host: MongoDB host
        port: MongoDB port
        alias: Connection alias
        force_reconnect: If True, close existing connection before creating new one
    """
    resolved_db, resolved_host, resolved_port = resolve_mongo_connection(
        db=db, host=host, port=port)

    if force_reconnect:
        close_db_connection(alias=alias)

    if not force_reconnect:
        try:
            conn = get_connection(alias=alias)
            # get_connection() returns a pymongo.MongoClient directly — ping it to verify it's alive
            conn.admin.command('ping')
            if (get_db(alias=alias).name == resolved_db
                    and conn.address == (resolved_host, resolved_port)):
                return  # Connection is healthy and targets the selected database
        except Exception:
            pass

    # Connection doesn't exist, is stale, or targets a different database — reconnect it
    if not force_reconnect:
        close_db_connection(alias=alias)
    _logger.info('Connecting to mongodb database prod: %s', resolved_db == DEF_MONGO_DB)
    connect(
        db=resolved_db,
        host=resolved_host,
        port=resolved_port,
        alias=alias,
        uuidRepresentation='standard',
        # Connection pool size
        maxPoolSize=16,
        minPoolSize=8,
        # Connection timeout settings
        connectTimeoutMS=30000,  # 30 seconds to establish connection
        socketTimeoutMS=60000,  # 60 seconds for socket operations
        serverSelectionTimeoutMS=30000,  # 30 seconds to select server
        # Connection health and lifecycle
        maxIdleTimeMS=300000,  # 5 minutes - close idle connections
        waitQueueTimeoutMS=30000,  # 30 seconds max wait for connection from pool
        # Heartbeat settings for connection health checks
        heartbeatFrequencyMS=10000,  # 10 seconds between heartbeats
        # Retry settings
        retryWrites=True,
        retryReads=True,
    )


def ensure_db_connection(_func=None, *, db: str = DEF_MONGO_DB, host: str = DEF_MONGO_HOST, port=DEF_MONGO_PORT,
                         alias: str = DEFAULT_CONNECTION_NAME):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            make_db_connection(db=db, host=host, port=port, alias=alias)
            return func(*args, **kwargs)
        return wrapper

    if _func is None:
        return decorator
    else:
        return decorator(_func)


def retry_mongo_operation(
    operation: Callable[[], T],
    max_attempts: int = MONGO_RETRY_MAX_ATTEMPTS,
    base_delay: float = MONGO_RETRY_BASE_DELAY,
    max_delay: float = MONGO_RETRY_MAX_DELAY,
    operation_name: str = "MongoDB operation"
) -> T:
    """
    Retry a MongoDB operation with exponential backoff on AutoReconnect and connection errors.

    Args:
        operation: The MongoDB operation to retry (callable that returns T)
        max_attempts: Maximum number of retry attempts (default: 3)
        base_delay: Base delay in seconds for exponential backoff (default: 1.0)
        max_delay: Maximum delay in seconds (default: 10.0)
        operation_name: Name of the operation for logging (default: "MongoDB operation")

    Returns:
        The result of the operation

    Raises:
        The last exception if all retry attempts fail
    """
    last_exception = None

    for attempt in range(1, max_attempts + 1):
        try:
            return operation()
        except (pymongo.errors.AutoReconnect,
                pymongo.errors.ConnectionFailure,
                pymongo.errors.ServerSelectionTimeoutError,
                pymongo.errors.NetworkTimeout) as e:
            last_exception = e

            if attempt < max_attempts:
                # Exponential backoff with jitter
                delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
                _logger.warning(
                    f'{operation_name} failed with {type(e).__name__}: {e}. '
                    f'Retrying in {delay:.2f}s (attempt {attempt}/{max_attempts})'
                )
                time.sleep(delay)

                # Try to refresh the connection
                try:
                    make_db_connection()
                except Exception as conn_err:
                    _logger.warning(
                        f'Failed to refresh MongoDB connection: {conn_err}')
            else:
                _logger.error(
                    f'{operation_name} failed after {max_attempts} attempts. '
                    f'Last error: {type(e).__name__}: {e}'
                )
        except Exception as e:
            # For non-connection errors, don't retry
            _logger.error(
                f'{operation_name} failed with non-retryable error: {type(e).__name__}: {e}')
            raise

    # If we exhausted all retries, raise the last exception
    if last_exception:
        raise last_exception
    else:
        raise RuntimeError(
            f'{operation_name} failed but no exception was captured')
