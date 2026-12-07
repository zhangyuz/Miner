"""Day-by-day long-only portfolio engine (overlay v2 spec: Changes 2, 3, 8).

After the close of day t the strategy's `decide(t, book)` returns orders. Each becomes a signed share quantity from
the close-t marks: target shares = weight x BUFFER x equity(close t) / mark; the order is target - held (weight None
or <= 0: sell all). At the open of t+1 sells fill first at open x (1 - cost), then buys at open x (1 + cost), with the
quantities unchanged; cash may go negative. Stops: on the entry day only a close <= stop exits (at that close); later
a low <= stop exits at min(stop, open) ('low' mode) or a close <= stop at the close ('close' mode). A position is sold
at its security's last close (or at 0 with zero_payoff) and everything is sold at the final close.

cost[t, j] must use information before the fill day t; NaN is charged COST_MAX and the fill marked conservative.
Every fill is written to a ledger (day, sid, side, shares, price, cost, conservative, official).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from dataminer.momentum import cost_per_side

BUFFER = 0.99
COST_MAX = float(cost_per_side(0.0))


@dataclass
class Market:
    days: list
    sids: list
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    cost: np.ndarray
    last: np.ndarray
    conservative: np.ndarray
    official: np.ndarray

    @classmethod
    def of(cls, days, sids, open_, high, low, close, cost, official=None) -> 'Market':
        fin = np.isfinite(close)
        last = np.where(fin.any(0), len(days) - 1 - np.argmax(fin[::-1], axis=0), -1)
        cost = np.asarray(cost, float)
        off = np.ones(close.shape, bool) if official is None else np.asarray(official, bool)
        return cls(list(days), list(sids), open_, high, low, close, np.where(np.isfinite(cost), cost, COST_MAX), last,
                   ~np.isfinite(cost), off)


@dataclass
class Order:
    sid: int
    weight: float | None
    stop: float | None = None


@dataclass
class Position:
    shares: float
    entry_day: int
    entry_px: float
    stop: float | None = None


@dataclass
class Book:
    positions: dict = field(default_factory=dict)
    cash: float = 1.0
    equity: float = 1.0


@dataclass
class Result:
    equity: pd.Series
    cash_path: pd.Series
    value_path: pd.Series
    invested_path: pd.Series
    trades: pd.DataFrame
    fills: pd.DataFrame
    turnover: float
    invested: float
    cost_drag: float
    time_in_cash: float
    min_cash: float


FILL_COLS = ['day', 'sid', 'side', 'shares', 'px', 'cost', 'conservative', 'official']


def run(m: Market, decide, zero_payoff: bool = False, stop_mode: str = 'low', start: int = 0) -> Result:
    """start: first session of the return window; turnover, invested share, cost drag, time in cash and the minimum
    cash share are measured from it."""
    T, N = m.close.shape
    book, mark = Book(), np.full(N, np.nan)
    eq, cash_p, val_p, trades, fills, pending = [], [], [], [], [], []

    def fill(j, t, side, q, px, conservative=None, official=None):
        c = m.cost[t, j]
        book.cash += (q * px * (1 - c)) if side == 'sell' else -(q * px * (1 + c))
        fills.append((t, m.sids[j], side, q, px, q * px * c, bool(m.conservative[t, j] if conservative is None
                                                                  else conservative),
                      bool(m.official[t, j] if official is None else official)))

    def exit_(j, px, t, reason, at_open=False):
        p = book.positions.pop(j)
        if px is not None:
            fill(j, t, 'sell', p.shares, px, official=m.official[t, j] if at_open else False)
        trades.append((m.sids[j], p.entry_day, t, p.entry_px, 0.0 if px is None else px, reason))

    for t in range(T):
        o, lo, c = m.open[t], m.low[t], m.close[t]
        if pending:
            for j, q, _ in [x for x in pending if x[1] < 0]:
                p = book.positions.get(j)
                if p is None or not np.isfinite(o[j]):
                    continue
                if -q >= p.shares - 1e-12:
                    exit_(j, o[j], t, 'sell', at_open=True)
                else:
                    p.shares += q
                    fill(j, t, 'sell', -q, o[j])
            for j, q, stop in [x for x in pending if x[1] > 0]:
                if not np.isfinite(o[j]):
                    continue
                fill(j, t, 'buy', q, o[j])
                p = book.positions.get(j)
                if p:
                    p.shares += q
                    if stop is not None:
                        p.stop = stop
                else:
                    book.positions[j] = Position(q, t, o[j], stop)
            pending = []
        for j in list(book.positions):
            p = book.positions[j]
            if p.stop is None or not np.isfinite(c[j]):
                continue
            if p.entry_day == t or stop_mode == 'close':
                if c[j] <= p.stop:
                    exit_(j, c[j], t, 'stop')
            elif lo[j] <= p.stop:
                exit_(j, min(p.stop, o[j]), t, 'stop')
        fin = np.isfinite(c)
        mark[fin] = c[fin]
        for j in list(book.positions):
            if t == T - 1:
                exit_(j, mark[j], t, 'end')
            elif t == m.last[j]:
                exit_(j, None if zero_payoff else c[j], t, 'ended')
        value = sum(p.shares * mark[j] for j, p in book.positions.items())
        book.equity = book.cash + value
        eq.append(book.equity)
        cash_p.append(book.cash)
        val_p.append(value)
        if t < T - 1:
            pending = []
            for od in decide(t, book):
                j, p = od.sid, book.positions.get(od.sid)
                held = p.shares if p else 0.0
                if od.weight is None or od.weight <= 0:
                    q = -held
                elif np.isfinite(mark[j]) and mark[j] > 0:
                    q = od.weight * BUFFER * book.equity / mark[j] - held
                else:
                    continue
                if abs(q) * (mark[j] if np.isfinite(mark[j]) else 0.0) > 1e-9 * max(book.equity, 1e-12) or (
                        q < 0 and od.weight is None):
                    pending.append((j, q, od.stop))
    idx = pd.Index(m.days)
    equity = pd.Series(eq, idx)
    inv = pd.Series(np.divide(val_p, eq, out=np.zeros(T), where=np.asarray(eq) > 0), idx)
    f = pd.DataFrame(fills, columns=FILL_COLS)
    w = f[f.day >= start]
    e = equity.iloc[start:]
    years = max(len(e) / 252, 1e-9)
    cash_share = (pd.Series(cash_p, idx) / equity).iloc[start:]
    return Result(equity, pd.Series(cash_p, idx), pd.Series(val_p, idx), inv,
                  pd.DataFrame(trades, columns=['sid', 'entry_day', 'exit_day', 'entry_px', 'exit_px', 'reason']), f,
                  float((w.shares * w.px).sum() / max(e.mean(), 1e-12) / years), float(inv.iloc[start:].mean()),
                  float(w.cost.sum() / max(e.mean(), 1e-12) / years), float((inv.iloc[start:] < 0.05).mean()),
                  float(cash_share.min()))
