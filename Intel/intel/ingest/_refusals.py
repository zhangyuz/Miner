from __future__ import annotations

from datetime import datetime, timedelta

from pymongo.database import Database

from intel.contracts import StageState
from intel.store import delete, get, upsert

PAUSE = timedelta(hours=2)
WORTH_TELLING = timedelta(hours=3)
SAME_ROW = timedelta(hours=3.5)

SUBTITLES, AUDIO = 'subtitles', 'audio'


class Refusals:
    """YouTube refuses an address now and then for a while: it is left alone then, and one refusal is no news."""

    def __init__(self, db: Database, what: str, now: datetime):
        self._db, self._name, self._now = db, f'youtube_refuses_{what}', now
        self._row = get(db, StageState, name=self._name)

    @property
    def paused(self) -> bool:
        return self._row is not None and self._now < self._row.data['ask_again_at']

    def failed(self, refused: bool) -> bool:
        """True once YouTube has failed for so long that the owner should know."""
        now, row = self._now, self._row
        since = row.since if row and now - row.last_error_at <= SAME_ROW else now
        upsert(self._db, StageState(name=self._name, since=since, last_error_at=now,
                                    data={'ask_again_at': now + PAUSE if refused else now}))
        return now - since >= WORTH_TELLING

    def answered(self) -> None:
        delete(self._db, StageState, name=self._name)
        self._row = None
