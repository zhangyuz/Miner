"""Day-by-day long-only portfolio engine (overlay spec: Strategies; entry spec: Stage-2 price conventions).

After the close of day t the strategy's `decide(t, book)` returns orders; they fill at the open of t+1: sells
first at open x (1 - cost), then buys and trims toward weight x equity(close t), paying (1 + cost), scaled down if
cash is short. Stops: on the entry day only a close <= stop exits (at that close); later a low <= stop exits at
min(stop, open) ('low' mode) or a close <= stop at the close ('close' mode). A position is sold at its security's
last close (or at 0 with zero_payoff) and everything is sold at the final close.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd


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

    @classmethod
    def of(cls, days, sids, open_, high, low, close, cost) -> 'Market':
        fin = np.isfinite(close)
        last = np.where(fin.any(0), len(days) - 1 - np.argmax(fin[::-1], axis=0), -1)
        return cls(list(days), list(sids), open_, high, low, close, np.nan_to_num(cost), last)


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
    turnover: float
    invested: float


def run(m: Market, decide, zero_payoff: bool = False, stop_mode: str = 'low') -> Result:
    T, N = m.close.shape
    book, mark = Book(), np.full(N, np.nan)
    eq, cash_p, val_p, trades, pending, traded = [], [], [], [], [], 0.0

    def exit_(j, px, t, reason):
        nonlocal traded
        p = book.positions.pop(j)
        fill = 0.0 if px is None else px * (1 - m.cost[t, j])
        book.cash += p.shares * fill
        traded += p.shares * (0.0 if px is None else px)
        trades.append((m.sids[j], p.entry_day, t, p.entry_px, 0.0 if px is None else px, reason))

    for t in range(T):
        o, lo, c = m.open[t], m.low[t], m.close[t]
        if pending:
            base = book.equity
            for od in [x for x in pending if x.weight is None or x.weight <= 0]:
                if od.sid in book.positions and np.isfinite(o[od.sid]):
                    exit_(od.sid, o[od.sid], t, 'sell')
            buys = []
            for od in [x for x in pending if x.weight is not None and x.weight > 0]:
                j = od.sid
                if not np.isfinite(o[j]):
                    continue
                p = book.positions.get(j)
                cur = p.shares * o[j] if p else 0.0
                diff = od.weight * base - cur
                if diff < 0 and p:
                    q = -diff / o[j]
                    p.shares -= q
                    book.cash += q * o[j] * (1 - m.cost[t, j])
                    traded += -diff
                elif diff > 0:
                    buys.append((od, diff))
            need = sum(d * (1 + m.cost[t, od.sid]) for od, d in buys)
            scale = min(1.0, book.cash / need) if need > 0 else 1.0
            for od, d in buys:
                j, x = od.sid, d * scale
                book.cash -= x * (1 + m.cost[t, j])
                traded += x
                p = book.positions.get(j)
                if p:
                    p.shares += x / o[j]
                    if od.stop is not None:
                        p.stop = od.stop
                else:
                    book.positions[j] = Position(x / o[j], t, o[j], od.stop)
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
            pending = list(decide(t, book))
    idx = pd.Index(m.days)
    equity = pd.Series(eq, idx)
    inv = pd.Series(np.divide(val_p, eq, out=np.zeros(T), where=np.asarray(eq) > 0), idx)
    years = max(T / 252, 1e-9)
    return Result(equity, pd.Series(cash_p, idx), pd.Series(val_p, idx), inv,
                  pd.DataFrame(trades, columns=['sid', 'entry_day', 'exit_day', 'entry_px', 'exit_px', 'reason']),
                  traded / max(equity.mean(), 1e-12) / years, float(inv.mean()))
