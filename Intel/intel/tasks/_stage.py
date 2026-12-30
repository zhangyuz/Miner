from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

from celery import Task
from detonator import get_logger
from minerworkers import app
from pymongo.database import Database

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import RoundResult
from intel.health import note_skipped, record_error, record_ok
from intel.store import connect_db
from intel.tasks._lease import Leases, default_leases

Round = Callable[[Database, IntelSettings], RoundResult]
After = Callable[[Database, RoundResult], None]

TIME_LIMIT_MINUTES = {
    'x': 10, 'news': 15, 'youtube': 20, 'gdelt': 90, 'enrich': 20, 'assign_themes': 20,
    'discover_themes': 30, 'theme_metrics': 20, 'after_close': 30, 'grade_calls': 30, 'premarket_brief': 15,
    'close_report': 15, 'health': 5, 'discord_posts': 10, 'video_summaries': 30, 'video_speech': 90,
    'backup': 60, 'pictures': 10, 'pages': 10,
    'listings': 5}
SOFT_LIMIT_MARGIN_S = 60
CHAIN_EXPIRES_S = 600

_logger = get_logger('Intel.tasks')


def late(path: str) -> Callable[..., Any]:
    """``module:function``, imported when called: each worker loads only the libraries of its own stages."""
    module, name = path.split(':')

    def call(*args):
        return getattr(importlib.import_module(module), name)(*args)
    return call


def _acquire(leases: Leases, stage: str) -> tuple[bool, str | None]:
    """The lease lasts as long as the hard time limit: a killed task blocks its stage no longer than it could run."""
    try:
        token = leases.acquire(stage, 60 * TIME_LIMIT_MINUTES[stage])
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception('lease store unavailable; running stage %s without a lease', stage)
        return True, None
    return token is not None, token


def _release(leases: Leases, stage: str, token: str | None) -> None:
    if token is None:
        return
    try:
        leases.release(stage, token)
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception('could not release the lease of stage %s (it expires)', stage)


def _failed(exc: Exception) -> RoundResult:
    result = RoundResult()
    result.fail(f'{type(exc).__name__}: {exc}')
    return result


def _record(db: Database, stage: str, result: RoundResult) -> None:
    if result.ok:
        record_ok(db, stage)
    else:
        record_error(db, stage, '; '.join(result.errors))
        _logger.warning('stage %s round failed: %s', stage, result.errors)
    if result.skipped:
        _logger.info('stage %s skipped: %s', stage, result.skipped)
        note_skipped(db, stage, result.skipped)


def run_stage(stage: str, fn: Round, then: After | None = None, db: Database | None = None,
              settings: IntelSettings = DEFAULTS, leases: Leases | None = None) -> RoundResult | None:
    leases = default_leases() if leases is None else leases
    run, token = _acquire(leases, stage)
    if not run:
        _logger.info('stage %s skipped: its previous round is still running', stage)
        return None
    try:
        db = connect_db() if db is None else db
        try:
            result = fn(db, settings)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            _logger.exception('stage %s failed', stage)
            result, then = _failed(exc), None
        _record(db, stage, result)
        if then is not None:
            then(db, result)
        return result
    except Exception as exc:  # pylint: disable=broad-exception-caught
        _logger.exception('stage %s: the database or a follow-up failed', stage)
        return _failed(exc)
    finally:
        _release(leases, stage, token)


def stage_task(name: str, stage: str, fn: Round, then: After | None = None) -> Task:
    hard = 60 * TIME_LIMIT_MINUTES[stage]

    @app.task(name=f'intel.tasks.{name}', ignore_result=True, time_limit=hard,
              soft_time_limit=hard - SOFT_LIMIT_MARGIN_S)
    def run() -> bool | None:
        result = run_stage(stage, fn, then)
        return None if result is None else result.ok
    return run


def chain(task: Task) -> None:
    task.apply_async(expires=CHAIN_EXPIRES_S)
