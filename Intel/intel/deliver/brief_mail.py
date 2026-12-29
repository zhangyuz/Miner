from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Literal

from detonator import send_html_email
from pymongo.database import Database

from intel.config import LAST_EVENING_RUN, IntelSettings
from intel.contracts import Alert, AlertKind, Brief, RoundResult, alert_id, utcnow
from intel.deliver.brief import collect
from intel.deliver.mailing import REACHED_SOME, HtmlSend, finished_or_running, mail_once
from intel.deliver.narrative import retell
from intel.deliver.render import day_zh, render, window_zh
from intel.deliver.summary import day_summary
from intel.llm.base import LLMClient
from intel.market_time import new_york, previous_weekday, utc_at
from intel.scoring.daily import scored_dates
from intel.store import get, upsert

log = logging.getLogger(__name__)

BriefKind = Literal['premarket', 'close']

RETRY_MINUTES = (30, 60)
LATE_BY = timedelta(minutes=RETRY_MINUTES[-1] + 60)

NARRATIVE_NOTE = 'email: no short headlines from the LLM; the collected texts are used'
OUTSIDE_WINDOW_NOTE = 'email: run outside its send window; nothing sent or claimed'

_LABEL = {'premarket': '盘前简报', 'close': '收盘日报'}


def _alert_id(kind: BriefKind, day: date) -> str:
    return alert_id(AlertKind.BRIEF, f'{kind}:{day}')


def window_start(kind: BriefKind, db: Database, settings: IntelSettings, day: date) -> datetime:
    before, day, planned = (('premarket', day, settings.cadence.brief_time) if kind == 'close' else
                            ('close', previous_weekday(day), settings.cadence.after_close_time))
    mail = get(db, Alert, alert_id=_alert_id(before, day))
    if mail is None or mail.sent_at is None:
        return utc_at(day, planned)
    return min([mail.sent_at, *(u.at for u in mail.updates if u.text == REACHED_SOME)])


def in_send_window(kind: BriefKind, settings: IntelSettings, now: datetime) -> bool:
    day = new_york(now).date()
    first, last = ((settings.cadence.after_close_time, LAST_EVENING_RUN) if kind == 'close'
                   else (settings.cadence.brief_time,) * 2)
    return day.weekday() < 5 and utc_at(day, first) <= now <= utc_at(day, last) + LATE_BY


def _waits_for_scoring(kind: BriefKind, db: Database, now: datetime) -> bool:
    day = new_york(now).date()
    return kind == 'close' and now < utc_at(day, LAST_EVENING_RUN) and f'{day:%Y%m%d}' not in scored_dates(db)


def run_brief(kind: BriefKind, db: Database, settings: IntelSettings, client: LLMClient,
              sender: HtmlSend = send_html_email, now: datetime | None = None) -> RoundResult:
    now, result = now or utcnow(), RoundResult()
    if not in_send_window(kind, settings, now):
        log.info('%s run at %s is outside its send window; nothing sent', kind, now)
        result.skip(OUTSIDE_WINDOW_NOTE)
        return result
    day = new_york(now).date()
    aid = _alert_id(kind, day)
    if finished_or_running(get(db, Alert, alert_id=aid), now) or _waits_for_scoring(kind, db, now):
        return result
    start = window_start(kind, db, settings, day)
    heading = f'{_LABEL[kind]} · {day_zh(now)}'
    sections, written = retell(heading, collect(db, settings, start, now), client)
    if not written:
        result.skip(NARRATIVE_NOTE)
    summary = day_summary(db, client, now, result) if kind == 'close' else None
    if summary:
        sections = [summary, *(s for s in sections if not s.boxed)]
    rendered = render(heading, window_zh(start, now), sections, f'brief:{kind}:{day}')
    upsert(db, Brief(kind=kind, day=day.isoformat(), created_at=now, subject=rendered.subject, text=rendered.text,
                     story_ids=[b.ref for s in sections for b in s.blocks if b.ref]))
    mail_once(db, Alert(alert_id=aid, kind=AlertKind.BRIEF, ref_id=f'{kind}:{day}', created_at=now), rendered, sender,
              result)
    return result
