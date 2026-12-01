"""Read native bars from MongoDB and materialize requested intervals.

Frames produced here share one layout, one row per bar, chronological:

- ``timestamp``: aware UTC period end (exclusive right edge of the bar)
- ``session_date``: NY session date, naive midnight
- ``open``, ``high``, ``low``, ``close``, ``volume``, ``amount_estimate``
- ``period_closed``: whether the period has ended at ``now``
"""

from __future__ import annotations

import hashlib
from datetime import datetime

import numpy as np
import pandas as pd

from ._contracts import Interval, NativeInterval
from ._sessions import NEW_YORK, XnysSchedule, to_new_york_date

BAR_COLLECTION = "bar"
DAILY_COLLECTION = "ticker_daily_info"
PRICE_COLUMNS = ["open", "high", "low", "close", "volume"]
FIVE_MINUTES = pd.Timedelta(minutes=5)
_FRAME_COLUMNS = ["timestamp", "session_date", *PRICE_COLUMNS, "amount_estimate", "period_closed"]


def load_native(db, ticker: str, native: NativeInterval) -> pd.DataFrame:
    """Raw stored rows for one ticker, sorted, de-duplicated; columns ``key`` + prices.

    ``key`` is epoch seconds of the bar start (5m) or the trade date (1d, naive midnight).
    """
    projection = {"_id": 0, **{name: 1 for name in PRICE_COLUMNS}}
    if native is NativeInterval.FIVE_MINUTES:
        cursor = db[BAR_COLLECTION].find({"ticker": ticker, "interval": "5m"},
                                         {**projection, "timestamp": 1}).sort("timestamp", 1)
        frame = pd.DataFrame(list(cursor), columns=["timestamp", *PRICE_COLUMNS])
        frame = frame.rename(columns={"timestamp": "key"})
        frame["key"] = pd.to_numeric(frame["key"], errors="coerce").astype("Int64")
    else:
        cursor = db[DAILY_COLLECTION].find({"ticker": ticker},
                                           {**projection, "trade_date": 1}).sort("trade_date", 1)
        frame = pd.DataFrame(list(cursor), columns=["trade_date", *PRICE_COLUMNS])
        # ComplexDateTimeField: 'YYYY,MM,DD,HH,MM,SS,ffffff'
        frame["key"] = pd.to_datetime(frame["trade_date"].astype(str).str[:10], format="%Y,%m,%d",
                                      errors="coerce")
        frame = frame.drop(columns=["trade_date"])
    frame = frame.dropna(subset=["key"])
    frame[PRICE_COLUMNS] = frame[PRICE_COLUMNS].apply(pd.to_numeric, errors="coerce").astype("float64")
    frame = frame.drop_duplicates(subset="key", keep="last").sort_values("key", kind="stable")
    return frame[["key", *PRICE_COLUMNS]].reset_index(drop=True)


def source_digest(raw: pd.DataFrame, upto_key) -> str:
    """Hash of stored rows with ``key <= upto_key``; changes if any of them change."""
    part = raw[raw["key"] <= upto_key]
    digest = hashlib.sha256()
    keys = part["key"]
    digest.update(np.asarray(keys.astype("int64") if keys.dtype != "Int64" else keys.astype("int64")).tobytes())
    digest.update(np.ascontiguousarray(part[PRICE_COLUMNS].to_numpy("float64")).tobytes())
    return digest.hexdigest()


def canonical_native(raw: pd.DataFrame, native: NativeInterval, schedule: XnysSchedule,
                     now_utc: datetime) -> pd.DataFrame:
    """Normalize stored rows to period-end UTC timestamps within regular sessions."""
    now = pd.Timestamp(now_utc)
    if native is NativeInterval.FIVE_MINUTES:
        start = pd.to_datetime(raw["key"].astype("int64"), unit="s", utc=True)
        frame = raw[PRICE_COLUMNS].copy()
        frame["period_start"] = start
        frame["timestamp"] = start + FIVE_MINUTES
        frame["session_date"] = to_new_york_date(start)
        sessions = schedule.frame
        opens = frame["session_date"].map(sessions["open"])
        closes = frame["session_date"].map(sessions["close"])
        regular = opens.notna() & (start >= opens) & (frame["timestamp"] <= closes)
        frame = frame[regular.fillna(False).astype(bool)].copy()
        frame["session_open"] = opens[frame.index].astype("datetime64[ns, UTC]")
        frame["session_close"] = closes[frame.index].astype("datetime64[ns, UTC]")
    else:
        frame = raw[PRICE_COLUMNS].copy()
        frame["session_date"] = raw["key"]
        frame["timestamp"] = schedule.closes_for(raw["key"])
    frame["amount_estimate"] = (frame["high"] + frame["low"] + frame["close"]) / 3 * frame["volume"]
    frame["period_closed"] = frame["timestamp"] <= now
    return frame.reset_index(drop=True)


def materialize(native_frame: pd.DataFrame, interval: Interval, schedule: XnysSchedule,
                now_utc: datetime) -> pd.DataFrame:
    """Build the requested interval from canonical native bars (complete buckets)."""
    if not interval.is_derived:
        return native_frame[_FRAME_COLUMNS].reset_index(drop=True)
    if native_frame.empty:
        return pd.DataFrame(columns=_FRAME_COLUMNS)
    now = pd.Timestamp(now_utc)
    frame = native_frame
    if interval.is_intraday:
        length = pd.Timedelta(minutes=interval.minutes)
        bucket = ((frame["period_start"] - frame["session_open"]) // length).astype("int64")
        keys = [frame["session_date"], bucket]
        grouped = frame.groupby(keys, sort=True)
        out = _aggregate(grouped)
        first = grouped[["session_open", "session_close"]].first()
        nominal_end = first["session_open"] + (out.index.get_level_values(1) + 1) * length
        out["timestamp"] = np.minimum(nominal_end.to_numpy(), first["session_close"].to_numpy())
        out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True)
        out["session_date"] = out.index.get_level_values(0)
    else:
        freq = "W-FRI" if interval is Interval.W1 else "M"
        period = frame["session_date"].dt.to_period(freq)
        grouped = frame.groupby(period, sort=True)
        out = _aggregate(grouped)
        last = grouped[["timestamp", "session_date"]].last()
        scheduled_end = schedule.period_last_close(last["session_date"], freq)
        out["session_date"] = last["session_date"]
        # A finished period ends at its last included session; an open one at its scheduled end.
        out["timestamp"] = last["timestamp"].where(scheduled_end.isna() | (scheduled_end <= now), scheduled_end)
        out["timestamp"] = pd.to_datetime(out["timestamp"], utc=True)
    out["period_closed"] = out["timestamp"] <= now
    return out.reset_index(drop=True)[_FRAME_COLUMNS]


def _aggregate(grouped) -> pd.DataFrame:
    out = grouped.agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                      close=("close", "last"))
    out["volume"] = grouped["volume"].sum(min_count=1)
    out["amount_estimate"] = grouped["amount_estimate"].sum(min_count=1)
    return out


def new_york_iso(timestamps: pd.Series) -> pd.Series:
    return timestamps.dt.tz_convert(NEW_YORK)
