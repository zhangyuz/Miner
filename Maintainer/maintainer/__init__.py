from celery import Celery
from celery.schedules import crontab
from minerworkers import PeriodicJob, add_periodic_jobs, app

from ._ghpages_maintainer import GhPagesMaintainer
from .tasks import update_gh_pages_task

__all__ = ['GhPagesMaintainer', 'update_gh_pages_task']

app.autodiscover_tasks(packages=['maintainer'])


@app.on_after_configure.connect
def setup_periodic_tasks(sender: Celery, **_):
    add_periodic_jobs(
        sender,
        PeriodicJob('update-gh-pages', crontab(minute=15), update_gh_pages_task, expires=600),
    )
