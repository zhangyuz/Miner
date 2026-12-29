from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from detonator import send_html_email
from pymongo.database import Database

from intel.config import IntelSettings
from intel.contracts import Alert, AlertKind, RoundResult, alert_id, utcnow
from intel.deliver.mailing import HtmlSend, deliver
from intel.deliver.render import Section, cut, day_zh, render, window_zh
from intel.deliver.summary import NoText, day_summary, new_events, news_since
from intel.deliver.told import mailed, sums_up_the_day, told_briefs, told_digests, told_events
from intel.llm.base import LLMClient
from intel.market_time import new_york, utc_at
from intel.store import find, insert_new, set_fields

QUIET_FOR = timedelta(hours=1)
TRY_AGAIN_AFTER = timedelta(minutes=15)
NEAR_A_REPORT = timedelta(minutes=30)
CLOSE_REPORT_AROUND = '20:45'
AWAKE = range(6, 23)
TOLD_WITHIN = timedelta(hours=24)
BRIEF_CHARS = 4000
NO_TEXT_NOTE = 'no text from the LLM; tried again later'
NOTHING = 'nothing to tell'

NEWS_MAILS = [AlertKind.BREAKING.value, AlertKind.BRIEF.value, AlertKind.DIGEST.value]


def _due(alerts: Sequence[Alert], since: datetime, settings: IntelSettings, now: datetime) -> bool:
    local, out = new_york(now), {a.ref_id for a in alerts if mailed(a)}
    reports = {'premarket': settings.cadence.brief_time, 'close': CLOSE_REPORT_AROUND}
    near_a_report = local.weekday() < 5 and any(
        abs(now - utc_at(local.date(), at)) <= NEAR_A_REPORT and f'{kind}:{local.date()}' not in out
        for kind, at in reports.items())
    just_tried = any(a.kind == AlertKind.DIGEST and now - a.created_at < TRY_AGAIN_AFTER for a in alerts)
    return now - since >= QUIET_FOR and local.hour in AWAKE and not near_a_report and not just_tried


def _told(db: Database, mails: Sequence[Alert]) -> str:
    briefs = [cut(b.text, BRIEF_CHARS) for b in told_briefs(db, mails)]
    events = [f'{s.title_zh}：{s.breaking_what}' for s in told_events(db, mails)]
    return '\n'.join([*briefs, *events, *told_digests(mails)])


def _write(client: LLMClient, news: str, told: str, result: RoundResult) -> Section | None:
    try:
        return new_events(client, news, told)
    except NoText:
        result.skip(NO_TEXT_NOTE)
        return None


def _last(mails: Iterable[Alert], start: datetime) -> datetime:
    return max((m.sent_at or m.created_at for m in mails), default=start)


def run_digest_round(db: Database, settings: IntelSettings, client: LLMClient, sender: HtmlSend = send_html_email,
                     now: datetime | None = None) -> RoundResult:
    now, result = now or utcnow(), RoundResult()
    start, ref = now - TOLD_WITHIN, now.isoformat(timespec='seconds')
    alerts = find(db, Alert, {'kind': {'$in': NEWS_MAILS}, 'created_at': {'$gte': start}}, sort=[('created_at', 1)])
    mails = [a for a in alerts if mailed(a)]
    since = _last(filter(sums_up_the_day, mails), start)
    news = news_since(db, since, now) if _due(alerts, _last(mails, start), settings, now) else ''
    if not news:
        return result
    digest = Alert(alert_id=alert_id(AlertKind.DIGEST, ref), kind=AlertKind.DIGEST, ref_id=ref, created_at=now)
    insert_new(db, [digest])
    events = _write(client, news, _told(db, mails), result)
    outcome = ({'body': '\n'.join(map('：'.join, events.rows))} if events else
               {'status': 'failed', 'last_error': (result.skipped or [NOTHING])[0]})
    set_fields(db, Alert, {'alert_id': digest.alert_id}, **outcome)
    if events:
        sections = [events, *filter(None, [day_summary(db, client, now, result)])]
        at = f'{new_york(now):%H:%M}'
        deliver(db, digest, render(f'新闻速递 · {day_zh(now)} {at}', window_zh(since, now), sections,
                                   f'digest:{new_york(now):%Y-%m-%d} {at}'), sender, result)
    return result
