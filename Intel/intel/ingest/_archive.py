from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded
from pymongo.database import Database

from intel.contracts import RoundResult
from intel.originals import Original
from intel.store import save_originals

NOT_KEPT_NOTE = 'archive: an entry could not be kept as an original; see the log'

_log = logging.getLogger(__name__)


def archive(db: Database, entries: Iterable[Any], originals_of: Callable[[Any], list[Original]],
            result: RoundResult) -> None:
    kept: list[Original] = []
    for entry in entries:
        try:
            kept += originals_of(entry)
        except SoftTimeLimitExceeded:
            raise
        except Exception:  # pylint: disable=broad-exception-caught
            _log.exception('an entry could not be kept as an original')
            result.skip(NOT_KEPT_NOTE)
    save_originals(db, kept)
