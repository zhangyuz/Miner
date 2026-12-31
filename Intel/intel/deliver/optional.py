from __future__ import annotations

import logging
from collections.abc import Callable

from celery.exceptions import SoftTimeLimitExceeded

from intel.contracts import RoundResult

log = logging.getLogger(__name__)


def optional[T](part: Callable[[], T], note: str, result: RoundResult) -> T | None:
    """A mail goes out without a part that failed."""
    try:
        return part()
    except SoftTimeLimitExceeded:
        raise
    except Exception as error:  # pylint: disable=broad-exception-caught
        log.exception(note)
        result.skip(f'{note}: {error}')
        return None
