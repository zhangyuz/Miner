from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import celery
from celery import Celery
from celery.schedules import crontab

from intel.tasks import UtcCrontab

ET = ZoneInfo('America/Toronto')
app = Celery(set_as_current=False)
app.conf.timezone = 'America/Toronto'


def due(schedule_cls, now_utc, last_utc, **fields):
    now_et = now_utc.astimezone(ET)
    sched = schedule_cls(app=app, nowfun=lambda: now_et, **fields)
    return sched.is_due(last_utc.astimezone(ET))[0]


def check():
    for day in (datetime(2026, 12, 14, tzinfo=timezone.utc), datetime(2026, 7, 14, tzinfo=timezone.utc)):
        six = day.replace(hour=6)
        yesterday = six - timedelta(days=1)
        assert due(UtcCrontab, six + timedelta(seconds=30), yesterday, minute=0, hour=6), day
        assert not due(UtcCrontab, six - timedelta(minutes=1), yesterday, minute=0, hour=6), day
        assert not due(UtcCrontab, six + timedelta(minutes=1), six, minute=0, hour=6), day
        six_et = day.replace(tzinfo=None, hour=6).replace(tzinfo=ET).astimezone(timezone.utc)
        assert not due(UtcCrontab, six_et + timedelta(seconds=30), six, minute=0, hour=6), day
        close = day.replace(tzinfo=None, hour=17, minute=15).replace(tzinfo=ET).astimezone(timezone.utc)
        assert due(crontab, close + timedelta(seconds=30), close - timedelta(days=1),
                   minute=15, hour=17), day
        assert not due(crontab, close - timedelta(minutes=1), close - timedelta(days=1),
                       minute=15, hour=17), day
    print('OK', celery.__version__)


if __name__ == '__main__':
    check()
