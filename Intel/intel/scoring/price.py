"""Theme basket weights and price confirmation (spec §2.3 价格确认, §9.2 basket).

Weights: a member's share of the basket's mentions, capped at ``theme.basket_max_weight``.

Bars: daily bars from ``ticker_daily_info`` (written by DataMiner, read-only here): ``interval``
``'1d'``, ``trade_date`` a ``'YYYY,MM,DD,HH,MM,SS,ffffff'`` string, split/dividend-adjusted
``close`` (yfinance ``auto_adjust``). Trade dates in this module are ``YYYYMMDD`` strings.
Look-ahead guard: nothing dated after ``as_of`` is read, and the pure functions drop such bars
again if a caller hands them in.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

from pydantic import TypeAdapter
from pymongo.database import Database

from intel.contracts import BasketMember, Symbol

_SYMBOL = TypeAdapter(Symbol)


def basket_weights(mention_counts: Mapping[str, float], *, max_weight: float,
                   min_members: int = 1, max_members: int | None = None) -> list[BasketMember]:
    """Mention-share weights, each capped at ``max_weight``; deterministic for equal input.

    Keys are normalized symbols (``$nvda`` and ``NVDA`` are one member); counts that are not
    finite and positive are dropped. The ``max_members`` most-mentioned symbols are kept (ties by
    symbol), fewer than ``min_members`` gives ``[]``. Weight above the cap is handed to the
    uncapped members in proportion to their counts, repeatedly, until none exceeds it.

    With fewer than ``ceil(1 / max_weight)`` members (4 at the default 0.25) every member sits at
    the cap and the weights sum below 1. That is deliberate: no single stock carries more than the
    cap. Code that computes a basket return must divide by the sum of the weights it used
    (``confirm_from_bars`` and ``forward_excess`` do).

    Returns members sorted by weight descending, then symbol.
    """
    merged: dict[str, float] = {}
    for key, count in mention_counts.items():
        count = float(count)
        if math.isfinite(count) and count > 0:
            sym = _SYMBOL.validate_python(key)
            merged[sym] = merged.get(sym, 0.0) + count
    ranked = sorted(merged.items(), key=lambda kv: (-kv[1], kv[0]))
    if max_members is not None:
        ranked = ranked[:max_members]
    if not ranked or len(ranked) < min_members:
        return []

    weights: dict[str, float] = {}
    remaining, mass = ranked, 1.0
    while remaining:
        total = sum(count for _, count in remaining)
        over = [sym for sym, count in remaining if mass * count / total > max_weight]
        if not over:
            for sym, count in remaining:
                weights[sym] = min(max_weight, mass * count / total)
            break
        for sym in over:
            weights[sym] = max_weight
        mass -= max_weight * len(over)
        remaining = [(sym, count) for sym, count in remaining if sym not in over]
    return [BasketMember(symbol=sym, weight=w)
            for sym, w in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0]))]


DAILY_COLLECTION = 'ticker_daily_info'


@dataclass(frozen=True)
class Bar:
    date: str                 # YYYYMMDD session date
    close: float              # adjusted close, finite and > 0
    volume: float | None      # None when the stored volume is missing or not finite


def _check_trade_date(value: str) -> str:
    if not isinstance(value, str) or len(value) != 8 or not value.isdigit():
        raise ValueError(f'trade date must be YYYYMMDD, got {value!r}')
    datetime.strptime(value, '%Y%m%d')          # raises ValueError for 20261311
    return value


def _stored_key(trade_date: str) -> str:
    """Upper bound of every stored ``trade_date`` string on that day ('YYYY,MM,DD,99')."""
    return f'{trade_date[:4]},{trade_date[4:6]},{trade_date[6:]},99'


def _finite(value) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _bar(doc: dict) -> Bar | None:
    raw = doc.get('trade_date')
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    day = raw[:10].replace(',', '')
    try:
        _check_trade_date(day)
    except ValueError:
        return None
    close = _finite(doc.get('close'))
    if close is None or close <= 0:
        return None
    volume = _finite(doc.get('volume'))
    return Bar(date=day, close=close, volume=volume if volume is None or volume >= 0 else None)


def _load(db: Database, symbols: Iterable[str], date_filter: dict, descending: bool,
          count: int) -> dict[str, list[Bar]]:
    out: dict[str, list[Bar]] = {}
    for sym in sorted(set(symbols)):
        cursor = (db[DAILY_COLLECTION]
                  .find({'ticker': sym, 'interval': '1d', 'trade_date': date_filter},
                        {'_id': 0, 'trade_date': 1, 'close': 1, 'volume': 1})
                  .sort('trade_date', -1 if descending else 1)
                  .limit(count))
        bars: dict[str, Bar] = {}
        for doc in cursor:
            bar = _bar(doc)
            if bar is not None and bar.date not in bars:
                bars[bar.date] = bar
        if bars:
            out[sym] = sorted(bars.values(), key=lambda b: b.date)
    return out


def load_bars(db: Database, symbols: Iterable[str], as_of: str, count: int) -> dict[str, list[Bar]]:
    """Up to ``count`` newest valid daily bars dated on or before ``as_of``, oldest first.

    Never returns a bar after ``as_of``. Symbols without bars are absent from the result.
    """
    as_of = _check_trade_date(as_of)
    out = _load(db, symbols, {'$lte': _stored_key(as_of)}, True, count)
    return {sym: [b for b in bars if b.date <= as_of] for sym, bars in out.items()}


def load_bars_after(db: Database, symbols: Iterable[str], after: str,
                    count: int) -> dict[str, list[Bar]]:
    """Up to ``count`` oldest valid daily bars dated strictly after ``after``, oldest first."""
    after = _check_trade_date(after)
    out = _load(db, symbols, {'$gt': _stored_key(after)}, False, count)
    return {sym: [b for b in bars if b.date > after] for sym, bars in out.items()}
