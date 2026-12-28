from __future__ import annotations

from datetime import datetime, timedelta

from detonator import send_html_email
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import Alert, AlertKind, Brief, RoundResult, alert_id, utcnow
from intel.deliver.brief import breaking_events
from intel.deliver.mailing import EMAIL_CHANNEL, LOG_CHANNEL, HtmlSend, mail_once
from intel.deliver.render import cut, day_zh, render, window_zh
from intel.deliver.summary import day_summary, recent_news
from intel.llm.base import LLMClient
from intel.market_time import new_york, utc_at
from intel.store import find

QUIET_FOR = timedelta(hours=1)
NEAR_A_REPORT = timedelta(minutes=30)
AWAKE = range(6, 23)
TOLD_WITHIN = timedelta(hours=24)
BRIEF_CHARS = 4000

NEWS_MAILS = [AlertKind.BREAKING.value, AlertKind.BRIEF.value, AlertKind.DIGEST.value]


def _last_mail(db: Database, now: datetime) -> datetime:
    mails = find(db, Alert, {'kind': {'$in': NEWS_MAILS}, 'status': 'sent', 'sent_at': {'$gte': now - TOLD_WITHIN},
                             'channels': {'$in': [EMAIL_CHANNEL, LOG_CHANNEL]}}, sort=[('sent_at', -1)], limit=1)
    return mails[0].sent_at if mails else now - TOLD_WITHIN


def _due(since: datetime, settings: IntelSettings, now: datetime) -> bool:
    local, reports = new_york(now), (settings.cadence.brief_time, settings.cadence.after_close_time)
    near_a_report = local.weekday() < 5 and any(
        abs(now - utc_at(local.date(), at)) <= NEAR_A_REPORT for at in reports)
    return now - since >= QUIET_FOR and local.hour in AWAKE and not near_a_report


def _told(db: Database, now: datetime) -> str:
    start = now - TOLD_WITHIN
    digests = find(db, Alert, {'kind': AlertKind.DIGEST.value, 'status': 'sent', 'sent_at': {'$gte': start}},
                   sort=[('sent_at', 1)])
    return '\n'.join([*(cut(b.text, BRIEF_CHARS) for b in find(db, Brief, {'created_at': {'$gte': start}})),
                      *(f'{s.title_zh}：{s.breaking_what}' for _, s in breaking_events(db, start, now)),
                      *(d.body for d in digests)])


def run_digest_round(db: Database, settings: IntelSettings, client: LLMClient, sender: HtmlSend = send_html_email,
                     now: datetime | None = None) -> RoundResult:
    now, result = now or utcnow(), RoundResult()
    since = _last_mail(db, now)
    news = recent_news(db, client, since, now, _told(db, now)) if _due(since, settings, now) else None
    if news is None:
        return result
    ref = since.isoformat(timespec='seconds')
    rendered = render(f'新闻速递 · {day_zh(now)} {new_york(now):%H:%M}', window_zh(since, now),
                      [news, *filter(None, [day_summary(db, client, now)])], f'digest:{ref}')
    mail_once(db, Alert(alert_id=alert_id(AlertKind.DIGEST, ref), kind=AlertKind.DIGEST, ref_id=ref, created_at=now,
                        body='\n'.join(f'{topic}：{text}' for topic, text in news.rows)), rendered, sender, result)
    return result
