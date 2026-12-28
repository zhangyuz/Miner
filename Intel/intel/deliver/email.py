from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from functools import cache, partial
from typing import Literal

from detonator import send_html_email
from pymongo.database import Database

from intel.config import LAST_EVENING_RUN, IntelSettings
from intel.contracts import Alert, AlertKind, Brief, Item, RoundResult, alert_id, utcnow
from intel.deliver.brief import collect, distinct, evidence, shared_tickers
from intel.deliver.mailing import (EMAIL_CHANNEL, LOG_CHANNEL, REACHED_SOME, HtmlSend, finished_or_running, mail_once,
                                   send)
from intel.deliver.narrative import retell
from intel.deliver.render import (TEXT_CHARS, TITLE_CHARS, Rendered, Section, cut, day_zh, render, tickers_line,
                                  time_et, window_zh)
from intel.deliver.summary import day_summary
from intel.llm.base import LLMClient
from intel.mail import mail_each, mail_receivers
from intel.market_time import new_york, previous_weekday, utc_at
from intel.process.breaking import BreakingPayload
from intel.process.stories import author_key
from intel.scoring.daily import scored_dates
from intel.store import get, upsert

log = logging.getLogger(__name__)

BriefKind = Literal['premarket', 'close']

RETRY_MINUTES = (30, 60)
LATE_BY = timedelta(minutes=RETRY_MINUTES[-1] + 60)
ITEMS_PER_ALERT = 3

NARRATIVE_NOTE = 'email: no short headlines from the LLM; the collected texts are used'
OUTSIDE_WINDOW_NOTE = 'email: run outside its send window; nothing sent or claimed'

_LABEL = {'premarket': '盘前简报', 'close': '收盘日报'}
_TRIGGER_ZH = {'authors': '多位作者', 'flash': '单条快讯'}


def _headline(item: Item) -> str:
    return item.title.strip() or item.text


def render_breaking(payload: BreakingPayload, summary: Section | None = None) -> Rendered:
    story = payload.story
    alone = len({author_key(i) for i in payload.items}) == 1
    sure = '未确认' if not story.breaking_confirmed_at else '单一来源' if alone else '已确认'
    facts = (('发生什么', cut(story.breaking_what, TEXT_CHARS)), ('为何重要', cut(story.breaking_reason, TEXT_CHARS)),
             ('相关股票', tickers_line(shared_tickers(payload.items))))
    posts = distinct(payload.items, _headline)[:ITEMS_PER_ALERT]
    sources = tuple(evidence(payload.names[i.item_id], i.published_at, cut(_headline(i), TITLE_CHARS), i.url)
                    for i in posts)
    return render(story.title_zh, time_et(payload.at),
                  [Section(rows=tuple(f for f in facts if f[1])), Section('来源', sources), *filter(None, [summary])],
                  story.story_id,
                  subject=('【突发】' if story.breaking_confirmed_at else '【突发·未确认】') + story.title_zh,
                  badge=f'突发 · {sure}', note=f'首次 {time_et(story.first_seen)} · {story.author_count} 位作者 · '
                                             f'由{_TRIGGER_ZH[payload.trigger]}触发')


class EmailSender:
    def __init__(self, db: Database, client: LLMClient, sender: HtmlSend = send_html_email):
        self._db, self._sender = db, sender
        self._summary = cache(partial(day_summary, db, client))
        self._receivers = mail_receivers()
        self.channel = EMAIL_CHANNEL if self._receivers else LOG_CHANNEL

    def send(self, payload: BreakingPayload) -> bool:
        if not self._receivers:
            log.warning('no INTEL_MAIL_RECEIVERS; breaking alert logged only:\n%s', render_breaking(payload).text)
            return True
        alert = get(self._db, Alert, alert_id=payload.alert_id)
        if alert is not None and EMAIL_CHANNEL in alert.channels:
            return True
        rendered = render_breaking(payload, self._summary(payload.at))
        return mail_each(self._db, payload.alert_id, self._receivers, lambda to: send(self._sender, rendered, to))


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
    summary = day_summary(db, client, now) if kind == 'close' else None
    if summary:
        sections = [summary, *(s for s in sections if not s.boxed)]
    rendered = render(heading, window_zh(start, now), sections, f'brief:{kind}:{day}')
    upsert(db, Brief(kind=kind, day=day.isoformat(), created_at=now, subject=rendered.subject, text=rendered.text))
    mail_once(db, Alert(alert_id=aid, kind=AlertKind.BRIEF, ref_id=f'{kind}:{day}', created_at=now), rendered, sender,
              result)
    return result
