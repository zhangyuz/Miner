"""Local store of regular-session 1-minute bars, filled from Databento on demand within a budget.

Only entry days are needed (the order of the trigger and the day's low), so requests are per trading day for
the few tickers that triggered that day. Each day's file records which symbols were asked for, including ones
the vendor had no data for, so a re-run never pays twice. The client is injected (databento.Historical in use).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
from pandas import DataFrame

DATASET = 'XNAS.ITCH'  # Nasdaq-venue trades only
DATA_START = date(2018, 5, 1)  # first day of XNAS.ITCH ohlcv-1m history
SCHEMA = 'ohlcv-1m'
NY = 'America/New_York'
COLUMNS = ['symbol', 'open', 'high', 'low', 'close', 'volume']


class BudgetExceeded(RuntimeError):
    """The estimated cost of a fetch is above the budget; nothing was bought."""


def to_vendor(ticker: str) -> str:
    """Yahoo ticker → Databento raw symbol (class shares use a dot)."""
    return ticker.replace('-', '.')


def rth(frame: DataFrame) -> DataFrame:
    """Vendor frame → regular-session (09:30–16:00 New York) bars indexed by New York time."""
    out = frame.tz_convert(NY) if frame.index.tz is not None else frame.tz_localize('UTC').tz_convert(NY)
    minutes = out.index.hour * 60 + out.index.minute
    out = out[(minutes >= 9 * 60 + 30) & (minutes < 16 * 60)]
    return out[COLUMNS].rename_axis('ts')


def _empty_minutes() -> DataFrame:
    return DataFrame(columns=COLUMNS, index=pd.DatetimeIndex([], tz=NY, name='ts'))


def _write_atomic(path: Path, write) -> None:
    tmp = path.with_name(path.name + '.tmp')
    write(tmp)
    os.replace(tmp, path)


class MinuteStore:
    """root/<dataset>/<YYYY-MM-DD>.parquet (bars) and .json (symbols requested)."""

    def __init__(self, root: Path, dataset: str = DATASET):
        self.dir = Path(root) / dataset
        self.dir.mkdir(parents=True, exist_ok=True)
        self._cache: dict[date, DataFrame] = {}
        self._requested: dict[date, set[str]] = {}

    def _paths(self, day: date) -> tuple[Path, Path]:
        stem = self.dir / day.isoformat()
        return stem.with_suffix('.parquet'), stem.with_suffix('.json')

    def requested(self, day: date) -> set[str]:
        if day not in self._requested:
            marker = self._paths(day)[1]
            self._requested[day] = set(json.loads(marker.read_text())) if marker.exists() else set()
        return self._requested[day]

    def _frame(self, day: date) -> DataFrame:
        if day not in self._cache:
            bars = self._paths(day)[0]
            frame = pd.read_parquet(bars) if bars.exists() else _empty_minutes()
            self._cache[day] = frame if len(frame) else _empty_minutes()
        return self._cache[day]

    def bars(self, ticker: str, day: date) -> DataFrame | None:
        frame = self._frame(day)
        rows = frame[frame['symbol'] == to_vendor(ticker)]
        return None if rows.empty else rows

    def add(self, day: date, symbols: list[str], frame: DataFrame) -> None:
        """Merge new bars, then record the symbols as requested (the marker is written last)."""
        bars_path, marker = self._paths(day)
        old = self._frame(day)
        merged = frame if not len(old) else old if not len(frame) else pd.concat([old, frame])
        _write_atomic(bars_path, lambda p: merged.to_parquet(p, engine='pyarrow'))
        self._cache[day] = merged
        names = self.requested(day) | set(symbols)
        _write_atomic(marker, lambda p: p.write_text(json.dumps(sorted(names))))
        self._requested[day] = names


ADV_SESSIONS = 20
SESSION_MINUTES = 390


class VenueDaily:
    """Daily venue volume (same venue as the minute bars), the RVOL baseline: root/<dataset>/daily.{parquet,json}."""

    def __init__(self, root: Path, dataset: str = DATASET):
        folder = Path(root) / dataset
        folder.mkdir(parents=True, exist_ok=True)
        self._bars, self._marker = folder / 'daily.parquet', folder / 'daily.json'
        self._frame = pd.read_parquet(self._bars) if self._bars.exists() else pd.DataFrame(
            {'symbol': pd.Series(dtype=str), 'date': pd.Series(dtype='datetime64[ns]'), 'volume': pd.Series(dtype=float)})
        self._requested = set(json.loads(self._marker.read_text())) if self._marker.exists() else set()
        self._by_symbol: dict[str, pd.Series] = {}

    def requested(self) -> set[str]:
        return set(self._requested)

    def add(self, symbols: list[str], frame: DataFrame) -> None:
        rows = pd.DataFrame({'symbol': frame['symbol'].to_numpy(),
                             'date': frame.index.tz_convert(None).normalize() if frame.index.tz is not None
                             else frame.index.normalize(), 'volume': frame['volume'].to_numpy(float)})
        self._frame = pd.concat([self._frame, rows], ignore_index=True) if len(self._frame) else rows
        _write_atomic(self._bars, lambda p: self._frame.to_parquet(p, engine='pyarrow'))
        self._requested |= set(symbols)
        _write_atomic(self._marker, lambda p: p.write_text(json.dumps(sorted(self._requested))))
        self._by_symbol.clear()

    def adv(self, ticker: str, day: date, n: int = ADV_SESSIONS) -> float | None:
        """Mean venue volume of the n sessions before `day`; None without n sessions of history."""
        symbol = to_vendor(ticker)
        if symbol not in self._by_symbol:
            rows = self._frame[self._frame['symbol'] == symbol]
            self._by_symbol[symbol] = rows.set_index('date')['volume'].sort_index()
        prior = self._by_symbol[symbol].loc[:pd.Timestamp(day) - pd.Timedelta(days=1)].tail(n)
        return float(prior.mean()) if len(prior) == n else None


def fetch_venue_daily(client, tickers: list[str], start: date, end: date, venue: VenueDaily, budget: float,
                      chunk: int = 200) -> float:
    """Buy daily venue bars start..end for tickers not requested before, in symbol chunks, within budget."""
    missing = sorted({to_vendor(t) for t in tickers} - venue.requested())
    window = {'dataset': DATASET, 'schema': 'ohlcv-1d', 'stype_in': 'raw_symbol', 'start': start.isoformat(),
              'end': end.isoformat()}
    batches = [missing[i:i + chunk] for i in range(0, len(missing), chunk)]
    costs = [_cost(client, batch, window) for batch in batches]
    total = sum(c for c in costs if c is not None)
    if total > budget:
        raise BudgetExceeded(f'estimated ${total:.2f} for {len(missing)} symbols is above the ${budget:.2f} budget')
    for batch, cost in zip(batches, costs):
        frame = DataFrame(columns=COLUMNS) if cost is None else client.timeseries.get_range(
            symbols=batch, **window).to_df()
        venue.add(batch, frame if len(frame) else _empty_daily())
    return total


def _empty_daily() -> DataFrame:
    return DataFrame({'volume': [], 'symbol': []}, index=pd.DatetimeIndex([], tz='UTC'))


def volume_profile(store: MinuteStore, start: date, end: date) -> np.ndarray:
    """Median cumulative share of the day's venue volume reached by each session minute, over stored days
    start..end; minutes without a bar carry the previous share."""
    shares = []
    for path in sorted(store.dir.glob('????-??-??.parquet')):  # day files only, not daily.parquet
        day = date.fromisoformat(path.stem)
        if not start <= day <= end:
            continue
        frame = store._frame(day)
        if not len(frame):
            continue
        mins = frame.index.hour * 60 + frame.index.minute - (9 * 60 + 30)
        for _, g in frame.assign(m=mins).groupby('symbol'):
            total = g['volume'].sum()
            if total <= 0:
                continue
            share = np.full(SESSION_MINUTES, np.nan, dtype=np.float32)
            share[g['m'].to_numpy()] = (g['volume'].cumsum() / total).to_numpy()
            shares.append(pd.Series(share).ffill().fillna(0.0).to_numpy(np.float32))
    return np.median(np.vstack(shares), axis=0).astype(float)


class MinuteSource:
    """Callable (ticker, day) → stored minute bars or None; records days/tickers never requested as `wants`.
    With a venue-volume store and a profile, bars carry attrs['expected_cum'] (the RVOL denominator)."""

    def __init__(self, store: MinuteStore, venue: VenueDaily | None = None, profile: np.ndarray | None = None):
        self.store, self.wants, self.venue, self.profile = store, {}, venue, profile
        self._served: dict[tuple[str, date], str] = {}

    def __call__(self, ticker: str, when: pd.Timestamp) -> DataFrame | None:
        day = when.date()
        bars = self._lookup(ticker, day)
        self._served[(ticker, day)] = _fingerprint(bars)
        return bars

    def _lookup(self, ticker: str, day: date) -> DataFrame | None:
        if day < DATA_START:
            return None
        if to_vendor(ticker) not in self.store.requested(day):
            self.wants.setdefault(day, set()).add(ticker)
            return None
        bars = self.store.bars(ticker, day)
        return bars if bars is None else self._with_expected(ticker, day, bars)

    def digest(self) -> str:
        """sha256 over every (ticker, day) served and what was served for it (bars and RVOL baseline): the
        provenance of a minute-mode run, independent of call order."""
        lines = '\n'.join(f'{t}|{d}|{fp}' for (t, d), fp in sorted(self._served.items()))
        return hashlib.sha256(lines.encode()).hexdigest()

    def _with_expected(self, ticker: str, day: date, bars: DataFrame) -> DataFrame:
        base = None if self.venue is None or self.profile is None else self.venue.adv(ticker, day)
        if base is None:
            return bars
        out = bars.copy()
        mins = bars.index.hour * 60 + bars.index.minute - (9 * 60 + 30)
        out.attrs['expected_cum'] = base * self.profile[np.asarray(mins)]
        return out


def _fingerprint(bars: DataFrame | None) -> str:
    if bars is None:
        return 'none'
    h = hashlib.sha256(pd.util.hash_pandas_object(bars, index=True).to_numpy().tobytes())
    h.update(np.asarray(bars.attrs.get('expected_cum', []), dtype=float).tobytes())
    return h.hexdigest()


def plan_requests(wants: dict[date, set[str]], store: MinuteStore) -> dict[date, list[str]]:
    """Vendor symbols per day that have not been requested before."""
    plan = {}
    for day, tickers in sorted(wants.items()):
        missing = sorted({to_vendor(t) for t in tickers} - store.requested(day))
        if missing:
            plan[day] = missing
    return plan


def _window(day: date) -> dict:
    start = pd.Timestamp(f'{day} 09:30', tz=NY).isoformat()
    end = pd.Timestamp(f'{day} 16:00', tz=NY).isoformat()
    return {'dataset': DATASET, 'schema': SCHEMA, 'stype_in': 'raw_symbol', 'start': start, 'end': end}


UNRESOLVED = 'symbology_invalid_request'  # vendor 422: none of the day's symbols exist on the venue


def _day_cost(client, day: date, symbols: list[str]) -> float | None:
    """Estimated cost, or None when no symbol resolves (nothing to buy)."""
    return _cost(client, symbols, _window(day))


def _cost(client, symbols: list[str], window: dict) -> float | None:
    try:
        return float(client.metadata.get_cost(symbols=symbols, **window))
    except Exception as err:  # the client is injected; its error type is not imported here
        if UNRESOLVED in str(err):
            return None
        raise


WORKERS = 8  # concurrent vendor requests: billing is per symbol-day, so concurrency costs nothing extra


def estimate(client, plan: dict[date, list[str]], workers: int = WORKERS) -> dict[date, float | None]:
    """Vendor cost estimate (free call) per day; None for days with no resolvable symbol."""
    with ThreadPoolExecutor(workers) as pool:
        costs = pool.map(lambda item: _day_cost(client, *item), plan.items())
        return dict(zip(plan, costs))


def fetch(client, plan: dict[date, list[str]], store: MinuteStore, budget: float,
          costs: dict[date, float | None] | None = None, workers: int = WORKERS) -> float:
    """Buy the planned days if their estimated total (`costs`, estimated here when not given) is within budget;
    return that total. Days are downloaded concurrently and stored one at a time, as each arrives."""
    costs = estimate(client, plan, workers) if costs is None else costs
    total = sum(c for c in costs.values() if c is not None)
    if total > budget:
        raise BudgetExceeded(f'estimated ${total:.2f} for {len(plan)} days is above the ${budget:.2f} budget')
    for day in (d for d in plan if costs[d] is None):
        store.add(day, plan[day], _empty_minutes())
    failed = None
    with ThreadPoolExecutor(workers) as pool:
        pending = {pool.submit(lambda d: client.timeseries.get_range(symbols=plan[d], **_window(d)).to_df(), day): day
                   for day in plan if costs[day] is not None}
        for done in as_completed(pending):  # store each paid day as it arrives, even when another day fails
            day = pending[done]
            if done.exception() is not None:
                failed = failed or done.exception()
                continue
            store.add(day, plan[day], rth(done.result()))
    if failed is not None:
        raise failed
    return total


def merge_wants(*sources: MinuteSource) -> dict[date, set[str]]:
    """Union of the entry days (and tickers) several sources were asked for and could not serve."""
    out: dict[date, set[str]] = {}
    for source in sources:
        for day, tickers in source.wants.items():
            out.setdefault(day, set()).update(tickers)
    return out
