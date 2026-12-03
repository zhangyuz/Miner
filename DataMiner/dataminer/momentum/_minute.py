"""Local store of regular-session 1-minute bars, filled from Databento on demand within a budget.

Only entry days are needed (the order of the trigger and the day's low), so requests are per trading day for
the few tickers that triggered that day. Each day's file records which symbols were asked for, including ones
the vendor had no data for, so a re-run never pays twice. The client is injected (databento.Historical in use).
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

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
            self._cache[day] = pd.read_parquet(bars) if bars.exists() else pd.DataFrame(columns=COLUMNS)
        return self._cache[day]

    def bars(self, ticker: str, day: date) -> DataFrame | None:
        frame = self._frame(day)
        rows = frame[frame['symbol'] == to_vendor(ticker)]
        return None if rows.empty else rows

    def add(self, day: date, symbols: list[str], frame: DataFrame) -> None:
        """Merge new bars, then record the symbols as requested (the marker is written last)."""
        bars_path, marker = self._paths(day)
        merged = pd.concat([self._frame(day), frame]) if len(self._frame(day)) else frame
        _write_atomic(bars_path, lambda p: merged.to_parquet(p, engine='pyarrow'))
        self._cache[day] = merged
        names = self.requested(day) | set(symbols)
        _write_atomic(marker, lambda p: p.write_text(json.dumps(sorted(names))))
        self._requested[day] = names


class MinuteSource:
    """Callable (ticker, day) → stored minute bars or None; records days/tickers never requested as `wants`."""

    def __init__(self, store: MinuteStore):
        self.store, self.wants = store, {}

    def __call__(self, ticker: str, when: pd.Timestamp) -> DataFrame | None:
        day = when.date()
        if day < DATA_START:
            return None
        if to_vendor(ticker) not in self.store.requested(day):
            self.wants.setdefault(day, set()).add(ticker)
            return None
        return self.store.bars(ticker, day)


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
    try:
        return float(client.metadata.get_cost(symbols=symbols, **_window(day)))
    except Exception as err:  # the client is injected; its error type is not imported here
        if UNRESOLVED in str(err):
            return None
        raise


def estimate(client, plan: dict[date, list[str]]) -> dict[date, float | None]:
    """Vendor cost estimate (free call) per day; None for days with no resolvable symbol."""
    return {day: _day_cost(client, day, symbols) for day, symbols in plan.items()}


def fetch(client, plan: dict[date, list[str]], store: MinuteStore, budget: float) -> float:
    """Buy the planned days if their estimated total is within budget; return the estimated amount spent."""
    costs = estimate(client, plan)
    total = sum(c for c in costs.values() if c is not None)
    if total > budget:
        raise BudgetExceeded(f'estimated ${total:.2f} for {len(plan)} days is above the ${budget:.2f} budget')
    for day, symbols in plan.items():
        if costs[day] is None:
            store.add(day, symbols, pd.DataFrame(columns=COLUMNS))
            continue
        frame = client.timeseries.get_range(symbols=symbols, **_window(day)).to_df()
        store.add(day, symbols, rth(frame))
    return total
