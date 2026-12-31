from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Literal

from detonator import send_html_email
from pymongo.database import Database

from intel.config import BRIEF_RETRIES, DAY_SUMMARY_TIME, LAST_EVENING_RUN, IntelSettings
from intel.contracts import Alert, AlertKind, Brief, RoundResult, alert_id, utcnow
from intel.deliver.brief import LOOKBACK, collect, told_before
from intel.deliver.desks import DESKS
from intel.deliver.lists import Lists, tell_lists, views_in
from intel.deliver.mailing import REACHED_SOME, HtmlSend, finished_or_running, last_attempt, mail_once
from intel.deliver.narrative import retell
from intel.deliver.render import Section, day_zh, render, window_zh
from intel.deliver.summary import day_summary
from intel.deliver.told import HOT_EVENTS, line_of, mailed, sums_up_the_day, told_briefs
from intel.llm.base import LLMClient
from intel.market_time import new_york, trading_day, utc_at
from intel.scoring.daily import scored_dates
from intel.store import find, get, upsert

log = logging.getLogger(__name__)

BriefKind = Literal['premarket', 'close']

LATE_BY = BRIEF_RETRIES[-1] + timedelta(hours=1)
WAITS_FOR_THE_MODEL_UNTIL = '19:00'
LAST_REPORT_WITHIN = timedelta(days=4)

NARRATIVE_NOTE = 'email: no short headlines from the LLM; the collected texts are used'
OUTSIDE_WINDOW_NOTE = 'email: run outside its send window; nothing sent or claimed'

_LABEL = {'premarket': '盘前简报', 'close': '收盘日报'}
NO_TRADING_LABEL = '每日总结'


def _alert_id(kind: BriefKind, day: date) -> str:
    return alert_id(AlertKind.BRIEF, f'{kind}:{day}')


def _times(kind: BriefKind, settings: IntelSettings, day: date) -> tuple[str, str]:
    if not trading_day(day):
        return DAY_SUMMARY_TIME, DAY_SUMMARY_TIME
    return (settings.cadence.brief_time,) * 2 if kind == 'premarket' else (settings.cadence.after_close_time,
                                                                          LAST_EVENING_RUN)


def _starts_at(kind: BriefKind, settings: IntelSettings, day: date) -> datetime:
    return utc_at(day, _times(kind, settings, day)[0])


def window_start(kind: BriefKind, db: Database, settings: IntelSettings, day: date) -> datetime:
    if kind == 'close' and trading_day(day):
        planned = _starts_at('premarket', settings, day)
    else:
        planned = _starts_at('close', settings, day - timedelta(days=1))
    between = {'$gte': planned - LAST_REPORT_WITHIN, '$lt': _starts_at(kind, settings, day)}
    reports = find(db, Alert, {'kind': AlertKind.BRIEF.value, 'created_at': between}, sort=[('created_at', -1)])
    last = next(filter(mailed, reports), None)
    if last is None:
        return planned
    return min([last.sent_at or last_attempt(last), *(u.at for u in last.updates if u.text == REACHED_SOME)])


def in_send_window(kind: BriefKind, settings: IntelSettings, now: datetime) -> bool:
    day = new_york(now).date()
    first, last = _times(kind, settings, day)
    return (kind == 'close' or trading_day(day)) and utc_at(day, first) <= now <= utc_at(day, last) + LATE_BY


def _waits_for_scoring(kind: BriefKind, db: Database, now: datetime) -> bool:
    day = new_york(now).date()
    return (kind == 'close' and trading_day(day) and now < utc_at(day, LAST_EVENING_RUN)
            and f'{day:%Y%m%d}' not in scored_dates(db))


def _is_due(kind: BriefKind, db: Database, settings: IntelSettings, earlier: Alert | None, now: datetime,
            result: RoundResult) -> bool:
    if not in_send_window(kind, settings, now):
        log.info('%s run at %s is outside its send window; nothing sent', kind, now)
        if trading_day(new_york(now).date()):
            result.skip(OUTSIDE_WINDOW_NOTE)
        return False
    return not finished_or_running(earlier, now) and not _waits_for_scoring(kind, db, now)


def _first_listed(db: Database, earlier: Alert | None, sections: Sequence[Section]) -> dict[str, list[str]]:
    for brief in told_briefs(db, [earlier]) if earlier and earlier.mailed_to else []:
        return {'story_ids': brief.story_ids, 'titles': brief.titles}
    events = [b for s in sections for b in s.blocks if b.ref]
    return {'story_ids': [b.ref for b in events], 'titles': [line_of(b.title, b.tickers) for b in events]}


def _lists(db: Database, client: LLMClient, start: datetime, now: datetime, result: RoundResult) -> Lists:
    reports = find(db, Alert, {'kind': AlertKind.BRIEF.value, 'created_at': {'$gte': start - LOOKBACK, '$lte': start}},
                   sort=[('created_at', 1)])
    return tell_lists(db, client, start, dict.fromkeys(DESKS, start), now, views_in(filter(mailed, reports)), result)


def _in_order(summary: Section | None, sections: Sequence[Section], lists: Lists) -> list[Section]:
    first = [summary, *(s for s in sections if not s.boxed)] if summary else [*sections]
    after_events = 1 + next(n for n, s in enumerate(first) if s.heading == HOT_EVENTS)
    return [*first[:after_events], *lists.sections, *first[after_events:]]


def run_brief(kind: BriefKind, db: Database, settings: IntelSettings, client: LLMClient,
              sender: HtmlSend = send_html_email, now: datetime | None = None) -> RoundResult:
    now, result = now or utcnow(), RoundResult()
    day = new_york(now).date()
    mail = Alert(alert_id=_alert_id(kind, day), kind=AlertKind.BRIEF, ref_id=f'{kind}:{day}', created_at=now)
    earlier = get(db, Alert, alert_id=mail.alert_id)
    if not _is_due(kind, db, settings, earlier, now, result):
        return result
    start = window_start(kind, db, settings, day)
    heading = f'{_LABEL[kind] if trading_day(day) else NO_TRADING_LABEL} · {day_zh(now)}'
    waits = kind == 'close' and now < utc_at(day, WAITS_FOR_THE_MODEL_UNTIL)
    told, summary, sections, lists = told_before(db, start, now), None, [], Lists()
    if sums_up_the_day(mail):
        summary = day_summary(db, client, now, result)
    if not (waits and result.skipped):
        sections, problem = retell(heading, collect(db, settings, told, start, now), told.headlines, client)
        if problem:
            result.skip(f'{NARRATIVE_NOTE}: {problem}')
    if not (waits and result.skipped):
        lists = _lists(db, client, start, now, result)
    if waits and result.skipped:
        log.warning('the close report waits for the model: %s', result.skipped)
        return RoundResult()
    sections = _in_order(summary, sections, lists)
    rendered = render(heading, window_zh(start, now), sections, f'brief:{kind}:{day}')
    upsert(db, Brief(kind=kind, day=day.isoformat(), created_at=now, subject=rendered.subject, text=rendered.text,
                     **_first_listed(db, earlier, sections)))
    mail_once(db, mail.model_copy(update={'views': lists.told}), rendered, sender, result)
    return result
