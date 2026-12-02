"""Keep only intraday bars that have fully closed.

Intraday frames here use a naive-UTC index labelled with the bar *start*
(``resample_ohlcv`` uses ``label='left'``). A bar is closed once its end has
passed and the source data reaches that end. The end is the start plus the
interval, capped at the session close (13:00 ET on half days).
"""
from datetime import datetime, timedelta, timezone

import pandas as pd
from pandas import DataFrame

from .market_data._sessions import get_schedule

SOURCE_BAR = timedelta(minutes=5)


def _aware_utc(ts: datetime) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    return ts.tz_localize('UTC') if ts.tzinfo is None else ts.tz_convert('UTC')


def drop_incomplete_source_bars(bars: DataFrame, now_utc: datetime,
                                bar: timedelta = SOURCE_BAR) -> DataFrame:
    """Drop source bars that are still forming (``start + bar > now``)."""
    if bars.empty:
        return bars
    starts = pd.DatetimeIndex(bars.index).tz_localize('UTC')
    return bars[starts + bar <= _aware_utc(now_utc)].copy()


def bar_ends(index: pd.DatetimeIndex, interval: timedelta) -> pd.Series:
    """Aware-UTC end of each bar: start + interval, capped at that session's close."""
    starts = pd.DatetimeIndex(index).tz_localize('UTC')
    session_dates = pd.Series(starts.tz_convert('America/New_York').tz_localize(None).normalize())
    closes = get_schedule().closes_for(session_dates)
    nominal = pd.Series(starts + interval)
    return pd.Series(nominal.where(nominal <= closes, closes).to_numpy(), index=index)


def drop_unclosed_bars(bars: DataFrame, interval: timedelta, now_utc: datetime,
                       source_end: datetime | None = None) -> DataFrame:
    """Keep bars whose end is at or before both ``now_utc`` and ``source_end``.

    ``source_end`` is where the underlying 5m data stops (last 5m start + 5m). A bar
    ending after it is missing its last source bar, for example when the data
    provider lags just after a boundary, so it is not treated as closed yet.
    """
    if bars.empty:
        return bars
    limit = _aware_utc(now_utc)
    if source_end is not None:
        limit = min(limit, _aware_utc(source_end))
    return bars[(bar_ends(bars.index, interval) <= limit).to_numpy()].copy()
