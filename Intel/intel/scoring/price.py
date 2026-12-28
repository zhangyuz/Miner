from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from datetime import datetime
from statistics import fmean, median

from pydantic import TypeAdapter
from pymongo.database import Database

from intel.config import load_settings
from intel.config.defaults import PriceCfg
from intel.contracts import BasketMember, Symbol

_SYMBOL = TypeAdapter(Symbol)


def basket_weights(mention_counts: Mapping[str, float], *, max_weight: float,
                   min_members: int = 1, max_members: int | None = None) -> list[BasketMember]:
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
CALENDAR_COLLECTION = 'trade_calendar'


@dataclass(frozen=True)
class Bar:
    date: str
    close: float
    volume: float | None
    split: float = 0.0


def _check_trade_date(value: str) -> str:
    if not isinstance(value, str) or len(value) != 8 or not value.isdigit():
        raise ValueError(f'trade date must be YYYYMMDD, got {value!r}')
    datetime.strptime(value, '%Y%m%d')
    return value


def _stored_key(trade_date: str) -> str:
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
    split = _finite(doc.get('stock_splits'))
    return Bar(date=day, close=close, volume=volume if volume is None or volume >= 0 else None,
               split=split if split is not None and split > 0 else 0.0)


def _load(db: Database, symbols: Iterable[str], date_filter: dict, descending: bool,
          count: int) -> dict[str, list[Bar]]:
    out: dict[str, list[Bar]] = {}
    for sym in sorted(set(symbols)):
        cursor = (db[DAILY_COLLECTION]
                  .find({'ticker': sym, 'interval': '1d', 'trade_date': date_filter},
                        {'_id': 0, 'trade_date': 1, 'close': 1, 'volume': 1, 'stock_splits': 1})
                  .sort('trade_date', -1 if descending else 1))
        if count:
            cursor = cursor.batch_size(count)
        bars: dict[str, Bar] = {}
        for doc in cursor:
            bar = _bar(doc)
            if bar is not None and bar.date not in bars:
                bars[bar.date] = bar
                if len(bars) == count:
                    break
        cursor.close()
        if bars:
            out[sym] = sorted(bars.values(), key=lambda b: b.date)
    return out


NEW_YORK_SESSIONS = {'country': 'us', 'exchange': 'XNYS', 'is_open': True}


def exchange_was_open(db: Database, trade_date: str) -> bool:
    return db[CALENDAR_COLLECTION].find_one({**NEW_YORK_SESSIONS, 'cal_date': trade_date}) is not None


def _listed_sessions(db: Database, bound: Mapping[str, str], newest_first: bool, count: int) -> list[str]:
    rows = db[CALENDAR_COLLECTION].find({**NEW_YORK_SESSIONS, 'cal_date': bound}, {'cal_date': 1})
    return [row['cal_date'] for row in rows.sort('cal_date', -1 if newest_first else 1).limit(count)]


def sessions_until(db: Database, until: str, count: int, cfg: PriceCfg) -> list[str]:
    priced = load_bars(db, [cfg.benchmark], until, count).get(cfg.benchmark, [])
    return sorted({*_listed_sessions(db, {'$lte': until}, True, count), *(b.date for b in priced)})[-count:]


def sessions_after(db: Database, after: str, count: int, cfg: PriceCfg) -> list[str]:
    priced = load_bars_after(db, [cfg.benchmark], after, count).get(cfg.benchmark, [])
    return sorted({*_listed_sessions(db, {'$gt': after}, False, count), *(b.date for b in priced)})[:count]


def load_bars(db: Database, symbols: Iterable[str], as_of: str, count: int) -> dict[str, list[Bar]]:
    as_of = _check_trade_date(as_of)
    out = _load(db, symbols, {'$lte': _stored_key(as_of)}, True, count)
    return {sym: [b for b in bars if b.date <= as_of] for sym, bars in out.items()}


def load_bars_after(db: Database, symbols: Iterable[str], after: str,
                    count: int) -> dict[str, list[Bar]]:
    after = _check_trade_date(after)
    out = _load(db, symbols, {'$gt': _stored_key(after)}, False, count)
    return {sym: [b for b in bars if b.date > after] for sym, bars in out.items()}


RS_SHORT, RS_LONG, RS_CHANGE = 'rs_spy_5d', 'rs_spy_20d', 'rs_change'
MA_SHORT, MA_LONG, VOLUME = 'pct_above_ma20', 'pct_above_ma50', 'volume_ratio'
METRIC_FIELDS = (RS_SHORT, RS_LONG, RS_CHANGE, MA_SHORT, MA_LONG, VOLUME)

NO_BARS, STALE, SHORT_HISTORY = 'no_bars', 'stale', 'short_history'
SUSPECT_SPLIT = 'suspect_split'


def suspect_split(bars: Sequence[Bar], cfg: PriceCfg) -> bool:
    ratios = [k for r in cfg.split_ratios for k in (r, 1 / r)]
    for prev, cur in zip(bars, bars[1:]):
        move = cur.close / prev.close
        if not 1 / cfg.split_band <= move <= cfg.split_band and any(
                abs(move / k - 1) <= cfg.split_tolerance for k in ratios):
            return True
        k = cur.split
        if k > 0 and abs(k - 1) > cfg.split_recorded_min and \
                abs(math.log(move) + math.log(k)) < abs(math.log(move)):
            return True
    return False


@dataclass(frozen=True)
class PriceConfirmation:
    as_of: str
    bar_date: str | None
    members: int
    ret_eq: dict[int, float | None] = field(default_factory=dict)
    ret_w: dict[int, float | None] = field(default_factory=dict)
    spy_ret: dict[int, float | None] = field(default_factory=dict)
    rs_spy_5d: float | None = None
    rs_spy_20d: float | None = None
    rs_change: float | None = None
    pct_above_ma20: float | None = None
    pct_above_ma50: float | None = None
    volume_ratio: float | None = None
    used: dict[str, int] = field(default_factory=dict)
    excluded: dict[str, str] = field(default_factory=dict)

    def metric_fields(self) -> dict[str, float | None]:
        return {name: getattr(self, name) for name in METRIC_FIELDS}


def bars_needed(cfg: PriceCfg) -> int:
    return max(cfg.ma_short, cfg.ma_long, cfg.volume_recent + cfg.volume_baseline,
               cfg.short_window + 1, cfg.long_window + cfg.change_lag + 1)


def _combine(rets: Mapping[str, float], weights: Mapping[str, float]) -> tuple[float, float]:
    used_weight = sum(weights[sym] for sym in rets)
    weighted = sum(weights[sym] * r for sym, r in rets.items()) / used_weight
    return fmean(rets.values()), weighted


def _basis(eq: float, weighted: float, cfg: PriceCfg) -> float:
    return weighted if cfg.rs_basis == 'weighted' else eq


def _covered(used: int, members: int, cfg: PriceCfg) -> bool:
    return used > 0 and used / members >= cfg.min_coverage


def confirm_from_bars(basket: Sequence[BasketMember], bars: Mapping[str, Sequence[Bar]],
                      as_of: str, cfg: PriceCfg) -> PriceConfirmation:
    as_of = _check_trade_date(as_of)
    weights = {m.symbol: m.weight for m in basket}
    n = len(weights)
    spy = [b for b in bars.get(cfg.benchmark, ()) if b.date <= as_of]
    if not spy:
        return PriceConfirmation(as_of=as_of, bar_date=None, members=n)
    t = [b.date for b in spy]
    t0 = t[-1]
    spy_close = {b.date: b.close for b in spy}
    own = {sym: [b for b in bars.get(sym, ()) if b.date <= t0] for sym in weights}
    closes = {sym: {b.date: b.close for b in seq} for sym, seq in own.items()}

    excluded: dict[str, str] = {}
    for sym, seq in own.items():
        if not seq:
            excluded[sym] = NO_BARS
        elif seq[-1].date != t0:
            excluded[sym] = STALE
        elif suspect_split(seq[-bars_needed(cfg):], cfg):
            excluded[sym] = SUSPECT_SPLIT
    fresh = [sym for sym in sorted(weights) if sym not in excluded]

    values: dict[str, float | None] = dict.fromkeys(METRIC_FIELDS)
    used: dict[str, int] = dict.fromkeys(METRIC_FIELDS, 0)
    computable: set[str] = set()
    participants: dict[str, set[str]] = {name: set() for name in METRIC_FIELDS}
    ret_eq: dict[int, float | None] = {}
    ret_w: dict[int, float | None] = {}
    spy_ret: dict[int, float | None] = {}

    def window_rets(syms: Iterable[str], start: str, end: str) -> dict[str, float]:
        return {sym: closes[sym][end] / closes[sym][start] - 1 for sym in syms
                if start in closes[sym] and end in closes[sym]}

    for window, name in ((cfg.short_window, RS_SHORT), (cfg.long_window, RS_LONG)):
        ret_eq[window] = ret_w[window] = spy_ret[window] = None
        if len(t) <= window:
            continue
        start = t[-1 - window]
        spy_ret[window] = spy_close[t0] / spy_close[start] - 1
        rets = window_rets(fresh, start, t0)
        computable.add(name)
        participants[name] = set(rets)
        if _covered(len(rets), n, cfg):
            ret_eq[window], ret_w[window] = _combine(rets, weights)
            values[name] = _basis(ret_eq[window], ret_w[window], cfg) - spy_ret[window]

    span, lag = cfg.long_window, cfg.change_lag
    if len(t) > span + lag:
        s0, t1, s1 = t[-1 - span], t[-1 - lag], t[-1 - lag - span]
        syms = [sym for sym in fresh if all(d in closes[sym] for d in (t0, s0, t1, s1))]
        computable.add(RS_CHANGE)
        participants[RS_CHANGE] = set(syms)
        if _covered(len(syms), n, cfg):
            now = _basis(*_combine(window_rets(syms, s0, t0), weights), cfg)
            then = _basis(*_combine(window_rets(syms, s1, t1), weights), cfg)
            values[RS_CHANGE] = ((now - (spy_close[t0] / spy_close[s0] - 1))
                                 - (then - (spy_close[t1] / spy_close[s1] - 1)))

    for length, name in ((cfg.ma_short, MA_SHORT), (cfg.ma_long, MA_LONG)):
        above = {sym: own[sym][-1].close > fmean(b.close for b in own[sym][-length:])
                 for sym in fresh if len(own[sym]) >= length}
        computable.add(name)
        participants[name] = set(above)
        if _covered(len(above), n, cfg):
            values[name] = sum(above.values()) / len(above)

    recent, base = cfg.volume_recent, cfg.volume_baseline
    ratios: dict[str, float] = {}
    for sym in fresh:
        vols = [b.volume for b in own[sym][-(recent + base):]]
        if len(vols) < recent + base or any(v is None for v in vols):
            continue
        baseline = fmean(vols[:base])
        if baseline > 0:
            ratios[sym] = fmean(vols[base:]) / baseline
    computable.add(VOLUME)
    participants[VOLUME] = set(ratios)
    if _covered(len(ratios), n, cfg):
        values[VOLUME] = median(ratios.values())

    for name in METRIC_FIELDS:
        used[name] = len(participants[name])
    for sym in fresh:
        if any(sym not in participants[name] for name in computable):
            excluded[sym] = SHORT_HISTORY
    return PriceConfirmation(as_of=as_of, bar_date=t0, members=n, ret_eq=ret_eq, ret_w=ret_w,
                             spy_ret=spy_ret, used=used, excluded=dict(sorted(excluded.items())),
                             **values)


def price_confirmation(db: Database, basket: Sequence[BasketMember], as_of: str,
                       cfg: PriceCfg | None = None) -> PriceConfirmation:
    return confirm_with(partial(load_bars, db), basket, as_of, cfg or load_settings(db).price)


BarLoader = Callable[[Iterable[str], str, int], dict[str, list[Bar]]]


def confirm_with(load: BarLoader, basket: Sequence[BasketMember], as_of: str, cfg: PriceCfg) -> PriceConfirmation:
    count = bars_needed(cfg)
    bars = load([cfg.benchmark], as_of, count)
    if cfg.benchmark in bars:
        t0 = bars[cfg.benchmark][-1].date
        members = [m.symbol for m in basket if m.symbol != cfg.benchmark]
        bars.update(load(members, t0, count))
    return confirm_from_bars(basket, bars, as_of, cfg)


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


MISSING_END = 'missing_end'


def load_span(db: Database, symbols: Iterable[str], first: str, last: str) -> dict[str, list[Bar]]:
    lower = f'{first[:4]},{first[4:6]},{first[6:]}'
    out = _load(db, symbols, {'$gte': lower, '$lte': _stored_key(last)}, False, 0)
    return {sym: [b for b in bars if first <= b.date <= last] for sym, bars in out.items()}


def forward_excess(db: Database, basket: Sequence[BasketMember], trade_date: str,
                   horizon_days: int, cfg: PriceCfg | None = None) -> ForwardExcess:
    _check_horizon(horizon_days)
    trade_date = _check_trade_date(trade_date)
    cfg = cfg or load_settings(db).price
    base, after = sessions_until(db, trade_date, 1, cfg), sessions_after(db, trade_date, horizon_days, cfg)
    if not base or len(after) < horizon_days:
        return ForwardExcess(value=None, members=len({m.symbol for m in basket}))
    symbols = {m.symbol for m in basket} | {cfg.benchmark}
    return _excess_between(basket, load_span(db, symbols, base[-1], after[-1]), base[-1], after[-1], cfg)


def _check_horizon(horizon_days: int) -> None:
    if horizon_days < 1:
        raise ValueError(f'horizon_days must be >= 1, got {horizon_days}')


def _span_returns(span: Mapping[str, Sequence[Bar]], symbols: Iterable[str], base_date: str, end_date: str,
                  cfg: PriceCfg) -> tuple[dict[str, float], dict[str, str]]:
    rets: dict[str, float] = {}
    excluded: dict[str, str] = {}
    for sym in symbols:
        closes = {b.date: b.close for b in span.get(sym, ())}
        if not closes:
            excluded[sym] = NO_BARS
        elif suspect_split(span[sym], cfg):
            excluded[sym] = SUSPECT_SPLIT
        elif base_date not in closes:
            excluded[sym] = STALE
        elif end_date not in closes:
            excluded[sym] = MISSING_END
        else:
            rets[sym] = closes[end_date] / closes[base_date] - 1
    return rets, excluded


def forward_excess_from_bars(basket: Sequence[BasketMember], bars: Mapping[str, Sequence[Bar]], trade_date: str,
                             horizon_days: int, cfg: PriceCfg) -> ForwardExcess:
    _check_horizon(horizon_days)
    trade_date = _check_trade_date(trade_date)
    dates = [b.date for b in bars.get(cfg.benchmark, ())]
    base = [d for d in dates if d <= trade_date]
    after = [d for d in dates if d > trade_date][:horizon_days]
    if not base or len(after) < horizon_days:
        return ForwardExcess(value=None, members=len({m.symbol for m in basket}))
    return _excess_between(basket, bars, base[-1], after[-1], cfg)


def _excess_between(basket: Sequence[BasketMember], bars: Mapping[str, Sequence[Bar]], base_date: str,
                    end_date: str, cfg: PriceCfg) -> ForwardExcess:
    weights = {m.symbol: m.weight for m in basket}
    span = {sym: [b for b in bars.get(sym, ()) if base_date <= b.date <= end_date]
            for sym in {*weights, cfg.benchmark}}
    bench = {b.date: b.close for b in span[cfg.benchmark]}
    if not weights or base_date not in bench or end_date not in bench:
        return ForwardExcess(value=None, members=len(weights))
    rets, excluded = _span_returns(span, sorted(weights), base_date, end_date, cfg)
    value = None
    if _covered(len(rets), len(weights), cfg):
        value = _basis(*_combine(rets, weights), cfg) - (bench[end_date] / bench[base_date] - 1)
    return ForwardExcess(value=value, members=len(weights), used=len(rets), excluded=excluded,
                         base_date=base_date, end_date=end_date)
