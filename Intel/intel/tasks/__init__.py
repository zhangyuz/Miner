from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from celery import Task
from celery.schedules import crontab
from celery.utils.time import ffwd

from intel.config import IntelSettings
from intel.tasks import ingest, media, process

WEEKDAYS = 'mon-fri'
WEEKEND = 'sat,sun'


class UtcCrontab(crontab):
    tz = timezone.utc

    def now(self) -> datetime:
        return self.maybe_make_aware(super().now()).astimezone(timezone.utc)

    def remaining_delta(self, last_run_at: datetime, tz=None, ffwd=ffwd):
        last_run_at = self.maybe_make_aware(last_run_at).astimezone(timezone.utc)
        return super().remaining_delta(last_run_at, tz, ffwd)


Schedule = crontab | timedelta


@dataclass(frozen=True)
class Entry:
    name: str
    task: Task
    schedule: Schedule
    expires_s: int


def _minute_field(minutes: int) -> str:
    if minutes > 60:
        raise ValueError(f'a crontab cadence must be at most 60 minutes, got {minutes}')
    return '0' if minutes == 60 else f'*/{minutes}'


def _hours(hours) -> str:
    return ','.join(str(h) for h in hours)


def _every(minutes: int) -> Schedule:
    if minutes < 60 and 60 % minutes == 0:
        return crontab(minute=f'*/{minutes}')
    if minutes % 60 == 0 and 24 % (minutes // 60) == 0:
        return crontab(minute=0, hour=f'*/{minutes // 60}')
    return timedelta(minutes=minutes)


def _at(hhmm: str) -> crontab:
    hour, minute = hhmm.split(':')
    return crontab(hour=int(hour), minute=int(minute), day_of_week=WEEKDAYS)


def _plus(hhmm: str, minutes: int) -> str:
    hour, minute = map(int, hhmm.split(':'))
    total = hour * 60 + minute + minutes
    if total >= 24 * 60:
        raise ValueError(f'{hhmm} + {minutes} min crosses midnight')
    return f'{total // 60:02d}:{total % 60:02d}'


def _daily_utc(hhmm: str) -> UtcCrontab:
    hour, minute = hhmm.split(':')
    return UtcCrontab(hour=int(hour), minute=int(minute))


def _x_entries(settings: IntelSettings, expires) -> list[Entry]:
    c = settings.cadence
    if c.x_peak_start_hour >= c.x_peak_end_hour:
        raise ValueError(f'X peak hours {c.x_peak_start_hour}-{c.x_peak_end_hour} are empty')
    peak = range(c.x_peak_start_hour, c.x_peak_end_hour)
    off = [h for h in range(24) if h not in peak]
    task = ingest.collect_x
    entries = [Entry('intel-x-peak', task, crontab(minute=_minute_field(c.x_peak_minutes),
                                                   hour=_hours(peak), day_of_week=WEEKDAYS),
                     expires(c.x_peak_minutes))]
    off_minute = _minute_field(c.x_offpeak_minutes)
    if off:
        entries.append(Entry('intel-x-offpeak', task, crontab(minute=off_minute, hour=_hours(off),
                                                              day_of_week=WEEKDAYS),
                             expires(c.x_offpeak_minutes)))
    entries.append(Entry('intel-x-weekend', task, crontab(minute=off_minute, day_of_week=WEEKEND),
                         expires(c.x_offpeak_minutes)))
    return entries


def build_schedules(settings: IntelSettings) -> list[Entry]:
    c, r = settings.cadence, settings.runtime

    def expires(minutes: int) -> int:
        return int(minutes * 60 * r.expires_fraction)

    def every(name: str, task: Task, minutes: int) -> Entry:
        return Entry(name, task, _every(minutes), expires(minutes))

    def at(name: str, task: Task, hhmm: str) -> Entry:
        return Entry(name, task, _at(hhmm), r.daily_expires_minutes * 60)

    def evening(name: str, task: Task) -> list[Entry]:
        minutes = settings.after_close.retry_minutes
        return [Entry(name if n == 0 else f'{name}-retry{n}', task, _at(hhmm), expires(minutes))
                for n, hhmm in enumerate(settings.evening_runs())]

    return [
        *_x_entries(settings, expires),
        every('intel-news', ingest.collect_news, c.news_minutes),
        every('intel-youtube', ingest.collect_youtube, c.youtube_minutes),
        every('intel-video-summaries', media.summarize_videos, c.youtube_minutes),
        every('intel-video-speech', media.listen_to_videos, c.youtube_minutes),
        every('intel-enrich', process.enrich, c.enrich_minutes),
        Entry('intel-gdelt', ingest.collect_gdelt, _daily_utc(r.gdelt_time_utc),
              r.daily_expires_minutes * 60),
        every('intel-annotate', process.annotate, c.annotate_minutes),
        every('intel-assign-themes', process.assign_themes, c.assign_minutes),
        every('intel-discover-themes', process.discover_themes, c.discover_minutes),
        every('intel-theme-metrics', process.theme_metrics, r.theme_metrics_minutes),
        every('intel-health', process.check_health, r.health_check_minutes),
        every('intel-discord-posts', process.discord_posts, settings.discord.post_minutes),
        *evening('intel-after-close', process.after_close),
        *evening('intel-grade-calls', process.grade_calls),
        at('intel-premarket-brief', process.premarket_brief, c.brief_time),
        *(at(f'{name}-retry{n}', task, _plus(hhmm, minutes))
          for name, task, hhmm in (('intel-premarket-brief', process.premarket_brief, c.brief_time),
                                   ('intel-close-report', process.close_report, settings.after_close.last_run_time))
          for n, minutes in enumerate(r.brief_retry_minutes, 1)),
    ]


def register_schedules(sender, settings: IntelSettings) -> int:
    entries = build_schedules(settings)
    for e in entries:
        sender.add_periodic_task(e.schedule, e.task.s(), name=e.name, expires=e.expires_s)
    return len(entries)


__all__ = ['Entry', 'UtcCrontab', 'build_schedules', 'ingest', 'media', 'process', 'register_schedules']
