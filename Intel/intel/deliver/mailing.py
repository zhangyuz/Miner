from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.contracts import Alert, AlertUpdate, RoundResult
from intel.deliver.render import Rendered
from intel.mail import mail_each, mail_receivers
from intel.store import add_to_set, get, insert_new, set_fields

log = logging.getLogger(__name__)

HtmlSend = Callable[[str, str, str, list[str]], bool]

CLAIM_EXPIRES = timedelta(minutes=20)
EMAIL_CHANNEL = 'email'
LOG_CHANNEL = 'log'
NO_RECEIVERS_NOTE = 'email: no INTEL_MAIL_RECEIVERS; logged only'
SEND_FAILED = 'email: send failed'
REACHED_SOME = 'reached some receivers'


def send(sender: HtmlSend, rendered: Rendered, receiver: str) -> bool:
    try:
        return bool(sender(rendered.subject, rendered.text, rendered.html, [receiver]))
    except Exception:  # pylint: disable=broad-exception-caught
        log.exception('email sender raised for %r', rendered.subject)
        return False


def last_attempt(alert: Alert) -> datetime:
    return alert.updates[-1].at if alert.updates else alert.created_at


def finished_or_running(alert: Alert | None, now: datetime) -> bool:
    if alert is None or alert.status == 'failed':
        return False
    return alert.status == 'sent' or now - last_attempt(alert) <= CLAIM_EXPIRES


def _claim(db: Database, alert: Alert) -> bool:
    if insert_new(db, [alert]):
        return True
    if finished_or_running(get(db, Alert, alert_id=alert.alert_id), alert.created_at):
        return False
    set_fields(db, Alert, {'alert_id': alert.alert_id}, status='pending', views=alert.views)
    return True


def deliver(db: Database, alert: Alert, rendered: Rendered, sender: HtmlSend, result: RoundResult) -> None:
    now, key = alert.created_at, {'alert_id': alert.alert_id}
    receivers = mail_receivers()
    channel = EMAIL_CHANNEL if receivers else LOG_CHANNEL
    add_to_set(db, Alert, key, updates=[AlertUpdate(at=now, text=f'attempt via {channel}')])
    if not receivers:
        log.warning('no INTEL_MAIL_RECEIVERS; %s logged only:\n%s', key['alert_id'], rendered.text)
        result.skip(NO_RECEIVERS_NOTE)
    if mail_each(db, key['alert_id'], receivers, lambda to: send(sender, rendered, to)):
        set_fields(db, Alert, key, status='sent', sent_at=now, channels=[channel], last_error='')
        result.saved = 1
        return
    if get(db, Alert, **key).mailed_to:
        add_to_set(db, Alert, key, updates=[AlertUpdate(at=now, text=REACHED_SOME)])
    set_fields(db, Alert, key, status='failed', channels=[channel], last_error='send failed')
    result.fail(SEND_FAILED)


def mail_once(db: Database, alert: Alert, rendered: Rendered, sender: HtmlSend, result: RoundResult) -> None:
    if _claim(db, alert):
        deliver(db, alert, rendered, sender, result)
