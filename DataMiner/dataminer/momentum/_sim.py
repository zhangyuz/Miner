"""Daily-proxy simulation of one breakout trade (spec §6.4, deliberate deviation from PRD §06).

Prices are converted to the signal day's traded scale (k = raw_close_t / close_t) and rounded to ticks.
Exit prices in `Trade.exits` are gross fills; the per-side cost (= slippage tier) is charged in R terms.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import date

import numpy as np
import pandas as pd
from pandas import DataFrame

from ._config import MomentumConfig
from ._costs import cost_per_side
from ._prices import TICK, emax_price, round_down_tick, trigger_price
from ._setup import Setup
from ._trend import is_trend_leader

COST_WINDOW = 50
STOP_MODES = ('open', 'low', 'minute')  # minute: entry day from 1-minute bars, else falls back to open


@dataclass
class Trade:
    ticker: str
    setup_id: str
    signal_date: pd.Timestamp
    entry_date: pd.Timestamp
    entry_price: float
    stop0: float
    shares_frac: float
    exits: list[tuple[pd.Timestamp, float, float, str]] = field(default_factory=list)
    r_net: float = 0.0
    r_gross: float = 0.0
    open_at_end: bool = False
    cost_side: float = 0.0
    marks: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))  # t-scale closes while held
    entry_basis: str = 'daily'  # 'minute': resolved from 1-minute bars; 'mismatch': bars disagreed with the daily bar


@dataclass(frozen=True)
class DayOne:
    """Entry day already resolved from minute bars: the same-day stop fill, or None if the stop held."""
    stop_fill: float | None


@dataclass
class _Position:
    """Open position between bars: remaining fraction, current stop and the action queued for the next open."""
    entry: float
    stop: float
    cfg: MomentumConfig
    remaining: float = 1.0
    pending: str | None = None  # 'reduce' or 'trend', executed at the next open
    exits: list = field(default_factory=list)

    def _exit(self, when, price: float, fraction: float, reason: str) -> None:
        self.exits.append((when, price, fraction, reason))
        self.remaining -= fraction

    def on_open(self, when, open_: float) -> None:
        if self.pending and open_ <= self.stop:  # stop has priority over planned exits
            self._exit(when, open_, self.remaining, 'stop')
        elif self.pending == 'trend':
            self._exit(when, open_, self.remaining, 'trend')
        elif self.pending == 'reduce':
            self._exit(when, open_, self.remaining * self.cfg.reduce_frac, 'reduce')
            self.stop = max(self.stop, round_down_tick(self.entry))
        self.pending = None

    def intraday(self, when, open_: float, low: float) -> None:
        if low <= self.stop:
            self._exit(when, min(self.stop, open_), self.remaining, 'stop')

    def on_close(self, close: float, trend_ma: float, holding_day: int) -> None:
        if holding_day == self.cfg.reduce_day and close > self.entry:  # checked once: day 4 happens once
            self.pending = 'reduce'
        if close < trend_ma:
            self.pending = 'trend'  # full exit overrides a queued reduction


def _scaled(bars: DataFrame, t: int, cfg: MomentumConfig) -> DataFrame:
    """Bars in the signal day's traded price scale, with the configured trend MA as `trend_ma`."""
    k = bars['raw_close'].iloc[t] / bars['close'].iloc[t]
    scaled = bars[['open', 'high', 'low', 'close']] * k
    scaled['trend_ma'] = bars[f'sma{cfg.trend_sma}'] * k
    return scaled


def _trigger(day: pd.Series, setup: Setup, close_t: float, cfg: MomentumConfig, k: float) -> float | None:
    """T for day D, or None when the daily entry table already says no trade (open ≥ T, gap, high < T)."""
    t_price = trigger_price(setup.pivot * k)
    gapped = cfg.gap_rule and day['open'] > close_t * (1 + setup.adr20)
    opened_above = day['open'] >= t_price and not cfg.orh_minutes  # with ORH the break is of the opening range
    if opened_above or gapped or day['high'] < t_price:
        return None
    return t_price


def _risk_ok(emax: float, stop: float, setup: Setup) -> bool:
    return stop > 0 and (emax - stop) / emax <= setup.adr20  # ENTRY-03


def _entry(day: pd.Series, setup: Setup, close_t: float, cfg: MomentumConfig,
           stop_mode: str, k: float) -> tuple[float, float] | None:
    """(entry price, initial stop) for day D from the daily bar, or None when there is no trade."""
    t_price = _trigger(day, setup, close_t, cfg, k)
    if t_price is None:
        return None
    emax = emax_price(t_price, setup.adr20, cfg)
    stop = round(round_down_tick(day['open'] if stop_mode == 'open' else day['low']) - TICK, 10)
    return (emax, stop) if _risk_ok(emax, stop, setup) else None


def _minute_of_session(minutes: DataFrame) -> np.ndarray:
    return np.asarray(minutes.index.hour * 60 + minutes.index.minute - (9 * 60 + 30))


def _entry_window(minutes: DataFrame, t_price: float, cfg: MomentumConfig,
                  factor: float) -> tuple[float, np.ndarray] | None:
    """(trigger, minutes allowed to fill): the opening-range break, time cutoff and RVOL conditions."""
    mins = _minute_of_session(minutes)
    allowed = np.ones(len(minutes), dtype=bool)
    if cfg.orh_minutes:
        in_range = mins < cfg.orh_minutes
        if not in_range.any():
            return None
        t_price = max(t_price, trigger_price(float(minutes['high'].to_numpy(float)[in_range].max() * factor)))
        allowed &= ~in_range
    if cfg.entry_cutoff_min:
        allowed &= mins < cfg.entry_cutoff_min
    if cfg.rvol_min:
        expected = minutes.attrs.get('expected_cum')
        if expected is None:
            return None
        known = np.cumsum(minutes['volume'].to_numpy(float)) >= cfg.rvol_min * np.asarray(expected)
        allowed &= np.r_[False, known[:-1]]  # judged on minutes already closed: the fill minute's own volume is unknown
    return t_price, allowed


def _minute_entry(minutes: DataFrame, t_price: float, setup: Setup, cfg: MomentumConfig,
                  factor: float) -> tuple[float, float, DayOne] | None:
    """Entry at the first allowed minute that trades through T at or below Emax; S = low known before that
    minute (including its open) − tick; the entry minute's own low counts against the position."""
    window = _entry_window(minutes, t_price, cfg, factor)
    if window is None:
        return None
    t_price, allowed = window
    emax = emax_price(t_price, setup.adr20, cfg)
    o, h, l = (minutes[c].to_numpy(float) * factor for c in ('open', 'high', 'low'))
    limited = cfg.fill != 'stop_market'
    hit = np.flatnonzero(allowed & (h >= t_price) & ((l <= emax) if limited else True))
    if not len(hit):
        return None
    j = hit[0]
    fill = _fill_price(t_price, float(o[j]), emax, cfg)
    stop = round(round_down_tick(float(np.min(np.r_[l[:j], o[j]]))) - TICK, 10)
    if not _risk_ok(emax if limited else fill, stop, setup) or (cfg.emax_cap and fill > emax):
        return None
    touched = np.flatnonzero(l[j:] <= stop)
    stop_fill = None if not len(touched) else round(min(stop, float(o[j + touched[0]])), 10)
    return fill, stop, DayOne(stop_fill=stop_fill)


def _fill_price(t_price: float, minute_open: float, emax: float, cfg: MomentumConfig) -> float:
    """Buy-stop at T: 'emax' assumes the worst; 'trigger' fills at the first trade through T, at most Emax;
    'stop_market' fills there with no limit."""
    if cfg.fill == 'emax':
        return emax
    first = max(t_price, minute_open)
    return round(first if cfg.fill == 'stop_market' else min(first, emax), 10)


def _r_values(trade: Trade, cost_side: float) -> tuple[float, float]:
    r0 = trade.entry_price - trade.stop0 + 2 * cost_side * trade.entry_price
    gross = sum(f * (px - trade.entry_price) for _, px, f, _ in trade.exits)
    costs = cost_side * (trade.entry_price + sum(f * px for _, px, f, _ in trade.exits))
    return gross / r0, (gross - costs) / r0


def _r(trade: Trade) -> None:
    trade.r_gross, trade.r_net = _r_values(trade, trade.cost_side)


def r_net_at(trade: Trade, cost_mult: float) -> float:
    """Net R had costs been `cost_mult` × the trade's own (exits do not depend on costs)."""
    return _r_values(trade, trade.cost_side * cost_mult)[1]


MATCH_TOL = 0.02  # venue minute prints may sit this far outside the consolidated daily range


def _matches_daily(minutes: DataFrame, day: pd.Series, factor: float) -> bool:
    """False when the minute bars cannot be this stock's entry day (another company under a reused ticker)."""
    high, low = minutes['high'].max() * factor, minutes['low'].min() * factor
    return bool(high <= day['high'] * (1 + MATCH_TOL) and low >= day['low'] * (1 - MATCH_TOL))


def _minute_factor(bars: DataFrame, t: int) -> float:
    """Entry day's raw prices → the signal day's price scale."""
    k = bars['raw_close'].iloc[t] / bars['close'].iloc[t]
    return k / (bars['raw_close'].iloc[t + 1] / bars['close'].iloc[t + 1])


def minute_matches(bars: DataFrame, t: int, minutes: DataFrame) -> bool:
    """True when `minutes` can be this stock's bars for session t+1 (inside its daily range, within MATCH_TOL)."""
    k = bars['raw_close'].iloc[t] / bars['close'].iloc[t]
    return _matches_daily(minutes, bars[['high', 'low']].iloc[t + 1] * k, _minute_factor(bars, t))


def _resolve_entry(bars: DataFrame, t: int, setup: Setup, cfg: MomentumConfig, stop_mode: str,
                   minutes: DataFrame | None) -> tuple[float, float, DayOne | None, str] | None:
    """(entry, stop, resolved entry day, basis) — from minute bars in 'minute' mode when they match the daily bar,
    else from the daily bar."""
    k = bars['raw_close'].iloc[t] / bars['close'].iloc[t]
    day = _scaled(bars, t, cfg).iloc[t + 1]
    close_t = bars['raw_close'].iloc[t]
    basis = 'daily'
    if stop_mode == 'minute' and minutes is not None:
        if minute_matches(bars, t, minutes):
            t_price = _trigger(day, setup, close_t, cfg, k)
            entered = None if t_price is None else _minute_entry(minutes, t_price, setup, cfg,
                                                                  _minute_factor(bars, t))
            return None if entered is None else (*entered, 'minute')
        basis = 'mismatch'
    entered = _entry(day, setup, close_t, cfg, 'open' if stop_mode == 'minute' else stop_mode, k)
    return None if entered is None else (*entered, None, basis)


def simulate_trade(bars: DataFrame, setup: Setup, cfg: MomentumConfig, stop_mode: str = 'open',
                   cost_mult: float = 1.0, end: pd.Timestamp | None = None,
                   half_days: set[date] = frozenset(), minutes: DataFrame | None = None) -> Trade | None:
    """Simulate the trade signalled by `setup` on the next session; None when there is no entry."""
    if stop_mode not in STOP_MODES:
        raise ValueError(f'stop_mode must be one of {STOP_MODES}')
    t = bars.index.get_loc(setup.t)
    last = len(bars) - 1 if end is None else bars.index.get_indexer([end], method='ffill')[0]
    if t + 1 > last or bars.index[t + 1].date() in half_days or np.isnan(bars['open'].iloc[t + 1]):
        return None
    if cfg.trend_filter and not is_trend_leader(bars, t):
        return None
    entered = _resolve_entry(bars, t, setup, cfg, stop_mode, minutes)
    if entered is None:
        return None
    trade = simulate_from_entry(bars, t, entered[0], entered[1], cfg, ticker=setup.ticker, setup_id=setup.setup_id,
                                cost_mult=cost_mult, end=end, day_one=entered[2])
    trade.entry_basis = entered[3]
    return trade


def simulate_from_entry(bars: DataFrame, t: int, entry: float, stop: float, cfg: MomentumConfig, *, ticker: str,
                        setup_id: str, cost_mult: float = 1.0, end: pd.Timestamp | None = None,
                        day_one: DayOne | None = None) -> Trade:
    """Hold a position entered on session t+1 at `entry` with initial `stop` (t-scale) under the exit rules."""
    dollar_vol = (bars['raw_close'] * bars['raw_volume']).iloc[max(0, t - COST_WINDOW + 1):t + 1].mean()
    entry_date = bars.index[t + 1]
    cost_side = cost_per_side(dollar_vol) * cost_mult
    trade = Trade(ticker=ticker, setup_id=setup_id, signal_date=bars.index[t], entry_date=entry_date,
                  entry_price=entry, stop0=stop, shares_frac=1.0, cost_side=cost_side,
                  entry_basis='daily' if day_one is None else 'minute')
    prices = _scaled(bars, t, cfg).iloc[t + 1:]
    _hold(trade, prices if end is None else prices.loc[:end], cfg, day_one)
    _r(trade)
    return trade


def mark_at(trade: Trade, end: pd.Timestamp) -> Trade:
    """The trade as seen at the close of `end`: later exits replaced by a mark-to-market at that close."""
    if trade.exits[-1][0] <= end:
        return trade
    kept = [e for e in trade.exits if e[0] <= end]
    marks = trade.marks.loc[:end]
    remaining = round(1.0 - sum(f for _, _, f, _ in kept), 10)
    cut = replace(trade, exits=[*kept, (marks.index[-1], float(marks.iloc[-1]), remaining, 'open_at_end')],
                  open_at_end=True, marks=marks)
    _r(cut)
    return cut


def _resolved_day_one(pos: _Position, when, day_one: DayOne) -> None:
    if day_one.stop_fill is not None:
        pos._exit(when, day_one.stop_fill, pos.remaining, 'stop')


def _hold(trade: Trade, rows: DataFrame, cfg: MomentumConfig, day_one: DayOne | None = None) -> None:
    pos = _Position(entry=trade.entry_price, stop=trade.stop0, cfg=cfg)
    rows = rows.dropna(subset=['open', 'high', 'low', 'close'])  # missing sessions are not holding days
    for holding_day, (when, bar) in enumerate(rows.iterrows(), start=1):
        pos.on_open(when, bar['open'])  # nothing is pending on the entry day
        if holding_day == 1 and day_one is not None:
            _resolved_day_one(pos, when, day_one)
        elif pos.remaining > 0:
            pos.intraday(when, bar['open'], bar['low'])  # 'low' mode: S < Low_D, so never on the entry day
        if pos.remaining <= 0:
            trade.marks = rows['close'].iloc[:holding_day]
            break
        pos.on_close(bar['close'], bar['trend_ma'], holding_day)
    else:
        pos.exits.append((rows.index[-1], float(rows['close'].iloc[-1]), pos.remaining, 'open_at_end'))
        trade.open_at_end = True
        trade.marks = rows['close']
    trade.exits = [(w, round(float(p), 10), round(float(f), 10), r) for w, p, f, r in pos.exits]
