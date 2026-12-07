"""Momentum portfolio strategies with Kell overlays (overlay spec rev 3: Strategies).

Each `strategy(...)` returns `decide(t, book) -> list[Order]` for `_portfolio.run`. Arrays are day x sid; decisions
use data up to the close of t only.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from dataminer.pit._portfolio import Order

N_HOLD, N_CAND, LOOKBACK, C_WEIGHT, MIN_BARS, MIN_PRICE, K_CAP = 20, 40, 20, 2.0, 252, 5.0, 30
NAMES = ('B0', 'A', 'B', 'C', 'K')


def momentum(close: np.ndarray) -> np.ndarray:
    """12-1 score close[t-21] / close[t-252] - 1 (NaN before 252 rows)."""
    c = np.asarray(close, float)
    out = np.full(c.shape, np.nan)
    out[252:] = c[231:-21] / c[:-252] - 1
    return out


def month_ends(days) -> set:
    """Indices of the last session of each month that has a following session."""
    p = pd.DatetimeIndex(pd.to_datetime(list(days))).to_period('M')
    return {t for t in range(len(p) - 1) if p[t] != p[t + 1]}


def strategy(name, close, member, signal, stop, regime_on, days, n=N_HOLD, ema20=None, rs=None,
             min_bars=MIN_BARS, price=None):
    """price: the traded (unadjusted) close for the $5 floor; None = use `close`; False = no floor (only when no
    unadjusted price exists, e.g. Mongo bars, whose split-adjusted history understates old prices) but a close on
    the decision day is still required."""
    if name not in NAMES:
        raise ValueError(name)
    close = np.asarray(close, float)
    floor = (np.isfinite(close) if price is False
             else np.asarray(close if price is None else price, float) >= MIN_PRICE)
    score = momentum(close)
    nbars = np.cumsum(np.isfinite(close), axis=0)
    base_ok = member & (nbars >= min_bars) & floor
    ok = base_ok & np.isfinite(score)
    me = month_ends(days)
    sig = np.asarray(signal, bool)
    cs = np.cumsum(sig, axis=0)
    before = np.zeros_like(cs)
    before[LOOKBACK:] = cs[:-LOOKBACK]
    recent = (cs - before) > 0                      # a signal in t-19..t
    state = {'S': set(), 'stats': {'selections': []}}

    def ranked(t, k):
        idx = np.flatnonzero(ok[t])
        return list(idx[np.argsort(-score[t, idx], kind='stable')][:k])

    def rotate(book, targets: dict):
        os = [Order(j, None) for j in book.positions if j not in targets]
        return os + [Order(j, w) for j, w in targets.items()]

    def decide(t, book):
        held = set(book.positions)
        if name in ('B0', 'B', 'C'):
            if t not in me:
                return []
            if not regime_on[t]:
                return [Order(j, None) for j in held]
            if name == 'B':
                cand = ranked(t, N_CAND)
                top = sorted(cand, key=lambda j: (not recent[t, j], cand.index(j)))[:n]
                return rotate(book, {j: 1 / n for j in top})
            top = ranked(t, n)
            if name == 'B0':
                return rotate(book, {j: 1 / n for j in top})
            w = {j: (C_WEIGHT if recent[t, j] else 1.0) for j in top}
            tot = sum(w.values())
            return rotate(book, {j: v / tot for j, v in w.items()})
        if name == 'A':
            os = []
            if t in me:
                state['S'] = set(ranked(t, n)) if regime_on[t] else set()
                state['stats']['selections'].append((t, sorted(int(j) for j in state['S'])))
                os += [Order(j, None) for j in held if j not in state['S']]
            if regime_on[t]:
                for j in sorted(state['S']):
                    if j not in held and sig[t, j]:
                        os.append(Order(j, 1 / n, float(stop[t, j])))
            return os
        # K: pure Kell, E0 exits (close < ema20 -> next open; 30 sessions after the signal bar), n slots
        os, staying = [], set(held)
        for j, p in book.positions.items():
            if close[t, j] < ema20[t, j] or t >= p.entry_day - 1 + K_CAP:
                os.append(Order(j, None))
                staying.discard(j)
        free = n - len(staying)
        if free > 0:
            cand = [j for j in np.flatnonzero(sig[t] & base_ok[t]) if j not in held]
            cand.sort(key=lambda j: -rs[t, j] if np.isfinite(rs[t, j]) else np.inf)   # missing RS last
            os += [Order(j, 1 / n, float(stop[t, j])) for j in cand[:free]]
        return os

    decide.stats = state['stats']
    return decide


def a_fill_rate(selections: list, fills: pd.DataFrame, start: int, end: int) -> float:
    """Share of A's selected slots (decisions at t >= start) that got an executed buy before the next decision."""
    sel = [(t, S) for t, S in selections if t >= start]
    bounds = [t for t, _ in sel[1:]] + [end]
    buys = fills[fills['side'] == 'buy']
    slots = got = 0
    for (t, S), nxt in zip(sel, bounds):
        b = set(buys.loc[(buys['day'] > t) & (buys['day'] <= nxt), 'sid'])
        slots += len(S)
        got += len(set(S) & b)
    return got / slots if slots else float('nan')


def gate(sharpes: dict) -> dict:
    """Variants whose explore Sharpe is at least B0's go to confirm."""
    b = sharpes['B0']
    return {k: bool(v >= b) for k, v in sharpes.items() if k in ('A', 'B', 'C')}


MIN_SHARPE_GAIN, MAX_EXTRA_DD, HOLM_ALPHA = 0.10, 0.02, 0.10


def verdict(table: dict, pvals: dict, gated: list, robust: dict) -> dict:
    """Confirm decision (spec: Decision rule). table[name] has sharpe and maxdd for B0, SPX and each gated variant;
    pvals: one-sided bootstrap p of Sharpe(V) - Sharpe(B0); robust[V]: the verdict holds under every sensitivity.
    A variant is automatable when all four conditions hold and it is robust."""
    from dataminer.pit._perf import holm
    passed = holm({v: pvals[v] for v in gated}, HOLM_ALPHA) if gated else {}
    b, spx, detail, ok = table['B0'], table['SPX'], {}, []
    for v in gated:
        t = table[v]
        c = {'sharpe_gain': t['sharpe'] - b['sharpe'] >= MIN_SHARPE_GAIN, 'holm': passed[v],
             'drawdown': t['maxdd'] >= b['maxdd'] - MAX_EXTRA_DD, 'beats_spx': t['sharpe'] > spx['sharpe'],
             'robust': bool(robust.get(v))}
        detail[v] = c
        if all(c.values()):
            ok.append(v)
    return {'automatable': ok, 'detail': detail,
            'result': 'automatable: ' + ', '.join(ok) if ok else 'no overlay'}


def decide_all(monthly: dict, tables: dict, gated: list) -> dict:
    """Overlay v2 spec, Change 7. monthly[scenario][name]: the scenario's monthly returns (B0 and every gated V);
    tables[scenario]: its summary table (sharpe, maxdd for B0, SPX, V). 'main' is the primary run. Every scenario is
    re-bootstrapped and judged on all four conditions with Holm over `gated`; V is robust when it is automatable in
    every non-main scenario. Returns the final verdict, the per-scenario verdicts and the tests."""
    from dataminer.pit._perf import sharpe_diff_test
    tests = {s: {v: sharpe_diff_test(np.asarray(m[v]), np.asarray(m['B0'])) for v in gated}
             for s, m in monthly.items()}
    scen = {s: verdict(tables[s], {v: tests[s][v]['p'] for v in gated}, gated, {v: True for v in gated})
            for s in monthly if s != 'main'}
    robust = {v: all(v in sv['automatable'] for sv in scen.values()) for v in gated}
    final = verdict(tables['main'], {v: tests['main'][v]['p'] for v in gated}, gated, robust)
    return {'verdict': final, 'scenarios': scen, 'tests': tests}


def cost_from_dv(dv: pd.DataFrame, window: int = 50, min_obs: int = 40) -> np.ndarray:
    """Overlay v2 spec, Change 3: cost_per_side of the mean dollar volume over the `window` sessions before each day
    (at least `min_obs` present), NaN otherwise (the engine then charges its top tier)."""
    from dataminer.momentum import cost_per_side
    m = dv.shift(1).rolling(window, min_periods=min_obs).mean().to_numpy(float)
    return np.where(np.isfinite(m), cost_per_side(np.nan_to_num(m)), np.nan)
