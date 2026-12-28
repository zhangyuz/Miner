from __future__ import annotations

from collections.abc import Callable

from detonator import get_logger, make_db_connection
from pymongo.database import Database

from intel.config import DEFAULTS, IntelSettings, InvalidOverrides, load_settings
from intel.config.defaults import (DEFAULT_STAGE_TIME_LIMIT_MINUTES, SOFT_TIME_LIMIT_MARGIN_S,
                                   STAGE_TIME_LIMIT_MINUTES)
from intel.contracts import RoundResult
from intel.health import note_skipped, record_error, record_ok
from intel.store import ensure_indexes, intel_db
from intel.tasks._env import with_env_paths
from intel.tasks._lease import Leases, default_leases

Round = Callable[[Database, IntelSettings], RoundResult]
After = Callable[[Database, IntelSettings, RoundResult], None]

_logger = get_logger('Intel.tasks')
_indexed = False


class NotWired(NotImplementedError):
    pass


def hard_time_limit_s(stage: str) -> int:
    return 60 * STAGE_TIME_LIMIT_MINUTES.get(stage, DEFAULT_STAGE_TIME_LIMIT_MINUTES)


def time_limits(stage: str) -> dict[str, int]:
    """Constants, not settings: Celery reads the limits once, when the worker starts."""
    hard = hard_time_limit_s(stage)
    return {'time_limit': hard, 'soft_time_limit': hard - SOFT_TIME_LIMIT_MARGIN_S}


def stage_db() -> Database:
    global _indexed  # pylint: disable=global-statement
    make_db_connection()
    db = intel_db()
    if not _indexed:
        ensure_indexes(db)
        _indexed = True
    return db


def settings_or_defaults(db: Database) -> IntelSettings:
    try:
        return load_settings(db)
    except InvalidOverrides:
        _logger.exception('INVALID INTEL SETTINGS OVERRIDE; running on the defaults')
        return DEFAULTS


def _acquire(leases: Leases, name: str, ttl_s: int) -> tuple[bool, str | None]:
    try:
        token = leases.acquire(name, ttl_s)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception('lease store unavailable; running stage %s without a lease', name)
        return True, None
    return token is not None, token


def _release(leases: Leases, name: str, token: str | None) -> None:
    if token is None:
        return
    try:
        leases.release(name, token)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception('could not release the lease of stage %s (it expires)', name)


def run_stage(name: str, fn: Round, *, then: After | None = None, db: Database | None = None,
              settings: IntelSettings | None = None,
              leases: Leases | None = None) -> RoundResult | None:
    """The lease lasts as long as the hard time limit, so a killed task blocks its stage no longer than it could have
    run.
    """
    leases = default_leases() if leases is None else leases
    try:
        db = stage_db() if db is None else db
        settings = with_env_paths(settings_or_defaults(db) if settings is None else settings)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return _failed(name, exc, db, (settings or DEFAULTS).runtime.error_chars)
    run, token = _acquire(leases, name, hard_time_limit_s(name))
    if not run:
        _logger.info('stage %s skipped: its previous round is still running', name)
        return None
    try:
        return _run_round(name, fn, then, db, settings)
    finally:
        _release(leases, name, token)


def _failed(name: str, exc: Exception, db: Database | None, limit: int) -> RoundResult:
    _logger.exception('stage %s failed', name)
    result = RoundResult()
    result.fail(f'{type(exc).__name__}: {exc}')
    if db is not None:
        try:
            record_error(db, name, result.errors[0], limit=limit)
        except Exception:  # pylint: disable=broad-exception-caught
            _logger.exception('could not record the failure of stage %s', name)
    return result


def _run_round(name: str, fn: Round, then: After | None, db: Database,
               settings: IntelSettings) -> RoundResult | None:
    limit = settings.runtime.error_chars
    try:
        result = fn(db, settings)
    except NotWired as exc:
        _logger.info('stage %s is not wired yet (%s)', name, exc)
        return None
    except Exception as exc:  # pylint: disable=broad-exception-caught
        return _failed(name, exc, db, limit)
    if result.ok:
        record_ok(db, name)
    else:
        record_error(db, name, '; '.join(result.errors) or 'round failed', limit=limit)
        _logger.warning('stage %s round failed: %s', name, result.errors)
    if result.skipped:
        _logger.info('stage %s skipped: %s', name, result.skipped)
        try:
            note_skipped(db, settings, name, result.skipped)
        except Exception:  # pylint: disable=broad-exception-caught
            _logger.exception('could not announce the skipped notes of stage %s', name)
    if then is not None:
        try:
            then(db, settings, result)
        except NotWired as exc:
            _logger.info('follow-up of stage %s is not wired yet (%s)', name, exc)
        except Exception:  # pylint: disable=broad-exception-caught
            _logger.exception('follow-up of stage %s failed', name)
    return result


def outcome(result: RoundResult | None) -> bool | None:
    return None if result is None else result.ok
