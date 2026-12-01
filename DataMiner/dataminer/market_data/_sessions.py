"""NYSE (XNYS) regular-session schedule, vectorized for pandas."""

from __future__ import annotations

import threading
from datetime import date, datetime, timedelta, timezone

import exchange_calendars as xcals
import pandas as pd

NEW_YORK = "America/New_York"
CALENDAR_START = "1960-01-01"
# Fallback close for a stored daily bar whose date the calendar does not list.
DEFAULT_CLOSE = pd.Timedelta(hours=16)


class XnysSchedule:
    """Official XNYS session opens/closes as aware UTC timestamps.

    Opens are always 09:30 ET; closes include early closes (13:00 ET half days).
    """

    def __init__(self, *, now_utc: datetime | None = None) -> None:
        now_utc = now_utc or datetime.now(timezone.utc)
        end = date(now_utc.year + 1, 12, 31).isoformat()
        calendar = xcals.get_calendar("XNYS", start=CALENDAR_START, end=end)
        schedule = calendar.schedule[["open", "close"]].copy()
        schedule.index = pd.DatetimeIndex(schedule.index).tz_localize(None).normalize()
        schedule.index.name = "session_date"
        self._schedule = schedule
        self.last_session = schedule.index[-1]

    @property
    def frame(self) -> pd.DataFrame:
        """All sessions: index ``session_date`` (naive midnight), columns ``open``, ``close`` (UTC)."""
        return self._schedule

    def closes_for(self, session_dates: pd.Series) -> pd.Series:
        """Close per session date; 16:00 ET for dates the calendar does not list."""
        closes = session_dates.map(self._schedule["close"])
        missing = closes.isna()
        if missing.any():
            fallback = (session_dates[missing] + DEFAULT_CLOSE).dt.tz_localize(NEW_YORK).dt.tz_convert("UTC")
            closes = closes.astype("datetime64[ns, UTC]")
            closes[missing] = fallback
        return closes.astype("datetime64[ns, UTC]")

    def latest_closed_session(self, now_utc: datetime) -> date:
        closed = self._schedule.index[self._schedule["close"] <= pd.Timestamp(now_utc)]
        return closed[-1].date()

    def sessions_between(self, first: date, last: date) -> int:
        """Number of sessions in ``[first, last]``."""
        index = self._schedule.index
        return int(((index >= pd.Timestamp(first)) & (index <= pd.Timestamp(last))).sum())

    def period_last_close(self, session_dates: pd.Series, freq: str) -> pd.Series:
        """Close of the last scheduled session in each date's week/month period."""
        index = self._schedule.index
        periods = index.to_period(freq)
        last_close = self._schedule["close"].groupby(periods).max()
        return session_dates.dt.to_period(freq).map(last_close)


_lock = threading.Lock()
_cached: tuple[date, XnysSchedule] | None = None


def get_schedule(now_utc: datetime | None = None) -> XnysSchedule:
    """Process-wide schedule, rebuilt once a day (building takes ~1 s)."""
    global _cached
    now_utc = now_utc or datetime.now(timezone.utc)
    today = now_utc.date()
    with _lock:
        if _cached is None or _cached[0] != today:
            _cached = (today, XnysSchedule(now_utc=now_utc))
        return _cached[1]


def to_new_york_date(timestamps: pd.Series) -> pd.Series:
    """Naive-midnight NY calendar date of aware UTC timestamps."""
    return timestamps.dt.tz_convert(NEW_YORK).dt.tz_localize(None).dt.normalize()


ONE_DAY = timedelta(days=1)
