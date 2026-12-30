from celery import Celery
from celery.schedules import crontab
from minerworkers import PeriodicJob, add_periodic_jobs, app

from ._market_valuation_scraper import MarketValuationScraper
from ._version import __version__
from .tasks import resync_us_market_pe_task, update_market_pe_task

__all__ = [
    '__version__',
    'MarketValuationScraper'
]

app.autodiscover_tasks(['browserscraper'], force=True)


@app.on_after_configure.connect
def setup_periodic_tasks(sender: Celery, **_):
    add_periodic_jobs(
        sender,
        PeriodicJob('update-market-pe-daily', crontab(minute=5), update_market_pe_task, expires=600),
        PeriodicJob('resync-us-market-pe-sunday-0620', crontab(day_of_week='sun', hour=6, minute=20),
                    resync_us_market_pe_task, expires=3600),
    )
