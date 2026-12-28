from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Sequence

from pymongo.database import Database

from intel.contracts import Alert
from intel.store import add_to_set, get

RECEIVERS_ENV = 'INTEL_MAIL_RECEIVERS'


def mail_receivers() -> list[str]:
    given = (r.strip() for r in os.environ.get(RECEIVERS_ENV, '').split(','))
    return list(dict.fromkeys(r for r in given if r))


def receiver_mark(receiver: str) -> str:
    return hashlib.sha256(receiver.encode()).hexdigest()[:16]


def mail_each(db: Database, alert_id: str, receivers: Sequence[str], send_to: Callable[[str], bool]) -> bool:
    """Whether every receiver has the mail now; who already had it is not mailed again."""
    alert = get(db, Alert, alert_id=alert_id)
    mailed = set(alert.mailed_to) if alert else set()
    for receiver in receivers:
        mark = receiver_mark(receiver)
        if mark not in mailed and send_to(receiver):
            add_to_set(db, Alert, {'alert_id': alert_id}, mailed_to=[mark])
            mailed.add(mark)
    return mailed.issuperset(map(receiver_mark, receivers))
