from datetime import datetime, timezone
from typing import Any

_FIRST_MILLISECONDS = 100_000_000_000


def utc_text() -> str:
    return datetime.now(timezone.utc).isoformat()


def epoch_text(epoch: Any) -> str:
    """ISO text of an epoch in seconds or milliseconds; the current time when there is none."""
    try:
        value = float(epoch or 0)
    except (TypeError, ValueError):
        value = 0
    if not value:
        return utc_text()
    return datetime.fromtimestamp(value / 1000 if value >= _FIRST_MILLISECONDS else value, timezone.utc).isoformat()


def parse_time(text: str) -> datetime:
    """A text without an offset was written before times were stored in UTC, and is local."""
    return datetime.fromisoformat(text).astimezone(timezone.utc)
