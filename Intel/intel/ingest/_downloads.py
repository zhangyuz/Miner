from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import requests
from pymongo.database import Database

from intel.contracts import NOT_FINISHED, Download, DownloadKind, RoundResult
from intel.store import get, upsert

MAX_ATTEMPTS = 6
FIRST_WAIT = timedelta(hours=1)
ERROR_CHARS = 300
_ASK_AGAIN = (408, 425, 429)

_log = logging.getLogger(__name__)


class Refused(Exception):
    """Another request would get the same answer."""


def _is_final(exc: Exception) -> bool:
    if isinstance(exc, requests.HTTPError):
        return exc.response.status_code < 500 and exc.response.status_code not in _ASK_AGAIN
    return isinstance(exc, Refused)


@dataclass
class Downloader:
    db: Database
    kind: DownloadKind
    read: Callable[[str], Any]
    keep: Callable[[Any], dict[str, Any]]
    now: datetime
    end: float

    def __call__(self, url: str) -> Download | None:
        """The attempt is booked before the request: an answer that kills the worker is not asked for at once again."""
        if time.monotonic() >= self.end:
            return None
        known = get(self.db, Download, url=url)
        attempts = known.attempts + 1 if known else 1
        later = None if attempts >= MAX_ATTEMPTS else self.now + FIRST_WAIT * 2 ** (attempts - 1)
        booked = Download(url=url, kind=self.kind, attempts=attempts, asked_at=self.now, retry_at=later,
                          error=NOT_FINISHED)
        upsert(self.db, booked)
        try:
            got = self.read(url)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            _log.info('%s: %r', url, exc)
            done = booked.model_copy(update={'error': (str(exc) or type(exc).__name__)[:ERROR_CHARS],
                                             'retry_at': None if _is_final(exc) else later})
        else:
            done = booked.model_copy(update={'error': '', 'retry_at': None, **self.keep(got)})
        upsert(self.db, done)
        return done


def round_result(downloads: list[Download | None]) -> RoundResult:
    asked = [d for d in downloads if d]
    result = RoundResult(saved=sum(not d.error for d in asked))
    if asked and all(d.retry_at for d in asked):
        result.fail(f'{asked[0].kind}: {asked[0].error}')
    return result
