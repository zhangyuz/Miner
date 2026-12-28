from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from statistics import fmean, median

from pydantic import TypeAdapter
from pymongo.database import Database

from intel.contracts import BasketMember, Symbol

BENCHMARK = 'SPY'
MIN_COVERAGE = 0.5
MAX_BASKET = 10
SHORT, LONG, CHANGE_LAG = 5, 20, 5
MA_SHORT, MA_LONG = 20, 50
VOLUME_RECENT, VOLUME_BASELINE = 5, 50
BARS_NEEDED = VOLUME_RECENT + VOLUME_BASELINE

SPLIT_RATIOS_UNLIKE_EARNINGS_MOVES = (2.0, 3.0, 4.0, 5.0, 10.0)
SPLIT_TOLERANCE = 0.03
ORDINARY_MOVE = 1.4
RECORDED_SPLIT_MIN = 0.2

DAILY_COLLECTION = 'ticker_daily_info'
CALENDAR_COLLECTION = 'trade_calendar'
NEW_YORK_SESSIONS = {'country': 'us', 'exchange': 'XNYS', 'is_open': True}
METRIC_FIELDS = ('rs_spy_5d', 'rs_spy_20d', 'rs_change', 'pct_above_ma20', 'pct_above_ma50', 'volume_ratio')
NO_BARS, STALE, SUSPECT_SPLIT, MISSING_END = 'no_bars', 'stale', 'suspect_split', 'missing_end'

_SYMBOL = TypeAdapter(Symbol)


def basket_weights(mention_counts: Mapping[str, float], max_weight: float,
                   max_members: int | None = None) -> list[BasketMember]:
    counts: dict[str, float] = {}
    for key, count in mention_counts.items():
        if count > 0:
            symbol = _SYMBOL.validate_python(key)
            counts[symbol] = counts.get(symbol, 0.0) + count
    remaining = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:max_members])
    weights: dict[str, float] = {}
    while remaining:
        free = 1.0 - max_weight * len(weights)
        total = sum(remaining.values())
        over = [s for s, n in remaining.items() if free * n / total > max_weight]
        if not over:
            weights |= {s: min(max_weight, free * n / total) for s, n in remaining.items()}
            break
        weights |= dict.fromkeys(over, max_weight)
        remaining = {s: n for s, n in remaining.items() if s not in weights}
    return [BasketMember(symbol=s, weight=w) for s, w in sorted(weights.items(), key=lambda kv: (-kv[1], kv[0]))]


@dataclass(frozen=True)
class Bar:
    date: str
    close: float
    volume: float | None
    split: float = 0.0


def _positive(value) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def _bar(doc: dict) -> Bar | None:
    day, close = doc['trade_date'][:10].replace(',', ''), _positive(doc.get('close'))
    if close is None or len(day) != 8 or not day.isdigit():
        return None
    volume = 0.0 if doc.get('volume') == 0 else _positive(doc.get('volume'))
    return Bar(day, close, volume, _positive(doc.get('stock_splits')) or 0.0)


def _stored_date(trade_date: str) -> str:
    return datetime.strptime(trade_date, '%Y%m%d').strftime('%Y,%m,%d')


def _end_of(trade_date: str) -> str:
    return f'{_stored_date(trade_date)},99'


def _load(db: Database, symbols: Iterable[str], dates: dict, count: int = 0,
          newest: bool = False) -> dict[str, list[Bar]]:
    out: dict[str, list[Bar]] = {}
    for symbol in sorted(set(symbols)):
        docs = db[DAILY_COLLECTION].find({'ticker': symbol, 'interval': '1d', 'trade_date': dates},
                                         {'_id': 0, 'trade_date': 1, 'close': 1, 'volume': 1, 'stock_splits': 1})
        bars: dict[str, Bar] = {}
        for bar in filter(None, map(_bar, docs.sort('trade_date', -1 if newest else 1).batch_size(count))):
            bars.setdefault(bar.date, bar)
            if len(bars) == count:
                break
        if bars:
            out[symbol] = sorted(bars.values(), key=lambda b: b.date)
    return out


def load_bars(db: Database, symbols: Iterable[str], as_of: str, count: int) -> dict[str, list[Bar]]:
    return _load(db, symbols, {'$lte': _end_of(as_of)}, count, newest=True)


def load_bars_after(db: Database, symbols: Iterable[str], after: str, count: int) -> dict[str, list[Bar]]:
    return _load(db, symbols, {'$gt': _end_of(after)}, count)


def load_span(db: Database, symbols: Iterable[str], first: str, last: str) -> dict[str, list[Bar]]:
    return _load(db, symbols, {'$gte': _stored_date(first), '$lte': _end_of(last)})


def exchange_was_open(db: Database, trade_date: str) -> bool:
    return db[CALENDAR_COLLECTION].find_one({**NEW_YORK_SESSIONS, 'cal_date': trade_date}) is not None


def _listed_sessions(db: Database, bound: Mapping[str, str], count: int, newest: bool = False) -> set[str]:
    rows = db[CALENDAR_COLLECTION].find({**NEW_YORK_SESSIONS, 'cal_date': bound}, {'cal_date': 1})
    return {row['cal_date'] for row in rows.sort('cal_date', -1 if newest else 1).limit(count)}


def _dates(bars: Mapping[str, Sequence[Bar]]) -> set[str]:
    return {b.date for b in bars.get(BENCHMARK, ())}


def suspect_split(bars: Sequence[Bar]) -> bool:
    for before, bar in zip(bars, bars[1:]):
        move = bar.close / before.close
        size = max(move, 1 / move)
        if size > ORDINARY_MOVE and any(1 - SPLIT_TOLERANCE <= move / k <= 1 + SPLIT_TOLERANCE
                                        for r in SPLIT_RATIOS_UNLIKE_EARNINGS_MOVES for k in (r, 1 / r)):
            return True
        recorded = bar.split and abs(bar.split - 1) > RECORDED_SPLIT_MIN
        if recorded and abs(math.log(move * bar.split)) < abs(math.log(move)):
            return True
    return False


Closes = Mapping[str, Mapping[str, float]]


class _Basket:
    def __init__(self, basket: Sequence[BasketMember], bars: Mapping[str, Sequence[Bar]], sessions: Sequence[str]):
        self.weights = {m.symbol: m.weight for m in basket}
        self.sessions = sessions
        own = {s: [b for b in bars.get(s, ()) if b.date <= sessions[-1]][-BARS_NEEDED:] for s in self.weights}
        self.fresh = {s: b for s, b in own.items() if b and b[-1].date == sessions[-1] and not suspect_split(b)}
        self.closes = {s: {b.date: b.close for b in seq}
                       for s, seq in [*self.fresh.items(), (BENCHMARK, bars[BENCHMARK])]}

    def covered(self, values: Mapping[str, float]) -> bool:
        return len(values) >= max(1, MIN_COVERAGE * len(self.weights))

    def excess(self, symbols: Iterable[str], start: str, end: str) -> float | None:
        returns = {s: self.closes[s][end] / self.closes[s][start] - 1 for s in symbols
                   if start in self.closes[s] and end in self.closes[s]}
        if not self.covered(returns):
            return None
        benchmark = self.closes[BENCHMARK][end] / self.closes[BENCHMARK][start] - 1
        return weighted_mean(returns, self.weights) - benchmark

    def relative_strength(self, window: int) -> float | None:
        if len(self.sessions) <= window:
            return None
        return self.excess(self.fresh, self.sessions[-1 - window], self.sessions[-1])

    def strength_change(self) -> float | None:
        if len(self.sessions) <= LONG + CHANGE_LAG:
            return None
        now, before = self.sessions[-1], self.sessions[-1 - CHANGE_LAG]
        now_from, before_from = self.sessions[-1 - LONG], self.sessions[-1 - CHANGE_LAG - LONG]
        complete = [s for s in self.fresh if {now, before, now_from, before_from} <= self.closes[s].keys()]
        current, earlier = self.excess(complete, now_from, now), self.excess(complete, before_from, before)
        return None if current is None else current - earlier

    def share_above_average(self, length: int) -> float | None:
        above = {s: bars[-1].close > fmean(b.close for b in bars[-length:])
                 for s, bars in self.fresh.items() if len(bars) >= length}
        return fmean(above.values()) if self.covered(above) else None

    def volume_ratio(self) -> float | None:
        ratios = {}
        for symbol, bars in self.fresh.items():
            volumes = [b.volume for b in bars]
            if len(volumes) == BARS_NEEDED and None not in volumes and any(volumes[:VOLUME_BASELINE]):
                ratios[symbol] = fmean(volumes[VOLUME_BASELINE:]) / fmean(volumes[:VOLUME_BASELINE])
        return median(ratios.values()) if self.covered(ratios) else None


def weighted_mean(values: Mapping[str, float], weights: Mapping[str, float]) -> float:
    return sum(weights[s] * v for s, v in values.items()) / sum(weights[s] for s in values)


def confirm_from_bars(basket: Sequence[BasketMember], bars: Mapping[str, Sequence[Bar]],
                      as_of: str) -> dict[str, float | None]:
    sessions = sorted(d for d in _dates(bars) if d <= as_of)
    if not sessions or not basket:
        return dict.fromkeys(METRIC_FIELDS)
    priced = _Basket(basket, bars, sessions)
    return {'rs_spy_5d': priced.relative_strength(SHORT), 'rs_spy_20d': priced.relative_strength(LONG),
            'rs_change': priced.strength_change(), 'pct_above_ma20': priced.share_above_average(MA_SHORT),
            'pct_above_ma50': priced.share_above_average(MA_LONG), 'volume_ratio': priced.volume_ratio()}


BarLoader = Callable[[Iterable[str], str, int], dict[str, list[Bar]]]


def confirm_with(load: BarLoader, basket: Sequence[BasketMember], as_of: str) -> dict[str, float | None]:
    return confirm_from_bars(basket, load({BENCHMARK, *(m.symbol for m in basket)}, as_of, BARS_NEEDED), as_of)


def price_confirmation(db: Database, basket: Sequence[BasketMember], as_of: str) -> dict[str, float | None]:
    return confirm_with(partial(load_bars, db), basket, as_of)


@dataclass(frozen=True)
class ForwardExcess:
    value: float | None
    members: int
    used: int = 0
    excluded: dict[str, str] = field(default_factory=dict)
    base_date: str | None = None
    end_date: str | None = None

    @property
    def complete(self) -> bool:
        return self.value is not None and self.used == self.members


def forward_excess(db: Database, basket: Sequence[BasketMember], trade_date: str, horizon: int) -> ForwardExcess:
    base = (_listed_sessions(db, {'$lte': trade_date}, 1, newest=True)
            | _dates(load_bars(db, [BENCHMARK], trade_date, 1)))
    after = (_listed_sessions(db, {'$gt': trade_date}, horizon)
             | _dates(load_bars_after(db, [BENCHMARK], trade_date, horizon)))
    if not base or len(after) < horizon:
        return ForwardExcess(None, len(basket))
    span = max(base), sorted(after)[horizon - 1]
    return _excess_between(basket, load_span(db, {BENCHMARK, *(m.symbol for m in basket)}, *span), *span)


def forward_excess_from_bars(basket: Sequence[BasketMember], bars: Mapping[str, Sequence[Bar]], trade_date: str,
                             horizon: int) -> ForwardExcess:
    dates = sorted(_dates(bars))
    base, after = [d for d in dates if d <= trade_date], [d for d in dates if d > trade_date]
    if not base or len(after) < horizon:
        return ForwardExcess(None, len(basket))
    return _excess_between(basket, bars, base[-1], after[horizon - 1])


def _why_unusable(bars: Sequence[Bar], base_date: str, end_date: str) -> str | None:
    dates = {b.date for b in bars}
    if not dates:
        return NO_BARS
    if suspect_split(bars):
        return SUSPECT_SPLIT
    return STALE if base_date not in dates else MISSING_END if end_date not in dates else None


def _excess_between(basket: Sequence[BasketMember], bars: Mapping[str, Sequence[Bar]], base_date: str,
                    end_date: str) -> ForwardExcess:
    weights = {m.symbol: m.weight for m in basket}
    span = {s: [b for b in bars.get(s, ()) if base_date <= b.date <= end_date] for s in (*weights, BENCHMARK)}
    if not weights or _why_unusable(span[BENCHMARK], base_date, end_date):
        return ForwardExcess(None, len(weights))
    excluded = {s: why for s in sorted(weights) if (why := _why_unusable(span[s], base_date, end_date))}
    returns = {s: span[s][-1].close / span[s][0].close - 1 for s in (*weights, BENCHMARK) if s not in excluded}
    benchmark = returns.pop(BENCHMARK)
    value = weighted_mean(returns, weights) - benchmark if len(returns) >= max(1, MIN_COVERAGE * len(weights)) else None
    return ForwardExcess(value, len(weights), len(returns), excluded, base_date, end_date)
