from __future__ import annotations

import sys

from celery import Celery
from celery.signals import worker_ready
from detonator import get_logger, is_prod
from minerworkers import app

from intel.config import DEFAULTS
from intel.store import connect_db
from intel.tasks import register_schedules

_logger = get_logger('Intel.runtime')


@worker_ready.connect
def on_worker_ready(**kwargs) -> None:
    connect_db()
    _logger.info('intel indexes ensured')


@app.on_after_configure.connect
def setup_periodic_tasks(sender: Celery, **kwargs) -> None:
    if is_prod() and 'beat' in sys.argv[1:]:
        _logger.info('Registered %d intel periodic tasks', register_schedules(sender, DEFAULTS))


__all__ = ['app']
