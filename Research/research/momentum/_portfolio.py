"""Portfolio-level simulation with the PRD §08 limits (spec §6.5), on pre-simulated trades.

Day loop over the SPY sessions: new entries (ranked by score, checked against every limit), then that
day's exits, then marks. Exposures use the prior close; positions opened today are marked at Emax.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import pandas as pd
from pandas import DataFrame, Series

from ._prices import round_down_tick
from ._setup import Setup
from ._sim import Trade

NOT_MODELLED = ['0.05x_minute_volume', 'settlement']
MIN_SHOCK = 0.10
FILL_COLUMNS = ['date', 'ticker', 'side', 'shares', 'price', 'reason']
SKIP_COLUMNS = ['date', 'ticker', 'reason']


@dataclass(frozen=True)
class PortfolioLimits:
    risk_per_trade: float = 0.0025
    max_name_notional: float = 0.10
    max_gross: float = 0.60
    max_positions: int = 8
    max_heat: float = 0.015
    max_group_notional: float = 0.25
    max_group_heat: float = 0.0075
    stress_portfolio: float = 0.06
    adv_frac: float = 0.001
    daily_loss_stop: float = 0.01
    dd_freeze: float = 0.05
    freeze_days: int = 20


@dataclass
class PortfolioResult:
    equity: Series
    fills: DataFrame
    skipped: DataFrame
    stats: dict


def regime_ok(spy: DataFrame, qqq: DataFrame, day) -> bool:
    """REGIME-01 on the close of `day`: SPY and QQQ above SMA50, SPY SMA20 not below its value 5 sessions ago."""
    def above_sma50(frame: DataFrame) -> bool:
        close = frame['close'].loc[:day]
        return bool(close.iloc[-1] > close.rolling(50).mean().iloc[-1])
    sma20 = spy['close'].loc[:day].rolling(20).mean()
    return above_sma50(spy) and above_sma50(qqq) and bool(sma20.iloc[-1] >= sma20.shift(5).iloc[-1])


@dataclass
class _Position:
    trade: Trade
    sector: str
    shares: int
    held: int
    stop: float
    shock: float
    mark: float

    def heat(self) -> float:
        return self.held * max(0.0, self.mark - self.stop + self.trade.cost_side * self.mark)

    def notional(self) -> float:
        return self.held * self.mark


@dataclass
class _Book:
    cash: float
    limits: PortfolioLimits
    positions: dict[str, _Position] = field(default_factory=dict)
    fills: list = field(default_factory=list)

    def _total(self, fn, sector: str | None = None) -> float:
        return sum(fn(p) for p in self.positions.values() if sector is None or p.sector == sector)

    def size(self, setup: Setup, trade: Trade, sector: str, ebase: float) -> tuple[int, str]:
        """Shares to buy and the binding term (the skip reason when shares < 1)."""
        lim, emax = self.limits, trade.entry_price
        d = emax - trade.stop0 + 2 * trade.cost_side * emax
        unit_stress = emax * max(MIN_SHOCK, 2 * setup.atr14 / emax)
        risk = lim.risk_per_trade * ebase / d
        name = lim.max_name_notional * ebase / emax
        group_notional = (lim.max_group_notional * ebase - self._total(_Position.notional, sector)) / emax
        group_heat = (lim.max_group_heat * ebase - self._total(_Position.heat, sector)) / d
        stress_now = self._total(lambda p: p.notional() * p.shock)
        terms = {'min_qty': min(risk, name)}
        terms['cash'] = self.cash / (emax * (1 + trade.cost_side))
        terms['adv'] = lim.adv_frac * setup.adv20
        terms['heat'] = (lim.max_heat * ebase - self._total(_Position.heat)) / d
        terms['group'] = min(group_notional, group_heat)
        terms['gross'] = (lim.max_gross * ebase - self._total(_Position.notional)) / emax
        terms['stress'] = (lim.stress_portfolio * ebase - stress_now) / unit_stress
        binding = min(terms, key=terms.get)
        return math.floor(max(0.0, terms[binding])), binding

    def enter(self, setup: Setup, trade: Trade, sector: str, shares: int) -> None:
        emax = trade.entry_price
        self.cash -= shares * emax * (1 + trade.cost_side)
        shock = max(MIN_SHOCK, 2 * setup.atr14 / emax)
        self.positions[trade.ticker] = _Position(trade, sector, shares, shares, trade.stop0, shock, emax)
        self.fills.append((trade.entry_date, trade.ticker, 'buy', shares, emax, 'entry'))

    def exits(self, day) -> None:
        for ticker, pos in list(self.positions.items()):
            for when, price, fraction, reason in pos.trade.exits:
                if when == day and reason != 'open_at_end':  # open at end keeps holding the name
                    self._sell(pos, price, fraction, reason, day)
            if pos.held == 0:
                del self.positions[ticker]

    def _sell(self, pos: _Position, price: float, fraction: float, reason: str, day) -> None:
        shares = min(pos.held, math.floor(fraction * pos.shares)) if reason == 'reduce' else pos.held
        self.cash += shares * price * (1 - pos.trade.cost_side)
        pos.held -= shares
        if reason == 'reduce':
            pos.stop = max(pos.stop, round_down_tick(pos.trade.entry_price))
        self.fills.append((day, pos.trade.ticker, 'sell', shares, price, reason))

    def mark(self, day) -> float:
        for pos in self.positions.values():
            pos.mark = float(pos.trade.marks.get(day, pos.mark))
        return self.cash + self._total(_Position.notional)


def _day_block(i: int, equity: list[float], freeze_until: int, limits: PortfolioLimits) -> str | None:
    """Reason that blocks every entry on session i, from the state at the prior close."""
    if i <= freeze_until:
        return 'frozen'
    if i >= 2 and equity[i - 1] / equity[i - 2] - 1 <= -limits.daily_loss_stop:
        return 'daily_loss'
    return None


def _candidate_block(book: _Book, trade: Trade, sectors: dict[str, str], regime: bool) -> str | None:
    if not regime:
        return 'regime'
    if trade.ticker in book.positions:
        return 'holding'
    if len(book.positions) >= book.limits.max_positions:
        return 'positions'
    if not sectors.get(trade.ticker):
        return 'group'
    return None


def _try_enter(book: _Book, setup: Setup, trade: Trade, sectors, regime: bool, ebase: float) -> str | None:
    """Enter the candidate or return why it was skipped."""
    blocked = _candidate_block(book, trade, sectors, regime)
    if blocked:
        return blocked
    shares, binding = book.size(setup, trade, sectors[trade.ticker], ebase)
    if shares < 1:
        return binding
    book.enter(setup, trade, sectors[trade.ticker], shares)
    return None


@dataclass
class _Freeze:
    """High-water-mark drawdown freeze: frozen for `freeze_days` sessions, then resume with a fresh HWM."""
    limits: PortfolioLimits
    hwm: float
    until: int = -1
    count: int = 0

    def update(self, i: int, equity: float) -> None:
        if i == self.until:
            self.hwm = equity
        elif i > self.until:
            self.hwm = max(self.hwm, equity)
            if equity <= (1 - self.limits.dd_freeze) * self.hwm:
                self.until, self.count = i + self.limits.freeze_days, self.count + 1


def _by_entry_day(candidates_by_day: dict) -> dict:
    by_entry: dict = {}
    for pairs in candidates_by_day.values():
        for setup, trade in pairs:
            by_entry.setdefault(trade.entry_date, []).append((setup, trade))
    return by_entry


def run_portfolio(candidates_by_day: dict[date, list[tuple[Setup, Trade]]], sectors: dict[str, str],
                  spy: DataFrame, qqq: DataFrame, limits: PortfolioLimits, start_equity: float = 100_000.0,
                  use_regime: bool = True) -> PortfolioResult:
    """Simulate the account over the SPY sessions; candidates are keyed by signal date."""
    by_entry = _by_entry_day(candidates_by_day)
    book, freeze, equity, skipped = _Book(cash=start_equity, limits=limits), _Freeze(limits, start_equity), [], []
    for i, day in enumerate(spy.index):
        ebase = equity[-1] if equity else start_equity
        day_reason = _day_block(i, equity, freeze.until, limits)
        for setup, trade in sorted(by_entry.get(day, []), key=lambda st: (-st[0].score, st[0].ticker)):
            regime = not use_regime or regime_ok(spy, qqq, trade.signal_date)
            reason = day_reason or _try_enter(book, setup, trade, sectors, regime, ebase)
            if reason:
                skipped.append((day, trade.ticker, reason))
        book.exits(day)
        equity.append(book.mark(day))
        freeze.update(i, equity[-1])
    entries = int(sum(1 for f in book.fills if f[2] == 'buy'))
    stats = {'freezes': freeze.count, 'not_modelled': list(NOT_MODELLED), 'entries': entries,
             'final_equity': equity[-1]}
    return PortfolioResult(equity=pd.Series(equity, index=spy.index),
                           fills=pd.DataFrame(book.fills, columns=FILL_COLUMNS),
                           skipped=pd.DataFrame(skipped, columns=SKIP_COLUMNS), stats=stats)
