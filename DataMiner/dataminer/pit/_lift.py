"""Tradable E0 trades and the frozen matched-control procedure (spec: Signals, trades and lift).

The fill is a marketable order right after the open: open x (1 + cost_per_side), so no fill uses the auction price
that decided eligibility; the outcome then pays 2 x cost_per_side as usual (net_r).
"""

from __future__ import annotations

import zlib

import numpy as np
import pandas as pd
from pandas import DataFrame

from dataminer.momentum import cost_per_side
from dataminer.swing._kell import MIN_RISK_ATR
from dataminer.swing._kell_loose import loose_exit
from dataminer.swing._kell_research import ExitResult, net_r

FINISHED = ('stop', 'trail', 'time', 'ended')


def entry_status(a: dict, i: int, stop: float) -> str:
    """'no_bar' (no next-session bar), 'skipped' (MIN_RISK_ATR fails at that open) or 'entered'; uses no outcome."""
    o, c = a['open'], a['close']
    if i + 1 >= len(c) or not np.isfinite(o[i + 1]) or not np.isfinite(c[i + 1]):
        return 'no_bar'
    return 'entered' if o[i + 1] - stop >= MIN_RISK_ATR * a['atr'][i] else 'skipped'


def pit_exit(a: dict, i: int, stop: float, trail: str, cap, stop_mode: str, zero: bool = False) -> ExitResult:
    """E0-style exit on venue bars placed on the session calendar (missing sessions are NaN rows; edge spec:
    Signals, trades, controls). Entry at the next session's open ('no_bar' if that session is missing). The entry day
    checks the stop on the close only (its low may precede the fill); later days: low <= stop fills at min(stop, open),
    or with stop_mode 'close' a close <= stop fills at that close. A trail break or the cap (counted in sessions,
    missing ones included) sells at the next valid open. a['ended']: the series ended before the panel did, so a
    trade still open after its last bar settles at the last close (payoff -100% with `zero`), reason 'ended';
    otherwise it is 'open'."""
    o, lo, c, atr = a['open'], a['low'], a['close'], a['atr']
    line = a['ema20'] if trail == 'ema20' else np.fmin(a['ema20'], a['sma50'])
    n = len(c)
    status = entry_status(a, i, stop)
    if status != 'entered':
        return ExitResult(np.nan, np.nan, -1, status)
    entry = o[i + 1]
    risk, pending = (entry - stop) / entry, None
    for j in range(i + 1, n):
        if not np.isfinite(c[j]):
            if pending is None and j - i >= cap:
                pending = 'time'
            continue
        if pending is not None and np.isfinite(o[j]):
            return ExitResult(o[j] / entry - 1, risk, j, pending)
        if j == i + 1 or stop_mode == 'close':
            if c[j] <= stop:
                return ExitResult(c[j] / entry - 1, risk, j, 'stop')
        elif lo[j] <= stop:
            return ExitResult(min(stop, o[j]) / entry - 1, risk, j, 'stop')
        if pending is None and (c[j] < line[j] or j - i >= cap):
            pending = 'trail' if c[j] < line[j] else 'time'
    if a.get('ended', False):
        last = c[np.isfinite(c)][-1]
        return ExitResult(-1.0 if zero else last / entry - 1, risk, n - 1, 'ended')
    return ExitResult(np.nan, np.nan, -1, 'open')


def tradable(ret: float, risk: float, cost: float) -> tuple:
    """(ret, risk) with the entry raised by (1 + cost); risk is the stop distance as a fraction of the entry."""
    return (1 + ret) / (1 + cost) - 1, 1 - (1 - risk) / (1 + cost)


def trade(a: dict, i: int, stop: float, trail: str, cap, stop_mode: str | None = None, zero: bool = False) -> dict | None:
    """Net R of the trade signalled on bar i with `stop`, or None unless it finished (stop/trail/time/ended).
    stop_mode None: loose_exit (stage 1, Mongo bars); 'low' | 'close': pit_exit (venue bars)."""
    r = (loose_exit(a['open'], a['low'], a['close'], a['ema20'], a['sma50'], a['atr'], i, stop, trail, cap)
         if stop_mode is None else pit_exit(a, i, stop, trail, cap, stop_mode, zero))
    if r.reason not in FINISHED:
        return None
    cost = cost_per_side(a['dv'][i])
    return {'net_r': net_r(*tradable(r.ret, r.risk, cost), cost), 'exit_bar': int(r.exit), 'reason': r.reason}


def match(signals: DataFrame, pool: dict, arrays: dict, trail: str, cap, k: int = 10, band: float = 0.10,
          stop_mode: str | None = None, zero: bool = False) -> DataFrame:
    """Signals (ticker, i, date, rs, d_atr, net_r) with ctrl_r, n_ctrl and lift = net_r - ctrl_r.

    pool[date]: (ticker, bar, rs) of same-day, same-universe uptrend non-signalling names with >= 252 bars. Candidates
    within the RS band, other than the signal's ticker, are sorted, then shuffled with the signal's seed; the first k
    finished trades (same stop distance in ATR, same exit) are the controls. Signals without a control are dropped and
    counted in attrs['no_control']; attrs['controls'] lists (signal ticker, control ticker) pairs in order.
    """
    rows, chosen, none, unresolved = [], [], 0, 0
    for s in signals.to_dict('records'):
        cands = sorted(p for p in pool.get(s['date'], []) if p[0] != s['ticker'] and abs(p[2] - s['rs']) <= band)
        seed = zlib.crc32(f"{s['ticker']}{pd.Timestamp(s['date']):%Y-%m-%d}".encode('utf-8'))
        np.random.default_rng(seed).shuffle(cands)
        got, used = [], 0
        for t, i, _ in cands:
            a = arrays[t]
            stop = a['close'][i] - s['d_atr'] * a['atr'][i]
            if stop_mode is None:
                r = trade(a, i, stop, trail, cap)
                if r is None:
                    continue
            else:                                   # PIT: chosen when entered; the outcome never decides selection
                if entry_status(a, i, stop) != 'entered':
                    continue
                r = trade(a, i, stop, trail, cap, stop_mode, zero)
                if r is None:
                    unresolved += 1
            chosen.append((s['ticker'], t))
            used += 1
            if r is not None:
                got.append(r['net_r'])
            if used == k:
                break
        if not got:
            none += 1
            continue
        ctrl = float(np.mean(got))
        rows.append({**s, 'ctrl_r': ctrl, 'n_ctrl': len(got), 'lift': s['net_r'] - ctrl})
    out = DataFrame(rows, columns=None if rows else list(signals.columns) + ['ctrl_r', 'n_ctrl', 'lift'])
    out.attrs['no_control'], out.attrs['controls'], out.attrs['unresolved'] = none, chosen, unresolved
    return out
