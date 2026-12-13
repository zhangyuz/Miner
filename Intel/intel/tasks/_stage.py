"""The runner behind every intel task: connect, load settings, run one round, record health."""
from __future__ import annotations

from collections.abc import Callable

from detonator import get_logger, make_db_connection
from pymongo.database import Database

from intel.config import DEFAULTS, IntelSettings, load_settings
from intel.contracts import RoundResult
from intel.health import record_error, record_ok
from intel.store import ensure_indexes, intel_db

Round = Callable[[Database, IntelSettings], RoundResult]
After = Callable[[Database, IntelSettings, RoundResult], None]

_logger = get_logger('Intel.tasks')
_indexed = False


class NotWired(NotImplementedError):
    """A placeholder whose lane function the integrator has not connected yet."""


def stage_db() -> Database:
    """The production intel database (mongoengine default connection), indexed once per process."""
    global _indexed  # pylint: disable=global-statement
    make_db_connection()
    db = intel_db()
    if not _indexed:
        ensure_indexes(db)
        _indexed = True
    return db


def run_stage(name: str, fn: Round, *, then: After | None = None, db: Database | None = None,
              settings: IntelSettings | None = None) -> RoundResult | None:
    """Run one round of stage ``name`` and record its health.

    Returns None for an unwired stage (nothing recorded), else the round's result; an exception
    becomes a failed result. ``then`` runs after a recorded round (its errors are only logged).
    """
    limit = (settings or DEFAULTS).runtime.error_chars
    try:
        db = stage_db() if db is None else db
        settings = load_settings(db) if settings is None else settings
        limit = settings.runtime.error_chars
        result = fn(db, settings)
    except NotWired as exc:
        _logger.info('stage %s is not wired yet (%s)', name, exc)
        return None
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception('stage %s failed', name)
        result = RoundResult()
        result.fail(f'{type(exc).__name__}: {exc}')
        if db is not None:
            try:
                record_error(db, name, result.errors[0], limit=limit)
            except Exception:  # pylint: disable=broad-exception-caught
                _logger.exception('could not record the failure of stage %s', name)
        return result
    if result.ok:
        record_ok(db, name)
    else:
        record_error(db, name, '; '.join(result.errors) or 'round failed', limit=limit)
        _logger.warning('stage %s round failed: %s', name, result.errors)
    if then is not None:
        try:
            then(db, settings, result)
        except NotWired as exc:
            _logger.info('follow-up of stage %s is not wired yet (%s)', name, exc)
        except Exception:  # pylint: disable=broad-exception-caught
            _logger.exception('follow-up of stage %s failed', name)
    return result


def outcome(result: RoundResult | None) -> bool | None:
    """Task return value: None when unwired, else whether the round succeeded."""
    return None if result is None else result.ok
