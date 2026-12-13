"""Per-stage health in ``intel_state``; one alert per outage and one on recovery.

A stage listed in ``settings.health.stale_minutes`` is *down* when it has run at least once
(a ``StageState`` exists) and has had no successful round for longer than its threshold: errors,
a stopped worker and a stopped beat all look the same. A stage that has never succeeded is measured from
its first recorded round (``since``).

Every message is claimed in ``intel_alert`` before it is sent (``insert_new``, status pending) and
marked sent/failed afterwards, so a crash or a second check never sends one event twice:
- down     ``health:<stage>:<last_ok_at ISO | never>``   ref_id ``<stage>:down``
- recovery ``<down alert id>:recovered``                  ref_id ``<stage>:up``
- skipped ``health:<stage>:skip:<note>``                   ref_id ``<stage>:skipped``
A failed send is retried by the next check; a claim left pending by a crash mid-send is resent once
it is older than ``runtime.pending_resend_after_checks`` check intervals.

Skipped notes (``RoundResult.skipped``: X disabled, page overflow) leave the round ok, so they never
make a stage stale; each distinct note of a stage is announced once (``note_skipped``).
Receivers come from env ``INTEL_MAIL_RECEIVERS`` (comma list); without any, alerts are logged only.
"""
from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime, timedelta

from detonator import get_logger, send_plain_email
from pymongo.database import Database

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import Alert, AlertKind, AlertUpdate, StageState, alert_id, utcnow
from intel.store import add_to_set, find, get, insert_new, set_fields

RECEIVERS_ENV = 'INTEL_MAIL_RECEIVERS'

Send = Callable[[str, str, list[str]], bool]

_logger = get_logger('Intel.health')


def mail_receivers() -> list[str]:
    return [r.strip() for r in os.environ.get(RECEIVERS_ENV, '').split(',') if r.strip()]


def _key(name: str) -> dict:
    return {'name': name}


def record_ok(db: Database, name: str, now: datetime | None = None) -> None:
    """A successful round of stage ``name``."""
    now = now or utcnow()
    insert_new(db, [StageState(name=name, since=now)])
    set_fields(db, StageState, _key(name), last_ok_at=now)


def record_error(db: Database, name: str, err: BaseException | str, now: datetime | None = None,
                 limit: int = DEFAULTS.runtime.error_chars) -> None:
    """A failed round of stage ``name``; ``err`` is stored truncated to ``limit`` characters."""
    text = str(err) or (type(err).__name__ if isinstance(err, BaseException) else 'error')
    now = now or utcnow()
    insert_new(db, [StageState(name=name, since=now)])
    set_fields(db, StageState, _key(name), last_error=text[:limit], last_error_at=now)


def _deliver(db: Database, aid: str, ref_id: str, subject: str, body: str, now: datetime,
             receivers: list[str], send: Send, stale_after: timedelta) -> tuple[bool, Alert | None]:
    """Claim and send one alert. Returns (settled, alert sent or attempted in this call).

    Every attempt is appended to ``updates`` first; a claim still pending ``stale_after`` past its
    last attempt was lost in a crash and is sent again (at least once; SMTP has a timeout).
    """
    key = {'alert_id': aid}
    claimed = insert_new(db, [Alert(alert_id=aid, kind=AlertKind.HEALTH, ref_id=ref_id,
                                    created_at=now)]) == 1
    if not claimed:
        existing = get(db, Alert, alert_id=aid)
        if existing.status == 'sent':
            return True, None
        if existing.status == 'pending':
            attempted = existing.updates[-1].at if existing.updates else existing.created_at
            if now - attempted <= stale_after:
                _logger.info('%s is being sent (claimed %s); not resending yet', aid, attempted)
                return False, None
            _logger.warning('%s claimed at %s was never confirmed; resending', aid, attempted)
        set_fields(db, Alert, key, status='pending')   # re-claim the failed or lost one
    channels = ['email'] if receivers else ['log']
    add_to_set(db, Alert, key, updates=[AlertUpdate(at=now, text=f'attempt via {channels[0]}')])
    _logger.warning('%s\n%s', subject, body)
    ok = send(subject, body, receivers) if receivers else True
    if ok:
        set_fields(db, Alert, key, status='sent', sent_at=now, channels=channels, last_error='')
    else:
        set_fields(db, Alert, key, status='failed', channels=channels, last_error='send failed')
    return ok, get(db, Alert, alert_id=aid)


def _fmt(value: datetime | None) -> str:
    return f'{value:%Y-%m-%d %H:%M} UTC' if value else 'never'


def _down_message(state: StageState, minutes: int, now: datetime) -> tuple[str, str]:
    subject = f'Intel: {state.name} down'
    body = (f'Stage {state.name} has had no successful round for more than {minutes} minutes.\n'
            f'Checked: {_fmt(now)}\nLast success: {_fmt(state.last_ok_at)}\n'
            f'Last error: {_fmt(state.last_error_at)} {state.last_error}\n')
    return subject, body


def _up_message(state: StageState, now: datetime) -> tuple[str, str]:
    subject = f'Intel: {state.name} recovered'
    body = (f'Stage {state.name} is running again.\nChecked: {_fmt(now)}\n'
            f'Last success: {_fmt(state.last_ok_at)}\n')
    return subject, body


def check_stale(db: Database, settings: IntelSettings, now: datetime, send: Send = send_plain_email,
                receivers: list[str] | None = None) -> list[Alert]:
    """Alert stages down past their threshold (once per outage) and recovered ones (once).

    Returns the alerts sent or attempted by this call.
    """
    receivers = mail_receivers() if receivers is None else receivers
    runtime = settings.runtime
    stale_after = timedelta(minutes=runtime.health_check_minutes * runtime.pending_resend_after_checks)
    out: list[Alert] = []
    for name, minutes in settings.health.stale_minutes.model_dump().items():
        state = get(db, StageState, name=name)
        if state is None:
            continue
        reference = state.last_ok_at or state.since
        down = reference is None or now - reference > timedelta(minutes=minutes)
        if down and not state.alerted:
            since = state.last_ok_at.isoformat() if state.last_ok_at else 'never'
            aid = alert_id(AlertKind.HEALTH, f'{name}:{since}')
            settled, alert = _deliver(db, aid, f'{name}:down', *_down_message(state, minutes, now),
                                      now, receivers, send, stale_after)
            if settled:
                set_fields(db, StageState, _key(name), alerted=True)
        elif not down and state.alerted:
            latest = find(db, Alert, {'kind': AlertKind.HEALTH.value, 'ref_id': f'{name}:down'},
                          sort=[('created_at', -1)], limit=1)
            base = latest[0].alert_id if latest else alert_id(AlertKind.HEALTH, f'{name}:unknown')
            settled, alert = _deliver(db, f'{base}:recovered', f'{name}:up',
                                      *_up_message(state, now), now, receivers, send,
                                      stale_after)
            if settled:
                set_fields(db, StageState, _key(name), alerted=False)
        else:
            continue
        if alert is not None:
            out.append(alert)
    return out


def _skip_message(name: str, note: str, now: datetime) -> tuple[str, str]:
    subject = f'Intel: {name} skipped'
    body = (f'Stage {name} skipped part of its work (the stage still counts as healthy):\n'
            f'{note}\nFirst seen: {_fmt(now)}\nThis note is sent once.\n')
    return subject, body


def note_skipped(db: Database, settings: IntelSettings, name: str, notes: list[str],
                 now: datetime | None = None, send: Send | None = None,
                 receivers: list[str] | None = None) -> list[Alert]:
    """Announce each of stage ``name``'s skipped ``notes`` once (``health.notify_skipped``).

    Returns the alerts sent or attempted by this call; a failed send is retried on the next round
    that reports the same note.
    """
    if not settings.health.notify_skipped:
        return []
    now = now or utcnow()
    send = send or send_plain_email
    receivers = mail_receivers() if receivers is None else receivers
    runtime = settings.runtime
    stale_after = timedelta(minutes=runtime.health_check_minutes * runtime.pending_resend_after_checks)
    out: list[Alert] = []
    for note in dict.fromkeys(notes):
        aid = alert_id(AlertKind.HEALTH, f'{name}:skip:{note}')
        _, alert = _deliver(db, aid, f'{name}:skipped', *_skip_message(name, note, now), now,
                            receivers, send, stale_after)
        if alert is not None:
            out.append(alert)
    return out
