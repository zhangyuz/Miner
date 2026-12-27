"""Per-stage health in ``intel_state``; one alert per outage and one on recovery.

A stage listed in ``settings.health.stale_minutes`` is *down* when it has run at least once
(a ``StageState`` exists) and has had no successful round for longer than its threshold: errors,
a stopped worker and a stopped beat all look the same. A stage that has never succeeded is measured from
its first recorded round (``since``). The once-a-weekday premarket_brief and close_report are down
when their last weekday slot is ``health.daily_stale_minutes`` past without a successful round.

Every message is claimed in ``intel_alert`` before it is sent (``insert_new``, status pending) and
marked sent/failed afterwards, so a crash or a second check never sends one event twice:
- down     ``health:<stage>:<last_ok_at ISO | never>``   ref_id ``<stage>:down``
- recovery ``<down alert id>:recovered``                  ref_id ``<stage>:up``
- skipped ``health:<stage>:skip:<UTC date>:<note>``       ref_id ``<stage>:skipped``
A failed send is retried by the next check; a claim left pending by a crash mid-send is resent once
it is older than ``runtime.pending_resend_after_checks`` check intervals. All mail of one health round shares one
``RoundMail``: what it puts off (a receiver that just failed, no time left) is no attempt.

Skipped notes (``RoundResult.skipped``: X disabled, page overflow) leave the round ok, so they never
make a stage stale; each distinct note of a stage is announced at most once per UTC day
(``note_skipped``), so a recurring condition (LLM over budget, unavailable) is announced again. The health round
sends a failed announcement again (``resend_skip_notes``): the stage may never report the note a second time.
Receivers come from env ``INTEL_MAIL_RECEIVERS`` (comma list); without any, alerts are logged only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta, timezone
from time import monotonic
from zoneinfo import ZoneInfo

from detonator import get_logger, send_plain_email
from pymongo.database import Database

from intel.config import DEFAULTS, IntelSettings, InvalidOverrides, load_settings, stored_overrides
from intel.contracts import Alert, AlertKind, AlertUpdate, StageState, alert_id, utcnow
from intel.redact import redact_urls
from intel.store import add_to_set, find, get, insert_new, set_fields

RECEIVERS_ENV = 'INTEL_MAIL_RECEIVERS'

Send = Callable[[str, str, list[str]], bool]

_logger = get_logger('Intel.health')


def mail_receivers() -> list[str]:
    given = (r.strip() for r in os.environ.get(RECEIVERS_ENV, '').split(','))
    return list(dict.fromkeys(r for r in given if r))


def _key(name: str) -> dict:
    return {'name': name}


def record_ok(db: Database, name: str, now: datetime | None = None) -> None:
    """A successful round of stage ``name``."""
    now = now or utcnow()
    insert_new(db, [StageState(name=name, since=now)])
    set_fields(db, StageState, _key(name), last_ok_at=now)


def record_error(db: Database, name: str, err: BaseException | str, now: datetime | None = None,
                 limit: int = DEFAULTS.runtime.error_chars) -> None:
    """A failed round of stage ``name``; ``err`` is stored without URL secrets (``redact_urls``),
    truncated to ``limit`` characters."""
    text = redact_urls(str(err) or (type(err).__name__ if isinstance(err, BaseException) else 'error'))
    now = now or utcnow()
    insert_new(db, [StageState(name=name, since=now)])
    set_fields(db, StageState, _key(name), last_error=text[:limit], last_error_at=now)


def receiver_mark(receiver: str) -> str:
    """How ``Alert.mailed_to`` names a receiver: a hash, no address."""
    return hashlib.sha256(receiver.encode()).hexdigest()[:16]


def mail_each(db: Database, aid: str, receivers: list[str], send_to: Callable[[list[str]], bool]) -> bool:
    """Send alert ``aid`` to each receiver who does not have it yet, one message each, and record who got it
    (``Alert.mailed_to``: hashes, no addresses). True once all have it, so a retry reaches only the others."""
    alert = get(db, Alert, alert_id=aid)
    mailed = set(alert.mailed_to) if alert else set()
    outstanding = 0
    for receiver in receivers:
        mark = receiver_mark(receiver)
        if mark in mailed:
            continue
        if send_to([receiver]):
            add_to_set(db, Alert, {'alert_id': aid}, mailed_to=[mark])
        else:
            outstanding += 1
    return outstanding == 0


class RoundMail:
    """``send`` for one round: it stops trying a receiver after one failure, and everyone once ``budget_s``
    has passed, so a round with many alerts ends within its time limit. The next round sends the rest."""

    def __init__(self, send: Send, budget_s: float):
        self._send = send
        self._failed: set[str] = set()
        self._deadline = monotonic() + budget_s

    @classmethod
    def of(cls, send: Send, settings: IntelSettings) -> RoundMail:
        return send if isinstance(send, cls) else cls(send, settings.runtime.health_mail_budget_s)

    def failed(self, receivers: list[str]) -> bool:
        return not self._failed.isdisjoint(receivers)

    def puts_off(self, receivers: list[str]) -> bool:
        """Nobody of ``receivers`` would be tried now."""
        return monotonic() >= self._deadline or self._failed.issuperset(receivers)

    def __call__(self, subject: str, body: str, receivers: list[str]) -> bool:
        if self.puts_off(receivers):
            return False
        ok = self._send(subject, body, receivers)
        if not ok:
            self._failed.update(receivers)
        return ok


def _resend_after(settings: IntelSettings) -> timedelta:
    runtime = settings.runtime
    return timedelta(minutes=runtime.health_check_minutes * runtime.pending_resend_after_checks)


def _deliver(db: Database, aid: str, ref_id: str, subject: str, body: str, now: datetime,
             receivers: list[str], send: RoundMail, stale_after: timedelta) -> Alert | None:
    """Claim and send one alert. Returns the alert when it was sent or attempted in this call.

    Every attempt is appended to ``updates`` first, so a claim without one was never tried and is sent now. A
    claim still pending ``stale_after`` past its last attempt was lost in a crash and is sent again (at least
    once; SMTP has a timeout). A failed or lost claim is re-claimed as pending before the resend.
    """
    key = {'alert_id': aid}
    insert_new(db, [Alert(alert_id=aid, kind=AlertKind.HEALTH, ref_id=ref_id, created_at=now,
                          subject=subject, body=body)])
    existing = get(db, Alert, alert_id=aid)
    if existing.status == 'sent':
        return None
    lost_in_a_crash = existing.status == 'pending' and existing.updates
    if lost_in_a_crash and now - _last_attempt(existing) <= stale_after:
        _logger.info('%s is being sent (claimed %s); not resending yet', aid, _last_attempt(existing))
        return None
    waiting = [r for r in receivers if receiver_mark(r) not in existing.mailed_to]
    if waiting and send.puts_off(waiting):
        _logger.warning('%s put off to the next health round', aid)
        return None
    if lost_in_a_crash:
        _logger.warning('%s claimed at %s was never confirmed; resending', aid, _last_attempt(existing))
    set_fields(db, Alert, key, status='pending')
    channels = ['email'] if receivers else ['log']
    add_to_set(db, Alert, key, updates=[AlertUpdate(at=now, text=f'attempt via {channels[0]}')])
    _logger.warning('%s\n%s', subject, body)
    ok = mail_each(db, aid, receivers, lambda to: send(subject, body, to))
    if ok:
        set_fields(db, Alert, key, status='sent', sent_at=now, channels=channels, last_error='')
    else:
        error = 'send failed' if send.failed(receivers) else 'no time left for every receiver'
        set_fields(db, Alert, key, status='failed', channels=channels, last_error=error)
    return get(db, Alert, alert_id=aid)


def _last_attempt(alert: Alert) -> datetime:
    return alert.updates[-1].at if alert.updates else alert.created_at


def _fmt(value: datetime | None) -> str:
    return f'{value:%Y-%m-%d %H:%M} UTC' if value else 'never'


def _down_message(state: StageState, threshold: str, now: datetime) -> tuple[str, str]:
    subject = f'Intel: {state.name} down'
    body = (f'Stage {state.name} has had no successful round {threshold}.\n'
            f'Checked: {_fmt(now)}\nLast success: {_fmt(state.last_ok_at)}\n'
            f'Last error: {_fmt(state.last_error_at)} {state.last_error}\n')
    return subject, body


def _up_message(state: StageState, reported: datetime, now: datetime) -> tuple[str, str]:
    subject = f'Intel: {state.name} recovered'
    body = (f'An outage of stage {state.name} is over.\nChecked: {_fmt(now)}\n'
            f'Reported down: {_fmt(reported)}\nLast success: {_fmt(state.last_ok_at)}\n'
            f'Last error: {_fmt(state.last_error_at)} {state.last_error}\n')
    return subject, body


def _last_weekday_slot(now: datetime, hhmm: str, tz: ZoneInfo, grace: timedelta) -> datetime:
    """The latest weekday ``hhmm`` (in ``tz``) whose grace has passed by ``now``; naive UTC."""
    hour, minute = map(int, hhmm.split(':'))
    today = now.replace(tzinfo=timezone.utc).astimezone(tz).date()
    for back in range(8):
        day = today - timedelta(days=back)
        if day.weekday() >= 5:
            continue
        slot = datetime.combine(day, dtime(hour, minute), tzinfo=tz).astimezone(timezone.utc)
        slot = slot.replace(tzinfo=None)
        if slot + grace <= now:
            return slot
    raise AssertionError('a weekday slot exists within any eight days')


def daily_slots(settings: IntelSettings) -> dict[str, str]:
    """The weekday stages and the time (``email.tz``) a success is due: the evening stages' last run, since an
    earlier one may only have waited for the day's bars or scores."""
    last_evening_run = settings.evening_runs()[-1]
    return {'after_close': last_evening_run,
            'grade_calls': last_evening_run,
            'premarket_brief': settings.cadence.brief_time,
            'close_report': last_evening_run}


@dataclass(frozen=True)
class _Threshold:
    """When a stage counts as down: no successful round after ``deadline``."""
    deadline: datetime
    text: str


def _thresholds(settings: IntelSettings, now: datetime) -> dict[str, _Threshold]:
    out = {name: _Threshold(now - timedelta(minutes=minutes),
                            f'for more than {minutes} minutes')
           for name, minutes in settings.health.stale_minutes.model_dump().items()}
    tz = ZoneInfo(settings.email.tz)
    grace = timedelta(minutes=settings.health.daily_stale_minutes)
    for name, hhmm in daily_slots(settings).items():
        slot = _last_weekday_slot(now, hhmm, tz, grace)
        out[name] = _Threshold(slot, f'since its {hhmm} {settings.email.tz} slot ({_fmt(slot)})')
    return out


_BOT_STAGE = 'discord_bot'
_OPTIONAL_STAGES = (_BOT_STAGE,)


def _discord_is_on() -> bool:
    from intel.deliver.discord import TOKEN_ENV  # pylint: disable=import-outside-toplevel
    return bool(os.environ.get(TOKEN_ENV, '').strip())


def expect_stages(db: Database, settings: IntelSettings, now: datetime) -> None:
    """Give every scheduled stage a row, so that one which never starts (its worker is down since the
    deployment) counts as down after its threshold. The Discord bot exists only once it has connected."""
    insert_new(db, [StageState(name=name, since=now) for name in _thresholds(settings, now)
                    if name not in _OPTIONAL_STAGES])


def _recoveries(db: Database, state: StageState, current: str | None, now: datetime, receivers: list[str],
                send: RoundMail, stale_after: timedelta) -> list[Alert]:
    """Mail the end of each of the stage's outages but the ``current`` one, oldest first, once: also of an
    outage whose own mail never left. The outage's alert row says one is due."""
    kind = AlertKind.HEALTH.value
    told = {a.alert_id for a in find(db, Alert, {'kind': kind, 'ref_id': f'{state.name}:up', 'status': 'sent'})}
    outages = find(db, Alert, {'kind': kind, 'ref_id': f'{state.name}:down'}, sort=[('created_at', 1)])
    sent = []
    for outage in outages:
        if outage.alert_id != current and f'{outage.alert_id}:recovered' not in told:
            alert = _deliver(db, f'{outage.alert_id}:recovered', f'{state.name}:up',
                             *_up_message(state, outage.created_at, now), now, receivers, send, stale_after)
            sent += [alert] if alert is not None else []
    return sent


def check_stale(db: Database, settings: IntelSettings, now: datetime, send: Send = send_plain_email,
                receivers: list[str] | None = None) -> list[Alert]:
    """Alert stages down past their threshold (once per outage) and recovered ones (once).

    Interval stages (``health.stale_minutes``) are down after that many minutes without a
    successful round; the daily and evening weekday stages (``daily_slots``) when their last weekday slot
    is ``health.daily_stale_minutes`` past without one, so a weekend never alarms. The bot's stage counts only
    while Discord is switched on.
    The down alert is keyed by the outage (``last_ok_at``). Every outage is recorded before any mail goes out.
    Returns the alerts sent or attempted by this call.
    """
    receivers = mail_receivers() if receivers is None else receivers
    send, stale_after = RoundMail.of(send, settings), _resend_after(settings)
    checked: list[tuple[StageState, str, bool, str]] = []
    for name, threshold in _thresholds(settings, now).items():
        state = get(db, StageState, name=name)
        if state is None or (name == _BOT_STAGE and not _discord_is_on()):
            continue
        reference = state.last_ok_at or state.since
        down = reference is None or reference < threshold.deadline
        aid = alert_id(AlertKind.HEALTH, f"{name}:{state.last_ok_at.isoformat() if state.last_ok_at else 'never'}")
        if down:
            insert_new(db, [Alert(alert_id=aid, kind=AlertKind.HEALTH, ref_id=f'{name}:down', created_at=now)])
        checked.append((state, aid, down, threshold.text))
    out: list[Alert] = []
    for state, aid, down, text in checked:
        out += _recoveries(db, state, aid if down else None, now, receivers, send, stale_after)
        if down:
            alert = _deliver(db, aid, f'{state.name}:down', *_down_message(state, text, now),
                             now, receivers, send, stale_after)
            if alert is not None:
                out.append(alert)
    return out


def _settings_message(error: str, now: datetime) -> tuple[str, str]:
    subject = 'Intel: invalid intel settings override'
    body = ('The stored intel settings override (intel_setting) no longer validates, so every '
            'stage runs on the code defaults until it is fixed or removed.\n'
            f'Checked: {_fmt(now)}\nError: {error}\nThis is mailed once per stored override.\n')
    return subject, body


def check_settings(db: Database, settings: IntelSettings, now: datetime,
                   send: Send = send_plain_email,
                   receivers: list[str] | None = None) -> list[Alert]:
    """Mail once per stored override that no longer validates (keyed by its content).
    Returns the alert sent or attempted by this call."""
    try:
        load_settings(db)
        return []
    except InvalidOverrides as exc:
        error = str(exc)[:settings.runtime.error_chars]
    receivers = mail_receivers() if receivers is None else receivers
    content = json.dumps(stored_overrides(db), sort_keys=True, default=str)
    aid = alert_id(AlertKind.HEALTH, f'settings:invalid:{hashlib.sha1(content.encode()).hexdigest()}')
    alert = _deliver(db, aid, 'settings:invalid', *_settings_message(error, now), now, receivers,
                     RoundMail.of(send, settings), _resend_after(settings))
    return [alert] if alert is not None else []


def _x_query_message(published: str, in_use: str, pinned: str, now: datetime) -> tuple[str, str]:
    subject = 'Intel: X changed its list query id'
    body = (f'X\'s web client reads list timelines under query id {published}; the X collector sends {in_use} '
            f'(twscrape pins {pinned}).\n'
            'Lists are still read while X accepts the old id. When X refuses it, the collector switches to '
            'X\'s current id by itself and says so in a skipped note. A twscrape release with the new id '
            'settles it for good.\n'
            f'Checked: {_fmt(now)}\nThis is mailed once per id.\n')
    return subject, body


def _x_table_message(since: datetime, table_url: str, now: datetime) -> tuple[str, str]:
    subject = 'Intel: the X query id table cannot be read'
    body = (f'The public table of X\'s query ids has not been readable since {_fmt(since)}.\n'
            'Lists are still read under the current id. When X retires it, the collector cannot find the new one by '
            'itself: point the setting x.query_table_url at another copy, or update twscrape.\n'
            f'Table: {redact_urls(table_url)}\nThe cause is in the log of the X rounds.\n'
            f'Checked: {_fmt(now)}\nThis is mailed once per outage.\n')
    return subject, body


def check_x_query(db: Database, settings: IntelSettings, now: datetime, send: Send = send_plain_email,
                  receivers: list[str] | None = None) -> list[Alert]:
    """Mail once per X list query id, found by the X round's weekly check, that the collector does not send, and
    once per time the table of ids cannot be read for a whole check interval. No network here: a failed mail is
    sent again in the next rounds. Returns the alert sent or attempted."""
    from intel.ingest import x_query  # pylint: disable=import-outside-toplevel
    seen, in_use = x_query.last_published(db), x_query.query_id_in_use(db)
    unreadable_since = x_query.table_unreadable_since(db, settings)
    if unreadable_since is not None:
        event = f'x:query-table:{unreadable_since.isoformat()}'
        message = _x_table_message(unreadable_since, settings.x.query_table_url, now)
    elif seen is not None and seen != in_use:
        event, message = f'x:query:{seen}', _x_query_message(seen, in_use, x_query.PINNED, now)
    else:
        return []
    receivers = mail_receivers() if receivers is None else receivers
    alert = _deliver(db, alert_id(AlertKind.HEALTH, event), 'x:query', *message, now, receivers,
                     RoundMail.of(send, settings), _resend_after(settings))
    return [alert] if alert is not None else []


_PREFIXED_ID = re.compile(r'\b[\w.-]+:[\w.-]+')
_DIGITS = re.compile(r'\d+')
_KEY_CHARS = 200
_SKIPPED = ':skipped'
_SKIP_NOTE_RESEND_FOR = timedelta(days=7)


def skip_note_key(note: str) -> str:
    """The alert key of a skipped note: ids (x:123, rss:9f3a.., xlist:42) and numbers removed, so
    per-item or per-count variants of one note are one announcement."""
    return _DIGITS.sub('#', _PREFIXED_ID.sub('<id>', note))[:_KEY_CHARS]


def _skip_alert_id(name: str, note: str, now: datetime) -> str:
    return alert_id(AlertKind.HEALTH, f'{name}:skip:{now:%Y-%m-%d}:{skip_note_key(note)}')


def _skip_message(name: str, note: str, now: datetime) -> tuple[str, str]:
    subject = f'Intel: {name} skipped'
    body = (f'Stage {name} skipped part of its work (the stage still counts as healthy):\n'
            f'{note}\nFirst seen today: {_fmt(now)}\nThis note is sent at most once a day.\n')
    return subject, body


def _summary_message(name: str, notes: list[str], now: datetime) -> tuple[str, str]:
    subject = f'Intel: {name} skipped (more notes)'
    shown = '\n'.join(f'- {n}' for n in notes[:5])
    body = (f'Stage {name} reported {len(notes)} more new skipped notes than are mailed one by one '
            f'(the stage still counts as healthy). First of them:\n{shown}\n'
            f'Checked: {_fmt(now)}\nAt most one such summary per stage and day; the rest are '
            f'only logged.\n')
    return subject, body


def _claim_silently(db: Database, aid: str, ref_id: str, now: datetime) -> None:
    insert_new(db, [Alert(alert_id=aid, kind=AlertKind.HEALTH, ref_id=ref_id, created_at=now,
                          status='sent', sent_at=now, channels=['summary'])])


def note_skipped(db: Database, settings: IntelSettings, name: str, notes: list[str],
                 now: datetime | None = None, send: Send | None = None,
                 receivers: list[str] | None = None) -> list[Alert]:
    """Announce stage ``name``'s skipped ``notes`` once each per UTC day (``health.notify_skipped``).

    Skipped notes must be stable text: the alert key is ``skip_note_key(note)`` (ids and numbers
    removed), so a note that embeds item ids or counts is still one announcement, but other
    variable text (error messages) would announce each variant. At most
    ``health.max_skip_notes_per_round`` new notes are mailed per call; further new notes are
    recorded without a mail and summarised in one message per stage and UTC day.
    A mail that does not get out is sent again by ``resend_skip_notes``, not here.
    Returns the alerts sent or attempted by this call.
    """
    if not settings.health.notify_skipped:
        return []
    now = now or utcnow()
    send, stale_after = RoundMail.of(send or send_plain_email, settings), _resend_after(settings)
    receivers = mail_receivers() if receivers is None else receivers
    ref_id = f'{name}{_SKIPPED}'
    out: list[Alert] = []
    announced = 0
    overflow: list[str] = []
    distinct: dict[str, str] = {}
    for note in notes:
        distinct.setdefault(skip_note_key(note), note)
    for note in distinct.values():
        aid = _skip_alert_id(name, note, now)
        if get(db, Alert, alert_id=aid) is not None:
            continue
        if announced >= settings.health.max_skip_notes_per_round:
            overflow.append(note)
            continue
        announced += 1
        alert = _deliver(db, aid, ref_id, *_skip_message(name, note, now), now, receivers, send, stale_after)
        if alert is not None:
            out.append(alert)
    if overflow:
        _logger.warning('stage %s: %d more new skipped notes: %s', name, len(overflow), overflow)
        summary = alert_id(AlertKind.HEALTH, f'{name}:skip-summary:{now:%Y-%m-%d}')
        if get(db, Alert, alert_id=summary) is None:
            alert = _deliver(db, summary, ref_id, *_summary_message(name, overflow, now), now, receivers, send,
                             stale_after)
            if alert is not None:
                out.append(alert)
        for note in overflow:
            _claim_silently(db, _skip_alert_id(name, note, now), ref_id, now)
    return out


def resend_skip_notes(db: Database, settings: IntelSettings, now: datetime, send: Send = send_plain_email,
                      receivers: list[str] | None = None) -> list[Alert]:
    """Send every announcement of the last week that did not get out again, oldest first, each at most once per
    ``pending_resend_after_checks`` check intervals. Returns the alerts sent or attempted by this call."""
    if not settings.health.notify_skipped:
        return []
    receivers = mail_receivers() if receivers is None else receivers
    send, stale_after = RoundMail.of(send, settings), _resend_after(settings)
    unsent = find(db, Alert, {'kind': AlertKind.HEALTH.value, 'ref_id': {'$regex': f'{_SKIPPED}$'},
                              'status': {'$ne': 'sent'}, 'created_at': {'$gte': now - _SKIP_NOTE_RESEND_FOR}},
                  sort=[('created_at', 1)])
    tried = (_deliver(db, a.alert_id, a.ref_id, a.subject, a.body, now, receivers, send, stale_after)
             for a in unsent if now - _last_attempt(a) > stale_after)
    return [alert for alert in tried if alert is not None]
