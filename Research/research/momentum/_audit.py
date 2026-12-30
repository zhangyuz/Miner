"""Data audit, raw-price restoration and frozen snapshots (spec §6.2, PRD DATA-01..04).

Only `read_raw_docs` touches MongoDB (read-only). Everything else is a pure function over frames.

Stored Yahoo bars are split- and dividend-adjusted *as of the moment each bar was fetched* and never
re-fetched. The ObjectId creation time of each document is that moment (`fetched_at`, our
available_at proxy). Restoration undoes, per bar, exactly the events Yahoo had applied: those in
(bar date, fetched_at]. Research prices are then re-adjusted for splits only, to the sample end.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd
from pandas import DataFrame

ISSUE_COLUMNS = ['ticker', 'date', 'code']
BAD_TICK_RATIO = 5.0
BAD_TICK_NEIGHBOURS = 5
PRICE_COLUMNS = ['open', 'high', 'low', 'close']


# ---------------------------------------------------------------- MongoDB boundary (read-only)

def _trade_date_key(day: date) -> str:
    return day.strftime('%Y,%m,%d')


def _latest_quote_types(db, tickers: list[str]) -> dict[str, str]:
    cursor = db['ticker_daily_info'].find(
        {'ticker': {'$in': tickers}, 'interval': '1d', 'quoteType': {'$exists': True}},
        {'_id': 0, 'ticker': 1, 'quoteType': 1, 'trade_date': 1}).sort('trade_date', 1)
    return {doc['ticker']: doc['quoteType'] for doc in cursor}  # later dates overwrite earlier ones


def _sectors(db, tickers: list[str]) -> dict[str, str]:
    cursor = db['ticker'].find({'ticker': {'$in': tickers}}, {'_id': 0, 'ticker': 1, 'sector': 1})
    return {doc['ticker']: doc.get('sector') or '' for doc in cursor}


def read_raw_docs(db, tickers: Iterable[str], start: date, end: date) -> DataFrame:
    """Daily rows as stored, plus fetched_at (ObjectId time, naive UTC) and per-ticker quote_type/sector."""
    tickers = sorted(set(tickers))
    query = {'ticker': {'$in': tickers}, 'interval': '1d',
             'trade_date': {'$gte': _trade_date_key(start), '$lte': _trade_date_key(end) + ',99'}}
    fields = ['ticker', 'trade_date', *PRICE_COLUMNS, 'volume', 'dividends', 'stock_splits']
    docs = list(db['ticker_daily_info'].find(query, {f: 1 for f in [*fields, 'refreshed_at']}))
    frame = pd.DataFrame(docs, columns=['_id', *fields, 'refreshed_at'])
    # a split refresh rewrote the prices in place: they were fetched then, not when the document was created
    frame['fetched_at'] = [r if isinstance(r, datetime) else oid.generation_time.replace(tzinfo=None)
                           for oid, r in zip(frame['_id'], frame['refreshed_at'])]
    frame = frame.drop(columns='refreshed_at')
    frame['date'] = pd.to_datetime(frame['trade_date'].str[:10], format='%Y,%m,%d')
    frame[['dividends', 'stock_splits']] = frame[['dividends', 'stock_splits']].fillna(0.0)
    frame['quote_type'] = frame['ticker'].map(_latest_quote_types(db, tickers))
    frame['sector'] = frame['ticker'].map(_sectors(db, tickers))
    return frame.drop(columns=['_id', 'trade_date'])


# ---------------------------------------------------------------- audit

def _issues(rows: DataFrame, code: str) -> DataFrame:
    return pd.DataFrame({'ticker': rows['ticker'].to_numpy(), 'date': rows['date'].to_numpy(), 'code': code})


def _drop_duplicates(raw: DataFrame) -> tuple[DataFrame, DataFrame]:
    ordered = raw.sort_values(['ticker', 'date', 'fetched_at'])
    dup = ordered.duplicated(['ticker', 'date'], keep='last')
    return ordered[~dup], _issues(ordered[dup], 'duplicate')


def _ohlc_invalid(rows: DataFrame) -> pd.Series:
    o, h, l, c = (rows[k] for k in PRICE_COLUMNS)
    bad = (h < np.maximum(o, c)) | (l > np.minimum(o, c)) | (rows['volume'] < 0)
    return bad | (rows[PRICE_COLUMNS] <= 0).any(axis=1) | rows[PRICE_COLUMNS].isna().any(axis=1)


def _bad_ticks_one(g: DataFrame) -> pd.Series:
    close = g['close'].reset_index(drop=True)
    k = BAD_TICK_NEIGHBOURS
    neighbours = pd.concat([close.shift(i) for i in [*range(1, k + 1), *range(-k, 0)]], axis=1)
    ratio = close / neighbours.median(axis=1)
    split = g['stock_splits'].reset_index(drop=True) != 0
    near_split = split | split.shift(1, fill_value=False) | split.shift(-1, fill_value=False)
    flagged = ((ratio >= BAD_TICK_RATIO) | (ratio <= 1 / BAD_TICK_RATIO)) & ~near_split
    return pd.Series(flagged.to_numpy(), index=g.index)


def _bad_ticks(rows: DataFrame) -> pd.Series:
    """Close ≥5× or ≤1/5 the median of the 5 closes on each side, with no split within ±1 session."""
    if rows.empty:
        return pd.Series(False, index=rows.index)
    return pd.concat([_bad_ticks_one(g) for _, g in rows.groupby('ticker')]).reindex(rows.index)


def _missing_sessions(rows: DataFrame, calendar: pd.DatetimeIndex) -> DataFrame:
    frames = []
    for ticker, g in rows.groupby('ticker'):
        span = calendar[(calendar >= g['date'].min()) & (calendar <= g['date'].max())]
        missing = span.difference(pd.DatetimeIndex(g['date']))
        frames.append(pd.DataFrame({'ticker': ticker, 'date': missing, 'code': 'missing_session'}))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=ISSUE_COLUMNS)


def audit_frame(raw: DataFrame, calendar: pd.DatetimeIndex) -> tuple[DataFrame, DataFrame]:
    """Return (clean rows, issues). Codes: duplicate, ohlc_invalid, bad_tick, missing_session."""
    rows, dup_issues = _drop_duplicates(raw)
    invalid = _ohlc_invalid(rows)
    rows, invalid_rows = rows[~invalid], rows[invalid]
    bad = _bad_ticks(rows)
    rows, bad_rows = rows[~bad], rows[bad]
    issues = pd.concat([dup_issues, _issues(invalid_rows, 'ohlc_invalid'), _issues(bad_rows, 'bad_tick'),
                        _missing_sessions(raw, calendar)], ignore_index=True)
    return rows.reset_index(drop=True), issues[ISSUE_COLUMNS]


# ---------------------------------------------------------------- restoration

def _between(event_dates: np.ndarray, multipliers: np.ndarray, start: np.ndarray, end: np.ndarray) -> np.ndarray:
    """Product of the multipliers of events dated in (start, end], per bar."""
    log_cum = np.concatenate([[0.0], np.cumsum(np.log(multipliers))])
    lo = np.searchsorted(event_dates, start, side='right')
    hi = np.searchsorted(event_dates, end, side='right')
    return np.exp(log_cum[hi] - log_cum[lo])


def _dividend_multipliers(dates: np.ndarray, fetched: np.ndarray, close: np.ndarray, dividends: np.ndarray,
                          split_mult: np.ndarray) -> np.ndarray:
    """Yahoo's m = 1 - d / raw prior close, solved from stored (adjusted) prior closes, latest event first.

    The prior bar was stored as raw × m × P, where P is the product of the other events Yahoo had applied
    to it (those in (prior date, its fetch time]); hence m = stored / (stored + d × P).
    """
    mult = split_mult.copy()
    for i in np.flatnonzero(dividends > 0)[::-1]:
        if i == 0:
            continue  # no prior bar in the sample: nothing earlier to restore
        known = mult.copy()
        known[i] = split_mult[i]  # this dividend itself is the unknown
        rest = _between(dates, known, dates[i - 1:i], fetched[i - 1:i])[0]
        mult[i] = split_mult[i] * close[i - 1] / (close[i - 1] + dividends[i] * rest)
    return mult


def _restore_ticker(g: DataFrame) -> DataFrame:
    g = g.sort_values('date').reset_index(drop=True)
    dates = g['date'].to_numpy('datetime64[ns]')
    fetched = g['fetched_at'].dt.normalize().to_numpy('datetime64[ns]')
    splits = g['stock_splits'].where(g['stock_splits'] > 0, 1.0).to_numpy(float)
    price_mult = _dividend_multipliers(dates, fetched, g['close'].to_numpy(float),
                                       g['dividends'].to_numpy(float), 1 / splits)
    price_factor = _between(dates, price_mult, dates, fetched)
    vol_factor = _between(dates, splits, dates, fetched)
    to_end = _between(dates, splits, dates, np.full(len(dates), dates[-1]))  # Π splits in (d, sample end]
    out = g.copy()
    for col in PRICE_COLUMNS:
        out[f'raw_{col}'] = g[col] / price_factor
        out[col] = out[f'raw_{col}'] / to_end
    out['raw_volume'] = g['volume'] / vol_factor
    out['volume'] = out['raw_volume'] * to_end
    return out


def restore_prices(clean: DataFrame) -> DataFrame:
    """Add raw_* (as traded) and split-only-adjusted OHLCV, per ticker."""
    return pd.concat([_restore_ticker(g) for _, g in clean.groupby('ticker')], ignore_index=True)


SPLIT_MIN_RATIO = 1.5  # smaller ratios (stock dividends) move the price too little to judge against daily noise
FAILED_SPAN = 127  # sessions whose windows reach back across a failed event (MomentumConfig.min_history)


def _failed_events(g: DataFrame) -> np.ndarray:
    """Split events where the restored raw close did not jump by the split ratio (phantom or mis-encoded)."""
    split = g['stock_splits'].to_numpy(float)
    step = (g['raw_close'] / g['raw_close'].shift(1)).to_numpy(float)
    big = (split >= SPLIT_MIN_RATIO) | ((split > 0) & (split <= 1 / SPLIT_MIN_RATIO))
    with np.errstate(divide='ignore', invalid='ignore'):
        miss = np.abs(np.log(step) + np.log(split)) > 0.5 * np.abs(np.log(split))
    return np.flatnonzero(big & miss)


def restore_failures(frame: DataFrame, span: int = FAILED_SPAN) -> tuple[DataFrame, DataFrame, float]:
    """Drop the bar of each failed split restoration (spec 6.2). The gap invalidates every window across it, so the
    name leaves the ranking for `span` sessions; returns (kept, issues, dollar-volume share of those intervals)."""
    drop, excluded = [], []
    for _, g in frame.sort_values(['ticker', 'date']).groupby('ticker'):
        for pos in _failed_events(g):
            drop.append(g.index[pos])
            excluded.extend(g.index[pos:pos + span])
    dollars = frame['raw_close'] * frame['raw_volume']
    share = float(dollars.loc[sorted(set(excluded))].sum() / dollars.sum()) if excluded else 0.0
    return frame.drop(index=drop), _issues(frame.loc[drop], 'restore_failed')[ISSUE_COLUMNS], share


# ---------------------------------------------------------------- windows and snapshots

def valid_window(dates: pd.DatetimeIndex, calendar: pd.DatetimeIndex, end: pd.Timestamp, n: int) -> bool:
    """True only if all n calendar sessions ending at `end` are present in `dates`."""
    sessions = calendar[calendar <= end][-n:]
    return len(sessions) == n and sessions.isin(dates).all()


def write_snapshot(frame: DataFrame, issues: DataFrame, path: Path) -> str:
    """Write frame (and issues next to it) as Parquet; return the sha256 of the frame file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(path, index=False)
    issues.to_parquet(path.with_suffix('.issues.parquet'), index=False)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_snapshot(path: Path) -> DataFrame:
    return pd.read_parquet(path)
