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
from dataminer.swing._kell_loose import loose_exit
from dataminer.swing._kell_research import net_r

FINISHED = ('stop', 'trail', 'time')


def tradable(ret: float, risk: float, cost: float) -> tuple:
    """(ret, risk) with the entry raised by (1 + cost); risk is the stop distance as a fraction of the entry."""
    return (1 + ret) / (1 + cost) - 1, 1 - (1 - risk) / (1 + cost)


def trade(a: dict, i: int, stop: float, trail: str, cap) -> dict | None:
    """Net R of the trade signalled on bar i with `stop`, or None unless it finished (stop/trail/time)."""
    r = loose_exit(a['open'], a['low'], a['close'], a['ema20'], a['sma50'], a['atr'], i, stop, trail, cap)
    if r.reason not in FINISHED:
        return None
    cost = cost_per_side(a['dv'][i])
    return {'net_r': net_r(*tradable(r.ret, r.risk, cost), cost), 'exit_bar': int(r.exit), 'reason': r.reason}


def match(signals: DataFrame, pool: dict, arrays: dict, trail: str, cap, k: int = 10, band: float = 0.10) -> DataFrame:
    """Signals (ticker, i, date, rs, d_atr, net_r) with ctrl_r, n_ctrl and lift = net_r - ctrl_r.

    pool[date]: (ticker, bar, rs) of same-day, same-universe uptrend non-signalling names with >= 252 bars. Candidates
    within the RS band, other than the signal's ticker, are sorted, then shuffled with the signal's seed; the first k
    finished trades (same stop distance in ATR, same exit) are the controls. Signals without a control are dropped and
    counted in attrs['no_control']; attrs['controls'] lists (signal ticker, control ticker) pairs in order.
    """
    rows, chosen, none = [], [], 0
    for s in signals.to_dict('records'):
        cands = sorted(p for p in pool.get(s['date'], []) if p[0] != s['ticker'] and abs(p[2] - s['rs']) <= band)
        seed = zlib.crc32(f"{s['ticker']}{pd.Timestamp(s['date']):%Y-%m-%d}".encode('utf-8'))
        np.random.default_rng(seed).shuffle(cands)
        got = []
        for t, i, _ in cands:
            a = arrays[t]
            r = trade(a, i, a['close'][i] - s['d_atr'] * a['atr'][i], trail, cap)
            if r is not None:
                got.append(r['net_r'])
                chosen.append((s['ticker'], t))
                if len(got) == k:
                    break
        if not got:
            none += 1
            continue
        ctrl = float(np.mean(got))
        rows.append({**s, 'ctrl_r': ctrl, 'n_ctrl': len(got), 'lift': s['net_r'] - ctrl})
    out = DataFrame(rows, columns=None if rows else list(signals.columns) + ['ctrl_r', 'n_ctrl', 'lift'])
    out.attrs['no_control'], out.attrs['controls'] = none, chosen
    return out
