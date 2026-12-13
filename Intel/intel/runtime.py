"""Celery wiring of the ``miner-intel`` container: the shared app, indexes at start, its own beat.

Loaded only by ``celery --app=intel ...`` (``intel.app`` imports this module lazily), so services
that merely import ``intel.contracts`` never register intel schedules in their own beat.
"""
from __future__ import annotations

from celery import Celery
from celery.signals import worker_ready
from detonator import get_logger, is_prod, make_db_connection
from minerworkers import app

from intel.config import DEFAULTS, IntelSettings, load_settings
from intel.store import ensure_indexes, intel_db
from intel.tasks import register_schedules
from intel.tasks._stage import stage_db

_logger = get_logger('Intel.runtime')


@worker_ready.connect
def on_worker_ready(**kwargs) -> None:
    """Every intel collection has its unique indexes before the first task writes."""
    make_db_connection()
    ensure_indexes(intel_db())
    _logger.info('intel indexes ensured')


def beat_settings() -> IntelSettings:
    """Settings for the schedule table; defaults when Mongo is unreachable or overrides are bad."""
    try:
        return load_settings(stage_db())
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception('could not load intel settings; scheduling with defaults')
        return DEFAULTS


@app.on_after_configure.connect
def setup_periodic_tasks(sender: Celery, **kwargs) -> None:
    """Intel schedules, production only (cadence changes need a container restart)."""
    if not is_prod():
        _logger.info('Skipping intel periodic tasks outside production')
        return
    try:
        count = register_schedules(sender, beat_settings())
    except Exception:  # pylint: disable=broad-exception-caught
        _logger.exception('INTEL SCHEDULES FROM SETTINGS FAILED; scheduling with defaults')
        count = register_schedules(sender, DEFAULTS)
    _logger.info('Registered %d intel periodic tasks', count)


__all__ = ['app']
