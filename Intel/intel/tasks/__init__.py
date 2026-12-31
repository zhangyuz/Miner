from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from celery import Celery, Task
from celery.schedules import crontab
from celery.utils.time import ffwd

from intel.config import BRIEF_RETRIES, DAY_SUMMARY_TIME, LAST_EVENING_RUN, IntelSettings
from intel.health import CHECK_MINUTES
from intel.tasks import ingest, media, process

GDELT_TIME_UTC = '06:00'
BACKUP_HOUR_UTC = 7
THEME_METRICS_MINUTES = 60
DISCORD_POST_MINUTES = 5
PICTURES_MINUTES = 10
PAGES_MINUTES = 5
LISTINGS_MINUTES = 720
EVENING_RUN_EVERY = timedelta(minutes=30)
DAILY_EXPIRES = timedelta(minutes=60)
BACKUP_EXPIRES = timedelta(hours=8)
EXPIRES_FRACTION = 0.8

WEEKDAYS, WEEKEND = 'mon-fri', 'sat,sun'


class UtcCrontab(crontab):
    tz = timezone.utc

    def now(self) -> datetime:
        return self.maybe_make_aware(super().now()).astimezone(timezone.utc)

    def remaining_delta(self, last_run_at: datetime, tz=None, ffwd=ffwd):
        return super().remaining_delta(self.maybe_make_aware(last_run_at).astimezone(timezone.utc), tz, ffwd)


@dataclass(frozen=True)
class Entry:
    name: str
    task: Task
    schedule: crontab | timedelta
    expires_s: float


def _every(name: str, task: Task, minutes: int) -> Entry:
    if minutes < 60 and 60 % minutes == 0:
        schedule = crontab(minute=f'*/{minutes}')
    elif minutes % 60 == 0 and 24 % (minutes // 60) == 0:
        schedule = crontab(minute=0, hour=f'*/{minutes // 60}')
    else:
        schedule = timedelta(minutes=minutes)
    return Entry(name, task, schedule, minutes * 60 * EXPIRES_FRACTION)


def _clock(hhmm: str) -> datetime:
    return datetime.strptime(hhmm, '%H:%M')


def _at(name: str, task: Task, at: datetime, expires: timedelta = DAILY_EXPIRES, days: str = WEEKDAYS) -> Entry:
    return Entry(name, task, crontab(hour=at.hour, minute=at.minute, day_of_week=days), expires.total_seconds())


def _evening(name: str, task: Task, first: str) -> Iterator[Entry]:
    at = _clock(first)
    while at < _clock(LAST_EVENING_RUN):
        yield _at(f'{name}-{at:%H%M}', task, at, EVENING_RUN_EVERY)
        at += EVENING_RUN_EVERY
    yield _at(f'{name}-last', task, _clock(LAST_EVENING_RUN), EVENING_RUN_EVERY)


def _x_entries(settings: IntelSettings) -> Iterator[Entry]:
    c = settings.cadence
    peak = range(c.x_peak_start_hour, c.x_peak_end_hour)
    for name, hours, days, minutes in (
            ('peak', peak, WEEKDAYS, c.x_peak_minutes),
            ('offpeak', [h for h in range(24) if h not in peak], WEEKDAYS, c.x_offpeak_minutes),
            ('weekend', range(24), WEEKEND, c.x_offpeak_minutes)):
        if hours:
            at = crontab(minute=f'*/{minutes}' if minutes < 60 else 0, hour=','.join(map(str, hours)), day_of_week=days)
            yield Entry(f'intel-x-{name}', ingest.collect_x, at, minutes * 60 * EXPIRES_FRACTION)


def build_schedules(settings: IntelSettings) -> list[Entry]:
    c, gdelt = settings.cadence, _clock(GDELT_TIME_UTC)
    brief, last, summary = map(_clock, (c.brief_time, LAST_EVENING_RUN, DAY_SUMMARY_TIME))
    return [
        *_x_entries(settings),
        _every('intel-news', ingest.collect_news, c.news_minutes),
        _every('intel-youtube', ingest.collect_youtube, c.youtube_minutes),
        _every('intel-video-summaries', media.summarize_videos, c.youtube_minutes),
        _every('intel-video-speech', media.listen_to_videos, c.youtube_minutes),
        _every('intel-enrich', process.enrich, c.enrich_minutes),
        _every('intel-pages', ingest.collect_pages, PAGES_MINUTES),
        _every('intel-pictures', ingest.collect_pictures, PICTURES_MINUTES),
        _every('intel-listings', ingest.collect_listings, LISTINGS_MINUTES),
        Entry('intel-gdelt', ingest.collect_gdelt, UtcCrontab(hour=gdelt.hour, minute=gdelt.minute),
              DAILY_EXPIRES.total_seconds()),
        Entry('intel-backup', media.back_up, UtcCrontab(hour=BACKUP_HOUR_UTC, minute=0),
              BACKUP_EXPIRES.total_seconds()),
        _every('intel-assign-themes', process.assign_themes, c.assign_minutes),
        _every('intel-discover-themes', process.discover_themes, c.discover_minutes),
        _every('intel-theme-metrics', process.theme_metrics, THEME_METRICS_MINUTES),
        _every('intel-health', process.check_health, CHECK_MINUTES),
        _every('intel-discord-posts', process.discord_posts, DISCORD_POST_MINUTES),
        *_evening('intel-after-close', process.after_close, c.after_close_time),
        *_evening('intel-grade-calls', process.grade_calls, c.after_close_time),
        _at('intel-premarket-brief', process.premarket_brief, brief),
        *(_at(f'intel-premarket-brief-retry{n}', process.premarket_brief, brief + wait)
          for n, wait in enumerate(BRIEF_RETRIES, 1)),
        *(_at(f'intel-close-report-retry{n}', process.close_report, last + wait)
          for n, wait in enumerate(BRIEF_RETRIES, 1)),
        *(_at(f'intel-day-summary{n}', process.close_report, summary + wait, days='*')
          for n, wait in enumerate((timedelta(), *BRIEF_RETRIES))),
    ]


def register_schedules(sender: Celery, settings: IntelSettings) -> int:
    entries = build_schedules(settings)
    for e in entries:
        sender.add_periodic_task(e.schedule, e.task.s(), name=e.name, expires=e.expires_s)
    return len(entries)


__all__ = ['Entry', 'UtcCrontab', 'build_schedules', 'ingest', 'media', 'process', 'register_schedules']
