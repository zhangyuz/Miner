from celery import Celery
from celery.schedules import crontab
from minerworkers import PeriodicJob, add_periodic_jobs, app

from ._version import version
from .tasks import (run_hk_daily_updates_task, run_us_daily_updates_task,
                    settle_us_daily_bars_task)

__all__ = [
    'version'
]

app.autodiscover_tasks(
    ['minerservice', 'minerservice.api.v1', 'marketbreadth'], force=True)


@app.on_after_configure.connect
def setup_periodic_tasks(sender: Celery, **_):
    add_periodic_jobs(
        sender,
        # 17:00, not 16:05: Yahoo's daily bars are still preliminary right after the close (volume
        # short by ~8% within 15 minutes). What is still preliminary at 17:00 is settled the next morning.
        PeriodicJob('us-daily-updates-1700', crontab(hour=17, minute=0, day_of_week='mon-fri'),
                    run_us_daily_updates_task, expires=600),
        PeriodicJob('us-daily-bars-settle-0700', crontab(hour=7, minute=0, day_of_week='tue-sat'),
                    settle_us_daily_bars_task, expires=3600),
        PeriodicJob('hk-daily-updates-0501', crontab(hour=5, minute=1, day_of_week='mon-fri'),
                    run_hk_daily_updates_task, expires=600),
    )
