from __future__ import annotations

import os
import re
from collections.abc import Callable, Collection, Sequence
from datetime import datetime, timedelta
from time import monotonic

from detonator import get_logger, send_plain_email
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import Alert, AlertKind, StageState, alert_id, utcnow
from intel.llm.quota import spent_this_month
from intel.mail import mail_each, mail_receivers
from intel.market_time import new_york, trade_date, utc_at
from intel.redact import redact_urls
from intel.store import find, get, insert_new, set_fields
from intel.timetable import LAST_EVENING_RUN

STALE_MINUTES = {
    'x': 30, 'news': 30, 'youtube': 360, 'enrich': 60, 'assign_themes': 150, 'discover_themes': 480,
    'discord_posts': 60, 'discord_bot': 30, 'gdelt': 2160, 'theme_metrics': 240, 'video_summaries': 240,
    'video_speech': 240, 'backup': 2160, 'pictures': 240, 'pages': 240, 'listings': 2160}
DAILY_STALE_AFTER = timedelta(minutes=150)
WEEKDAYS, EVERY_DAY = range(5), range(7)
BOT_STAGE, BOT_TOKEN_ENV = 'discord_bot', 'INTEL_DISCORD_BOT_TOKEN'

CHECK_MINUTES = 10
MAIL_BUDGET_S = 120.0
UNSENT_KEPT = timedelta(days=7)
NOTES_MAILED_PER_STAGE_AND_DAY = 5
ERROR_CHARS = 500
BUDGET_MARKS = (80, 100)

Send = Callable[[str, str, list[str]], bool]

_logger = get_logger('Intel.health')


def record_ok(db: Database, name: str, now: datetime | None = None) -> None:
    now = now or utcnow()
    insert_new(db, [StageState(name=name, since=now)])
    set_fields(db, StageState, {'name': name}, last_ok_at=now)


def record_error(db: Database, name: str, error: str, now: datetime | None = None) -> None:
    now = now or utcnow()
    insert_new(db, [StageState(name=name, since=now)])
    set_fields(db, StageState, {'name': name}, last_error=redact_urls(error)[:ERROR_CHARS], last_error_at=now)


def notify(db: Database, ref: str, ref_id: str, subject: str, body: str, now: datetime) -> bool:
    return bool(insert_new(db, [Alert(alert_id=alert_id(AlertKind.HEALTH, ref), kind=AlertKind.HEALTH, ref_id=ref_id,
                                      created_at=now, subject=f'Intel: {subject}', body=body)]))


def send_outbox(db: Database, now: datetime, send: Send = send_plain_email,
                receivers: Sequence[str] | None = None) -> int:
    receivers = mail_receivers() if receivers is None else receivers
    deadline, refused, sent = monotonic() + MAIL_BUDGET_S, set(), 0
    for alert in find(db, Alert, {'kind': AlertKind.HEALTH.value, 'status': {'$ne': 'sent'}, 'subject': {'$ne': ''},
                                  'created_at': {'$gte': now - UNSENT_KEPT}}, sort=[('created_at', 1)]):
        def send_to(receiver: str, mail: Alert = alert) -> bool:
            if receiver in refused or monotonic() >= deadline:
                return False
            ok = send(mail.subject, mail.body, [receiver])
            if not ok:
                refused.add(receiver)
            return ok

        _logger.warning('%s\n%s', alert.subject, alert.body)
        if mail_each(db, alert.alert_id, receivers, send_to):
            set_fields(db, Alert, {'alert_id': alert.alert_id}, status='sent', sent_at=now,
                       channels=['email' if receivers else 'log'])
            sent += 1
    return sent


def _fmt(value: datetime | None) -> str:
    return f'{value:%Y-%m-%d %H:%M} UTC' if value else 'never'


def _state_lines(state: StageState, now: datetime) -> str:
    return (f'Checked: {_fmt(now)}\nLast success: {_fmt(state.last_ok_at)}\n'
            f'Last error: {_fmt(state.last_error_at)} {state.last_error}\n')


def _last_slot(now: datetime, hhmm: str, days: Collection[int]) -> datetime:
    day = new_york(now).date()
    while day.weekday() not in days or utc_at(day, hhmm) + DAILY_STALE_AFTER > now:
        day -= timedelta(days=1)
    return utc_at(day, hhmm)


def _deadlines(settings: IntelSettings, now: datetime) -> dict[str, tuple[datetime, str]]:
    slots = {'after_close': (LAST_EVENING_RUN, WEEKDAYS), 'grade_calls': (LAST_EVENING_RUN, WEEKDAYS),
             'close_report': (LAST_EVENING_RUN, EVERY_DAY), 'premarket_brief': (settings.cadence.brief_time, WEEKDAYS)}
    return {**{name: (now - timedelta(minutes=minutes), f'for more than {minutes} minutes')
               for name, minutes in STALE_MINUTES.items()},
            **{name: (_last_slot(now, hhmm, days), f'since its {hhmm} New York slot')
               for name, (hhmm, days) in slots.items()}}


def expect_stages(db: Database, settings: IntelSettings, now: datetime) -> None:
    insert_new(db, [StageState(name=name, since=now) for name in _deadlines(settings, now) if name != BOT_STAGE])


def check_stale(db: Database, settings: IntelSettings, now: datetime) -> None:
    for name, (deadline, how_long) in _deadlines(settings, now).items():
        state = get(db, StageState, name=name)
        if state is None or (name == BOT_STAGE and not os.environ.get(BOT_TOKEN_ENV, '').strip()):
            continue
        outage = f'{name}:{state.last_ok_at.isoformat() if state.last_ok_at else "never"}'
        if (state.last_ok_at or state.since) < deadline:
            notify(db, outage, f'{name}:down', f'{name} down',
                   f'Stage {name} has had no successful round {how_long}.\n{_state_lines(state, now)}', now)
        else:
            outage = ''
        for past in find(db, Alert, {'kind': AlertKind.HEALTH.value, 'ref_id': f'{name}:down'},
                         sort=[('created_at', 1)]):
            ref = past.alert_id.split(':', 1)[1]
            if ref != outage:
                notify(db, f'{ref}:recovered', f'{name}:up', f'{name} recovered',
                       f'An outage of stage {name} is over.\nReported down: {_fmt(past.created_at)}\n'
                       f'{_state_lines(state, now)}', now)


def check_budget(db: Database, settings: IntelSettings, now: datetime) -> None:
    cap, spent = settings.llm.monthly_usd_cap, spent_this_month(db, now)
    for percent in BUDGET_MARKS:
        if spent >= cap * percent / 100:
            ref = f'llm_budget:{trade_date(now)[:6]}:{percent}'
            notify(db, ref, ref, f'{percent}% of the monthly Claude budget is spent',
                   f'{spent:.2f} of {cap:g} USD are spent this month. At the cap no model is asked until the next '
                   'month: hourly mails and summaries stop, collecting and archiving go on.\n', now)


_PREFIXED_ID = re.compile(r'\b[\w.-]+:[\w.-]+')
_NUMBER = re.compile(r'(?<![A-Za-z_\d])(?<![A-Za-z]-)\d+')


def _without_ids_and_numbers(note: str) -> str:
    return _NUMBER.sub('#', _PREFIXED_ID.sub('<id>', note))[:200]


def note_skipped(db: Database, name: str, notes: Sequence[str], now: datetime | None = None) -> None:
    now = now or utcnow()
    today = f'{name}:skip:{now:%Y-%m-%d}:'
    told = len(find(db, Alert, {'alert_id': {'$regex': '^' + re.escape(alert_id(AlertKind.HEALTH, today))}}))
    for note in notes:
        if told >= NOTES_MAILED_PER_STAGE_AND_DAY:
            _logger.warning('stage %s: not mailed: %s', name, note)
        elif notify(db, today + _without_ids_and_numbers(note), f'{name}:skipped', f'{name} skipped',
                    f'Stage {name} skipped part of its work (the stage still counts as healthy):\n{note}\n'
                    f'First seen today: {_fmt(now)}\nThis note is sent at most once a day.\n', now):
            told += 1
