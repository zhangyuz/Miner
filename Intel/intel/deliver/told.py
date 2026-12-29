from __future__ import annotations

from collections.abc import Sequence

from pymongo.database import Database

from intel.contracts import Alert, AlertKind, Brief, Story
from intel.deliver.mailing import LOG_CHANNEL
from intel.deliver.render import cut
from intel.store import get, survivor

BRIEF_CHARS = 4000


def mailed(alert: Alert) -> bool:
    return bool(alert.mailed_to) or LOG_CHANNEL in alert.channels


def sums_up_the_day(mail: Alert) -> bool:
    return not mail.ref_id.startswith('premarket:')


def told_events(db: Database, mails: Sequence[Alert]) -> list[Story]:
    found = (survivor(db, Story, story_id=m.ref_id) for m in mails if m.kind == AlertKind.BREAKING)
    return list({s.story_id: s for s in found if s}.values())


def told_briefs(db: Database, mails: Sequence[Alert]) -> list[Brief]:
    keys = (m.ref_id.split(':') for m in mails if m.kind == AlertKind.BRIEF)
    return [b for kind, day in keys if (b := get(db, Brief, kind=kind, day=day))]


def told_digests(mails: Sequence[Alert]) -> list[str]:
    return [m.body for m in mails if m.kind in (AlertKind.DIGEST, AlertKind.BREAKING) and m.body]


def told_text(db: Database, mails: Sequence[Alert]) -> str:
    return '\n'.join([*(cut(b.text, BRIEF_CHARS) for b in told_briefs(db, mails)), *told_digests(mails)])
