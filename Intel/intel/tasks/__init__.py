from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from celery import Celery, Task
from celery.schedules import crontab
from celery.utils.time import ffwd

from intel.config import IntelSettings
from intel.health import CHECK_MINUTES
from intel.tasks import ingest, media, process
from intel.timetable import EVENING_RUN_EVERY, evening_runs, report_tries

GDELT_HOUR_UTC = 6
BACKUP_HOUR_UTC = 7
THEME_METRICS_MINUTES = 60
DISCORD_POST_MINUTES = 5
PICTURES_MINUTES = 10
PAGES_MINUTES = 5
LISTINGS_MINUTES = 720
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


def _at(name: str, task: Task, times: Iterable[str], expires: timedelta = DAILY_EXPIRES,
        days: str = WEEKDAYS) -> Iterator[Entry]:
    for hour, minute in (hhmm.split(':') for hhmm in times):
        yield Entry(f'{name}-{hour}{minute}', task, crontab(hour=int(hour), minute=int(minute), day_of_week=days),
                    expires.total_seconds())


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
    c, evening = settings.cadence, evening_runs(settings.cadence)
    close_retries = [at for at in report_tries('close', c, trading=True) if at not in evening]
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
        Entry('intel-gdelt', ingest.collect_gdelt, UtcCrontab(hour=GDELT_HOUR_UTC, minute=0),
              DAILY_EXPIRES.total_seconds()),
        Entry('intel-backup', media.back_up, UtcCrontab(hour=BACKUP_HOUR_UTC, minute=0),
              BACKUP_EXPIRES.total_seconds()),
        _every('intel-assign-themes', process.assign_themes, c.assign_minutes),
        _every('intel-discover-themes', process.discover_themes, c.discover_minutes),
        _every('intel-theme-metrics', process.theme_metrics, THEME_METRICS_MINUTES),
        _every('intel-health', process.check_health, CHECK_MINUTES),
        _every('intel-discord-posts', process.discord_posts, DISCORD_POST_MINUTES),
        *_at('intel-after-close', process.after_close, evening, EVENING_RUN_EVERY),
        *_at('intel-grade-calls', process.grade_calls, evening, EVENING_RUN_EVERY),
        *_at('intel-premarket-brief', process.premarket_brief, report_tries('premarket', c, trading=True)),
        *_at('intel-close-report', process.close_report, close_retries),
        *_at('intel-day-summary', process.close_report, report_tries('close', c, trading=False), days='*'),
    ]


def register_schedules(sender: Celery, settings: IntelSettings) -> int:
    entries = build_schedules(settings)
    for e in entries:
        sender.add_periodic_task(e.schedule, e.task.s(), name=e.name, expires=e.expires_s)
    return len(entries)


__all__ = ['Entry', 'UtcCrontab', 'build_schedules', 'ingest', 'media', 'process', 'register_schedules']
