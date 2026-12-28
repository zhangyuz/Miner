from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Literal

from detonator import send_html_email
from pymongo.database import Database

from intel.config import LAST_EVENING_RUN, IntelSettings
from intel.contracts import Alert, AlertKind, AlertUpdate, Brief, RoundResult, alert_id, utcnow
from intel.deliver.brief import collect, evidence
from intel.deliver.narrative import narrative
from intel.deliver.render import TEXT_CHARS, Rendered, Section, cut, kinds_zh, render, tickers_line, time_et
from intel.llm.base import LLMClient
from intel.mail import mail_each, mail_receivers, receiver_mark
from intel.market_time import new_york, previous_weekday, utc_at
from intel.process.breaking import BreakingPayload
from intel.scoring.daily import scored_dates
from intel.store import add_to_set, get, insert_new, set_fields, upsert

log = logging.getLogger(__name__)

HtmlSend = Callable[[str, str, str, list[str]], bool]
BriefKind = Literal['premarket', 'close']

RETRY_MINUTES = (30, 60)
LATE_BY = timedelta(minutes=RETRY_MINUTES[-1] + 60)
CLAIM_EXPIRES = timedelta(minutes=20)
ITEMS_PER_ALERT = 3
EMAIL_CHANNEL = 'email'
LOG_CHANNEL = 'log'

NARRATIVE_NOTE = 'email: LLM narrative unavailable; fallback used'
NO_RECEIVERS_NOTE = 'email: no INTEL_MAIL_RECEIVERS; logged only'
SEND_FAILED = 'email: send failed'
OUTSIDE_WINDOW_NOTE = 'email: run outside its send window; nothing sent or claimed'
_REACHED_SOME = 'reached some receivers'

_LABEL = {'premarket': '盘前简报', 'close': '收盘日报'}
_TRIGGER_ZH = {'authors': '多位作者', 'flash': '快讯源'}
_LEADING_UPDATE_TAGS = re.compile(r'^(?:\s*\[[^\]\n]{0,80}\])+\s*')


def render_breaking(payload: BreakingPayload) -> Rendered:
    story, update = payload.story, bool(payload.update_text)
    confirmed = story.breaking_confirmed_at is not None
    label = '【突发' + ('' if confirmed else '·未确认') + ('·更新' if update else '') + '】'
    stamp = '更新' if update else '确认' if confirmed else '检测'
    meta = (f'首次 {time_et(story.first_seen)} · {story.author_count} 位作者 · 来源 {kinds_zh(story.source_kinds)} · '
            f'触发 {_TRIGGER_ZH[payload.trigger]} · {stamp} {time_et(payload.at)}')
    texts = (('进展', cut(_LEADING_UPDATE_TAGS.sub('', payload.update_text), TEXT_CHARS)),
             ('相关股票', tickers_line(story.tickers)), ('确认理由', cut(story.breaking_reason, TEXT_CHARS)))
    items = (evidence(' · '.join(dict.fromkeys(filter(None, (payload.source_names.get(i.source_key), i.author)))),
                      i.kind, i.published_at, i.title if i.kind == 'news' and i.title.strip() else i.text or i.title,
                      i.url)
             for i in payload.items[:ITEMS_PER_ALERT])
    return render(label + story.title_zh, meta,
                  [*(Section(name, text=text) for name, text in texts if text), Section('来源条目', tuple(items))],
                  story.story_id)


def _send(sender: HtmlSend, rendered: Rendered, receiver: str) -> bool:
    try:
        return bool(sender(rendered.subject, rendered.text, rendered.html, [receiver]))
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception('email sender raised for %r', rendered.subject)
        return False


class EmailSender:
    def __init__(self, db: Database, sender: HtmlSend = send_html_email):
        self._db, self._sender = db, sender
        self._receivers = mail_receivers()
        self.channel = EMAIL_CHANNEL if self._receivers else LOG_CHANNEL

    def send(self, payload: BreakingPayload) -> bool:
        rendered = render_breaking(payload)
        if not self._receivers:
            log.warning('no INTEL_MAIL_RECEIVERS; breaking alert logged only:\n%s', rendered.text)
            return True
        alert = get(self._db, Alert, alert_id=payload.alert_id)
        if payload.update_text:
            informed = [r for r in self._receivers if alert is None or receiver_mark(r) in alert.mailed_to]
            return all([_send(self._sender, rendered, r) for r in informed])
        if alert is not None and EMAIL_CHANNEL in alert.channels:
            return True
        return mail_each(self._db, payload.alert_id, self._receivers, lambda to: _send(self._sender, rendered, to))


def _alert_id(kind: BriefKind, day: date) -> str:
    return alert_id(AlertKind.BRIEF, f'{kind}:{day}')


def window_start(kind: BriefKind, db: Database, settings: IntelSettings, day: date) -> datetime:
    if kind == 'close':
        return utc_at(day, settings.cadence.brief_time)
    before = previous_weekday(day)
    close_mail = get(db, Alert, alert_id=_alert_id('close', before))
    if close_mail is None or close_mail.sent_at is None:
        return utc_at(before, settings.cadence.after_close_time)
    return min([close_mail.sent_at, *(u.at for u in close_mail.updates if u.text == _REACHED_SOME)])


def in_send_window(kind: BriefKind, settings: IntelSettings, now: datetime) -> bool:
    day = new_york(now).date()
    first, last = ((settings.cadence.after_close_time, LAST_EVENING_RUN) if kind == 'close'
                   else (settings.cadence.brief_time,) * 2)
    return day.weekday() < 5 and utc_at(day, first) <= now <= utc_at(day, last) + LATE_BY


def _waits_for_scoring(kind: BriefKind, db: Database, now: datetime) -> bool:
    day = new_york(now).date()
    return kind == 'close' and now < utc_at(day, LAST_EVENING_RUN) and f'{day:%Y%m%d}' not in scored_dates(db)


def _finished_or_running(alert: Alert | None, now: datetime) -> bool:
    if alert is None or alert.status == 'failed':
        return False
    attempted = alert.updates[-1].at if alert.updates else alert.created_at
    return alert.status == 'sent' or now - attempted <= CLAIM_EXPIRES


def _claim(db: Database, alert: Alert, now: datetime) -> bool:
    if insert_new(db, [alert]):
        return True
    if _finished_or_running(get(db, Alert, alert_id=alert.alert_id), now):
        return False
    set_fields(db, Alert, {'alert_id': alert.alert_id}, status='pending')
    return True


def _deliver(db: Database, key: dict, rendered: Rendered, sender: HtmlSend, now: datetime, result: RoundResult) -> None:
    receivers = mail_receivers()
    channel = EMAIL_CHANNEL if receivers else LOG_CHANNEL
    add_to_set(db, Alert, key, updates=[AlertUpdate(at=now, text=f'attempt via {channel}')])
    if not receivers:
        log.warning('no INTEL_MAIL_RECEIVERS; %s logged only:\n%s', key['alert_id'], rendered.text)
        result.skip(NO_RECEIVERS_NOTE)
    if mail_each(db, key['alert_id'], receivers, lambda to: _send(sender, rendered, to)):
        set_fields(db, Alert, key, status='sent', sent_at=now, channels=[channel], last_error='')
        result.saved = 1
        return
    if get(db, Alert, **key).mailed_to:
        add_to_set(db, Alert, key, updates=[AlertUpdate(at=now, text=_REACHED_SOME)])
    set_fields(db, Alert, key, status='failed', channels=[channel], last_error='send failed')
    result.fail(SEND_FAILED)


def run_brief(kind: BriefKind, db: Database, settings: IntelSettings, client: LLMClient,
              sender: HtmlSend = send_html_email, now: datetime | None = None) -> RoundResult:
    now, result = now or utcnow(), RoundResult()
    if not in_send_window(kind, settings, now):
        log.info('%s run at %s is outside its send window; nothing sent', kind, now)
        result.skip(OUTSIDE_WINDOW_NOTE)
        return result
    day = new_york(now).date()
    aid = _alert_id(kind, day)
    if _finished_or_running(get(db, Alert, alert_id=aid), now) or _waits_for_scoring(kind, db, now):
        return result
    start = window_start(kind, db, settings, day)
    heading, meta = f'{_LABEL[kind]} {day}', f'覆盖 {time_et(start)} – {time_et(now)}'
    sections = collect(db, settings, start, now)
    text, written = narrative(heading, meta, sections, client)
    if not written:
        result.skip(NARRATIVE_NOTE)
    rendered = render(heading, meta, [Section('要点', text=text), *sections], f'brief:{kind}:{day}')
    upsert(db, Brief(kind=kind, day=day.isoformat(), created_at=now, subject=rendered.subject, text=rendered.text))
    if _claim(db, Alert(alert_id=aid, kind=AlertKind.BRIEF, ref_id=f'{kind}:{day}', created_at=now), now):
        _deliver(db, {'alert_id': aid}, rendered, sender, now, result)
    return result
