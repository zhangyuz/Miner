"""The runner behind every intel task: connect, load settings, run one round, record health."""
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
    """A placeholder whose lane function the integrator has not connected yet."""


def hard_time_limit_s(stage: str) -> int:
    return 60 * STAGE_TIME_LIMIT_MINUTES.get(stage, DEFAULT_STAGE_TIME_LIMIT_MINUTES)


def time_limits(stage: str) -> dict[str, int]:
    """Celery task options: the stage's hard limit and a soft limit ``SOFT_TIME_LIMIT_MARGIN_S``
    earlier, so ``run_stage`` records the failure and releases the lease before the kill.

    Module constants, not ``IntelSettings``: Celery reads a task's limits once, when the worker
    starts, so a stored override could never apply to them."""
    hard = hard_time_limit_s(stage)
    return {'time_limit': hard, 'soft_time_limit': hard - SOFT_TIME_LIMIT_MARGIN_S}


def stage_db() -> Database:
    """The production intel database (mongoengine default connection), indexed once per process."""
    global _indexed  # pylint: disable=global-statement
    make_db_connection()
    db = intel_db()
    if not _indexed:
        ensure_indexes(db)
        _indexed = True
    return db


def settings_or_defaults(db: Database) -> IntelSettings:
    """The stored settings, or ``DEFAULTS`` when the override no longer validates: a stale
    override must not stop every stage (the health round mails it, ``check_settings``)."""
    try:
        return load_settings(db)
    except InvalidOverrides:
        _logger.exception('INVALID INTEL SETTINGS OVERRIDE; running on the defaults')
        return DEFAULTS


def _acquire(leases: Leases, name: str, ttl_s: int) -> tuple[bool, str | None]:
    """(run?, token). A lease store that is down does not stop collection: run unguarded."""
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
    """Run one round of stage ``name`` under its lease and record its health.

    The lease lasts the stage's hard time limit: never shorter than the task can run, and a
    task killed at that limit (or by a container restart) blocks its stage no longer.

    Returns None when the stage is unwired or its previous round still runs (nothing recorded),
    else the round's result; an exception becomes a failed result. ``then`` runs after a recorded
    round (its errors are only logged).

    Skipped notes must be stable text (no error messages; ids and numbers are folded out of the
    alert key): each distinct note is mailed once, capped per round (``note_skipped``).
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
    """Run one round and record its health. A failure to announce skipped notes is logged and never
    fails the stage."""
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
    """Task return value: None when unwired, else whether the round succeeded."""
    return None if result is None else result.ok
