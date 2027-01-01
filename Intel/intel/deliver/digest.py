from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta

from detonator import send_html_email
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import Alert, AlertKind, RoundResult, alert_id, utcnow
from intel.deliver.heat import HotEvent, Level, hot_events, outlets
from intel.deliver.hourly import Entry, entry_sections, repeated_note, write_entries
from intel.deliver.lists import last_told, tell_lists, views_in
from intel.deliver.mailing import HtmlSend, deliver
from intel.deliver.render import Rendered, Section, day_zh, render, window_zh
from intel.deliver.summary import day_summary
from intel.deliver.told import NEWS_MAILS, ToldLine, all_told, mailed, report_ref
from intel.llm.base import LLMClient
from intel.market_time import new_york, trading_day
from intel.process.alike import Headlines
from intel.sources import author_names
from intel.store import find, insert_new, set_fields
from intel.timetable import hours_of_report

NOT_TRIED_AGAIN_FOR = timedelta(minutes=10)
AWAKE = range(6, 23)
HOURS_A_MAIL_WITHOUT_TRADING = 2
TOLD_BEFORE = timedelta(days=1)
LONGEST_OUTAGE = timedelta(days=3)
NO_TEXT_NOTE = 'no text from the LLM; tried again later'
NOTHING = 'nothing to tell'


def _report_to_come(mails: Sequence[Alert], settings: IntelSettings, now: datetime) -> bool:
    local, out = new_york(now), {m.ref_id for m in mails}
    return any(report_ref(kind, local.date()) not in out
               and local.hour in hours_of_report(kind, settings.cadence, trading_day(local.date()))
               for kind in ('premarket', 'close'))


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


def _last_hourly_mail(db: Database, now: datetime) -> datetime:
    start = now - LONGEST_OUTAGE
    tried = find(db, Alert, {'kind': AlertKind.DIGEST.value, 'created_at': {'$gte': start, '$lte': now}})
    return max((a.created_at for a in tried if mailed(a)), default=start)


def _told_long_ago(db: Database, events: Sequence[HotEvent], start: datetime) -> list[ToldLine]:
    late = [e.first for e in events if e.late]
    if not late:
        return []
    long_ago = {'$gte': min(late) - TOLD_BEFORE, '$lt': start}
    mails = find(db, Alert, {'kind': {'$in': NEWS_MAILS}, 'created_at': long_ago}, sort=[('created_at', 1)])
    return all_told(db, [m for m in mails if mailed(m)])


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
    since, ref = _last_hourly_mail(db, now), now.isoformat(timespec='seconds')
    start = since - TOLD_BEFORE
    alerts = find(db, Alert, {'kind': {'$in': NEWS_MAILS}, 'created_at': {'$gte': start}}, sort=[('created_at', 1)])
    if not _due(alerts, settings, now):
        return result
    mails = [a for a in alerts if mailed(a)]
    events = hot_events(db, since, now)
    if not _worth_a_mail(events, now):
        return result
    digest = Alert(alert_id=alert_id(AlertKind.DIGEST, ref), kind=AlertKind.DIGEST, ref_id=ref, created_at=now)
    insert_new(db, [digest])
    entries = write_entries(client, headlines, events, _told_long_ago(db, events, start), all_told(db, mails), now)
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
