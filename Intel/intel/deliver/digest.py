from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, time, timedelta

from detonator import send_html_email
from pymongo.database import Database

from intel.config import BRIEF_RETRIES, DAY_SUMMARY_TIME, LAST_EVENING_RUN, IntelSettings
from intel.contracts import Alert, AlertKind, RoundResult, alert_id, utcnow
from intel.deliver.heat import HotEvent, Level, hot_events, outlets
from intel.deliver.hourly import Entry, entry_sections, repeated_note, write_entries
from intel.deliver.lists import last_told, tell_lists, views_in
from intel.deliver.mailing import HtmlSend, deliver
from intel.deliver.render import Rendered, Section, day_zh, render, window_zh
from intel.deliver.summary import day_summary
from intel.deliver.told import NEWS_MAILS, all_told, mailed
from intel.llm.base import LLMClient
from intel.market_time import new_york, trading_day
from intel.process.alike import Headlines
from intel.sources import author_names
from intel.store import find, insert_new, set_fields

NOT_TRIED_AGAIN_FOR = timedelta(minutes=10)
CLOSE_REPORT_AROUND = time(20, 45)
AWAKE = range(6, 23)
HOURS_A_MAIL_WITHOUT_TRADING = 2
TOLD_WITHIN = timedelta(hours=24)
LONGEST_OUTAGE = timedelta(days=3)
NO_TEXT_NOTE = 'no text from the LLM; tried again later'
NOTHING = 'nothing to tell'


def _hours_of_tries(first: str) -> list[int]:
    at = datetime.strptime(first, '%H:%M')
    return [(at + wait).hour for wait in (timedelta(), *BRIEF_RETRIES)]


def _report_to_come(mails: Sequence[Alert], settings: IntelSettings, now: datetime) -> bool:
    local, out = new_york(now), {m.ref_id for m in mails}
    reports = {'premarket': _hours_of_tries(settings.cadence.brief_time),
               'close': [CLOSE_REPORT_AROUND.hour, *_hours_of_tries(LAST_EVENING_RUN)]
               } if trading_day(local.date()) else {'close': _hours_of_tries(DAY_SUMMARY_TIME)}
    return any(f'{kind}:{local.date()}' not in out and local.hour in hours for kind, hours in reports.items())


def _start_of_turn(now: datetime) -> datetime:
    local = new_york(now)
    every = HOURS_A_MAIL_WITHOUT_TRADING if local.hour in AWAKE and not trading_day(local.date()) else 1
    return now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=local.hour % every)


def _due(alerts: Sequence[Alert], settings: IntelSettings, now: datetime) -> bool:
    turn = _start_of_turn(now)
    mails = [a for a in alerts if mailed(a)]
    served = any((a.sent_at or a.created_at) >= turn for a in alerts if a in mails or a.last_error == NOTHING)
    just_tried = any(a.kind == AlertKind.DIGEST and now - a.created_at < NOT_TRIED_AGAIN_FOR
                     for a in alerts if a not in mails)
    return not (served or just_tried or _report_to_come(mails, settings, now))


def _told_since(db: Database, now: datetime) -> datetime:
    """After an outage of more than a day everything since the last hourly mail is still to be told."""
    a_day_ago = now - TOLD_WITHIN
    sent = find(db, Alert, {'kind': AlertKind.DIGEST.value, 'created_at': {'$gte': now - LONGEST_OUTAGE, '$lte': now}})
    return min(a_day_ago, max((a.created_at for a in sent if mailed(a)), default=a_day_ago))


def _worth_a_mail(events: Sequence[HotEvent], now: datetime) -> bool:
    return any(new_york(now).hour in AWAKE or e.level is Level.HOT for e in events)


def _rendered(db: Database, entries: Sequence[Entry], told: int, others: Sequence[Section | None]) -> Rendered:
    now, since = entries[0].event.now, entries[0].event.since
    posts = [p for e in entries for p in e.event.new]
    sections = [*entry_sections(entries, author_names(db, posts)), *others]
    meta = f'{window_zh(since, now)} · {told} 个事件 · {outlets(posts)} 家来源'
    return render(f'新闻速递 · {day_zh(now)} {new_york(now):%H:%M}', meta, list(filter(None, sections)),
                  f'digest:{new_york(now):%Y-%m-%d %H:%M}', note=repeated_note(entries))


def run_digest_round(db: Database, settings: IntelSettings, client: LLMClient, headlines: Headlines,
                     sender: HtmlSend = send_html_email, now: datetime | None = None) -> RoundResult:
    now, result = now or utcnow(), RoundResult()
    start, ref = _told_since(db, now), now.isoformat(timespec='seconds')
    alerts = find(db, Alert, {'kind': {'$in': NEWS_MAILS}, 'created_at': {'$gte': start}}, sort=[('created_at', 1)])
    if not _due(alerts, settings, now):
        return result
    mails = [a for a in alerts if mailed(a)]
    since = max((m.created_at for m in mails if m.kind == AlertKind.DIGEST), default=start)
    events = hot_events(db, since, now)
    if not _worth_a_mail(events, now):
        return result
    digest = Alert(alert_id=alert_id(AlertKind.DIGEST, ref), kind=AlertKind.DIGEST, ref_id=ref, created_at=now)
    insert_new(db, [digest])
    entries = write_entries(client, headlines, events, all_told(db, mails), now)
    news = [e for e in entries if not e.repeated]
    set_fields(db, Alert, {'alert_id': digest.alert_id}, verdicts=[e.verdict for e in entries])
    if not entries:
        result.skip(NO_TEXT_NOTE)
    if not _worth_a_mail([e.event for e in news], now):
        set_fields(db, Alert, {'alert_id': digest.alert_id}, status='failed',
                   last_error=NOTHING if entries else NO_TEXT_NOTE)
        return result
    summary = day_summary(db, client, now, result)
    lists = tell_lists(db, client, since, last_told(mails, start), now, views_in(mails), result)
    set_fields(db, Alert, {'alert_id': digest.alert_id}, body='\n'.join(e.told for e in entries if e.shown),
               views=lists.told)
    deliver(db, digest, _rendered(db, entries, len(news), [*lists.sections, summary]), sender, result)
    return result
