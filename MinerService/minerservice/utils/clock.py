import math
from datetime import datetime, timezone
from typing import Any

_FIRST_MILLISECONDS = 100_000_000_000


def utc_text() -> str:
    return datetime.now(timezone.utc).isoformat()


def epoch_text(epoch: Any) -> str:
    """ISO text of an epoch in seconds or milliseconds; the current time when there is none."""
    try:
        seconds = float(epoch or 0) or math.nan
        if seconds >= _FIRST_MILLISECONDS:
            seconds /= 1000
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return utc_text()


def parse_time(text: str) -> datetime:
    """A text without an offset was written before times were stored in UTC, and is local."""
    return datetime.fromisoformat(text).astimezone(timezone.utc)
