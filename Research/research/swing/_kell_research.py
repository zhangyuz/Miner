"""Measurement for the Kell book-rules test (docs/superpowers/specs/2026-12-05-kell-book-rules-design.md).

Trades follow production exits (``_kell``): entry at the next open, skipped when it opens within
0.25 ATR of the stop, stop intraday, close below EMA20 or the MAX_HOLD-th session -> next open.
Outcomes are in R = (exit - entry) / (entry - stop), net of a per-side cost. Each signal is compared
with up to ``k`` same-day controls of similar RS traded with the same stop distance in ATR.
``exit_trade`` replays one trade under the book's exits (docs/superpowers/specs/2026-12-06-kell-exits-design.md).
"""
import zlib
from typing import Dict, List, NamedTuple, Optional, Tuple

import numpy as np
import pandas as pd
from pandas import DataFrame
from scipy import stats

from ..momentum import cost_per_side
from dataminer.swing._kell import MAX_HOLD, MIN_RISK_ATR, POP_RVOL


def trade_r(o, lo, c, e20, atr, i: int, stop: float) -> Tuple[float, float]:
    """(gross return, risk as a fraction of entry) of a trade signalled on bar ``i``; NaNs if none."""
    n = len(c)
    if i + 1 >= n:
        return np.nan, np.nan
    entry = o[i + 1]
    if not entry - stop >= MIN_RISK_ATR * atr[i]:
        return np.nan, np.nan
    risk = (entry - stop) / entry
    for j in range(i + 1, min(i + MAX_HOLD, n - 1) + 1):
        if lo[j] <= stop:
            return min(stop, o[j]) / entry - 1, risk
        if c[j] < e20[j] or j == i + MAX_HOLD:
            return (o[j + 1] / entry - 1, risk) if j + 1 < n else (np.nan, np.nan)
    return np.nan, np.nan


def net_r(ret: float, risk: float, cost: float) -> float:
    """R after paying ``cost`` per side on entry and exit."""
    return (ret - 2 * cost) / risk


IGNITION_RANGE_ATR = 1.5
REST_SESSIONS = 3
EXTENSION_ATR = 2.0
RULES = ('E0', 'E1', 'E2', 'E3', 'E4', 'wedge_drop', 'ema10')
DECIDED = ('E1', 'E2', 'E3', 'E4')


class ExitBars(NamedTuple):
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    ema10: np.ndarray
    ema20: np.ndarray
    atr: np.ndarray
    rvol: np.ndarray


class ExitResult(NamedTuple):
    ret: float      # gross return; NaN when skipped or open
    risk: float     # initial risk as a fraction of entry
    exit: int       # bar whose price closed the trade; -1 if none
    reason: str     # 'stop', 'ratchet', 'trail', 'time', 'open' or 'skipped'


def exit_bars(frame: DataFrame) -> ExitBars:
    """The ``kell_frame`` columns the exit rules read, as float arrays."""
    return ExitBars(*(frame[k].to_numpy(dtype=float) for k in ExitBars._fields))


def _ignition(b: ExitBars, j: int) -> bool:
    rng = b.high[j] - b.low[j]
    return bool(b.close[j] > b.close[j - 1] and rng > 0 and (b.close[j] - b.low[j]) / rng >= 0.5
                and (rng >= IGNITION_RANGE_ATR * b.atr[j - 1] or b.rvol[j] >= POP_RVOL))


def _trail(b: ExitBars, j: int, rule: str, extended: bool) -> bool:
    c, e10, e20 = b.close[j], b.ema10[j], b.ema20[j]
    if rule == 'ema10' or (rule in ('E3', 'E4') and extended):
        return bool(c < e10 or c < e20)
    if rule == 'wedge_drop':
        return bool(c < min(e10, e20))
    return bool(c < e20)


def exit_trade(b: ExitBars, i: int, stop: float, rule: str) -> ExitResult:
    """Replay the trade signalled on bar ``i`` with initial ``stop`` under exit ``rule``.

    Each bar: the stop is checked first (fills at min(stop, open)), then the close signal (sells at
    the next open), then the ratchets, which take effect from the next bar. Stops only rise.
    """
    if rule not in RULES:
        raise ValueError(f'unknown exit rule {rule!r}')
    n = len(b.close)
    if i + 1 >= n:
        return ExitResult(np.nan, np.nan, -1, 'open')
    entry = b.open[i + 1]
    if not entry - stop >= MIN_RISK_ATR * b.atr[i]:
        return ExitResult(np.nan, np.nan, -1, 'skipped')
    risk, initial = (entry - stop) / entry, stop
    ignite, reconfirm = rule in ('E1', 'E4'), rule in ('E2', 'E4')
    top, top_bar, extended = b.high[i], i, False
    for j in range(i + 1, min(i + MAX_HOLD, n - 1) + 1):
        if b.low[j] <= stop:
            return ExitResult(min(stop, b.open[j]) / entry - 1, risk, j, 'stop' if stop == initial else 'ratchet')
        trail = _trail(b, j, rule, extended)
        if trail or j == i + MAX_HOLD:
            if j + 1 >= n:
                return ExitResult(np.nan, np.nan, -1, 'open')
            return ExitResult(b.open[j + 1] / entry - 1, risk, j + 1, 'trail' if trail else 'time')
        if ignite and _ignition(b, j):
            stop = max(stop, b.low[j])
        if reconfirm and b.high[j] > top:
            if j - top_bar - 1 >= REST_SESSIONS:
                stop = max(stop, float(b.low[top_bar + 1:j].min()))
            top, top_bar = b.high[j], j
        if b.close[j] >= b.ema10[j] + EXTENSION_ATR * b.atr[j]:
            extended = True
    return ExitResult(np.nan, np.nan, -1, 'open')


Pool = Dict[pd.Timestamp, List[Tuple[str, int, float, bool]]]


def match_controls(signals: DataFrame, pool: Pool, data: Dict[str, tuple], k: int = 10,
                   rs_band: float = 0.10, controls: Optional[list] = None) -> DataFrame:
    """Signals with their matched-control outcomes; signals without any control are dropped.

    ``signals``: ticker, i, date, rs, d_atr, uptrend, ret, risk, dv. ``pool[date]``: (ticker, bar,
    rs, in_uptrend) of non-signalling names. ``data[ticker]``: (open, low, close, ema20, atr,
    50-day dollar volume) arrays. Uptrend signals take uptrend controls only. When ``controls`` is
    a list, one dict per control trade is appended to it (for the fixed-effects regression).
    """
    rows = []
    for s in signals.to_dict('records'):
        cands = [p for p in pool.get(s['date'], [])
                 if p[0] != s['ticker'] and abs(p[2] - s['rs']) <= rs_band and (p[3] or not s['uptrend'])]
        rng = np.random.default_rng(zlib.crc32(f"{s['ticker']}{s['date']}".encode()))
        rng.shuffle(cands)
        net, nr, used = [], [], []
        for t, i, rs, _ in cands:
            o, lo, c, e20, atr, dv = data[t]
            ret, risk = trade_r(o, lo, c, e20, atr, i, c[i] - s['d_atr'] * atr[i])
            if not np.isnan(ret):
                cost = cost_per_side(dv[i])
                net.append(ret - 2 * cost)
                nr.append(net_r(ret, risk, cost))
                used.append({'ticker': t, 'date': s['date'], 'net_r': nr[-1], 'rs': rs, 'd_atr': s['d_atr'],
                             'atr_pct': atr[i] / c[i], 'signal_ticker': s['ticker']})
            if len(net) == k:
                break
        if not net:
            continue
        if controls is not None:
            controls.extend(used)
        cost = cost_per_side(s['dv'])
        rec = {**s, 'net': s['ret'] - 2 * cost, 'net_r': net_r(s['ret'], s['risk'], cost),
               'ctrl_net': float(np.mean(net)), 'ctrl_net_r': float(np.mean(nr)), 'n_ctrl': len(net)}
        rec['lift'], rec['lift_r'] = rec['net'] - rec['ctrl_net'], rec['net_r'] - rec['ctrl_net_r']
        rows.append(rec)
    return pd.DataFrame(rows, columns=None if rows else list(signals.columns) + [
        'net', 'net_r', 'ctrl_net', 'ctrl_net_r', 'n_ctrl', 'lift', 'lift_r'])


def _cluster_meat(X: np.ndarray, u: np.ndarray, clusters: np.ndarray) -> np.ndarray:
    scores = pd.DataFrame(X * u[:, None]).groupby(np.asarray(clusters)).sum().to_numpy()
    return scores.T @ scores


def clustered_mean(x, clusters) -> Tuple[float, float]:
    """Mean and its t-statistic with standard errors clustered by ``clusters``."""
    x = np.asarray(x, float)
    if len(x) < 2:
        return np.nan, np.nan
    se = np.sqrt(_cluster_meat(np.ones((len(x), 1)), x - x.mean(), clusters)[0, 0]) / len(x)
    return float(x.mean()), float(x.mean() / se) if se > 0 else np.nan


def _ols_clustered(y: np.ndarray, X: np.ndarray, clusters) -> Tuple[np.ndarray, np.ndarray]:
    bread = np.linalg.pinv(X.T @ X)
    beta = bread @ X.T @ y
    v = bread @ _cluster_meat(X, y - X @ beta, clusters) @ bread
    return beta, v


def clustered_diff(x, kept, clusters) -> Tuple[float, float]:
    """Mean of the kept rows minus the rest, and its cluster-robust t-statistic."""
    x, kept = np.asarray(x, float), np.asarray(kept, bool)
    if kept.sum() < 2 or (~kept).sum() < 2:
        return np.nan, np.nan
    beta, v = _ols_clustered(x, np.column_stack([np.ones(len(x)), kept.astype(float)]), clusters)
    se = np.sqrt(v[1, 1])
    return float(beta[1]), float(beta[1] / se) if se > 0 else np.nan


def fe_two_way(y, X, fe, c1, c2) -> Tuple[np.ndarray, np.ndarray]:
    """OLS of ``y`` on ``X`` with ``fe`` fixed effects; SE two-way clustered (Cameron-Gelbach-Miller)."""
    y, X = np.asarray(y, float), np.asarray(X, float)
    groups = pd.Series(np.asarray(fe))
    yd = y - pd.Series(y).groupby(groups).transform('mean').to_numpy()
    Xd = X - pd.DataFrame(X).groupby(groups).transform('mean').to_numpy()
    bread = np.linalg.pinv(Xd.T @ Xd)
    beta = bread @ Xd.T @ yd
    u = yd - Xd @ beta
    both = pd.Series(list(zip(np.asarray(c1), np.asarray(c2)))).factorize()[0]
    meat = _cluster_meat(Xd, u, c1) + _cluster_meat(Xd, u, c2) - _cluster_meat(Xd, u, both)
    return beta, np.sqrt(np.clip(np.diag(bread @ meat @ bread), 0, None))


def holm(p: Dict[str, float], alpha: float = 0.10) -> Dict[str, bool]:
    """Holm step-down: which hypotheses are rejected at family-wise level ``alpha``."""
    out = {name: False for name in p}
    ordered = sorted(p, key=lambda name: p[name])
    for rank, name in enumerate(ordered):
        if not p[name] <= alpha / (len(ordered) - rank):
            break
        out[name] = True
    return out


def dose_response(x, lift, q: int = 5) -> Tuple[DataFrame, float, float]:
    """Lift by equal-count quantile of ``x`` (ties split by order), and Spearman rho / p over rows."""
    x, lift = pd.Series(np.asarray(x, float)), pd.Series(np.asarray(lift, float))
    ok = x.notna() & lift.notna()
    x, lift = x[ok], lift[ok]
    if len(x) < q:
        return pd.DataFrame(columns=['bin', 'n', 'x_lo', 'x_hi', 'lift']), np.nan, np.nan
    bins = pd.qcut(x.rank(method='first'), q, labels=False)
    table = (pd.DataFrame({'bin': bins, 'x': x, 'lift': lift}).groupby('bin')
             .agg(n=('x', 'size'), x_lo=('x', 'min'), x_hi=('x', 'max'), lift=('lift', 'mean')).reset_index())
    rho, pv = stats.spearmanr(x, lift)
    return table, float(rho), float(pv)


VERDICT_UNIVERSES = ('design', 'mid', 'explored', 'fresh')


def _months(d: DataFrame) -> np.ndarray:
    return d['date'].dt.to_period('M').astype(str).to_numpy()


def paired_verdicts(d: DataFrame, alpha: float = 0.10, min_changed: int = 30) -> DataFrame:
    """Adoption decisions for the exit rules, one row per (stage, rule) in ``DECIDED``.

    ``d`` has one row per (universe, stage, rule, trade) with ``dr`` = net R(rule) - net R(E0).
    Adopt when mean dr > 0 in design and mid, > 0 in explored or fresh, and the pooled design+mid
    one-sided p (month-clustered) survives Holm over every row; fewer than ``min_changed`` mid
    trades with dr != 0 is too few to judge. ``chosen`` marks each stage's adopted rule with the
    largest pooled mean dr.
    """
    d = d[d['rule'].isin(DECIDED)]
    rows = []
    for (stage, rule), g in d.groupby(['stage', 'rule'], sort=False):
        row = {'stage': stage, 'rule': rule}
        for u in VERDICT_UNIVERSES:
            cell = g[g['universe'] == u]
            row[f'dr_{u}'], row[f't_{u}'] = (clustered_mean(cell['dr'].to_numpy(), _months(cell))
                                             if len(cell) else (np.nan, np.nan))
        pool = g[g['universe'].isin(('design', 'mid'))]
        row['changed_mid'] = int((g.loc[g['universe'] == 'mid', 'dr'] != 0).sum())
        row['dr_pool'], row['t_pool'] = (clustered_mean(pool['dr'].to_numpy(), _months(pool))
                                         if len(pool) else (np.nan, np.nan))
        row['p'] = float(stats.norm.sf(row['t_pool'])) if np.isfinite(row['t_pool']) else 1.0
        rows.append(row)
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    ok = holm({k: p for k, p in enumerate(out['p'])}, alpha)
    out['holm'] = [ok[k] for k in range(len(out))]
    verdicts, failed = [], []
    for r in out.itertuples():
        checks = {'design>0': r.dr_design > 0, 'mid>0': r.dr_mid > 0,
                  'explored|fresh>0': r.dr_explored > 0 or r.dr_fresh > 0, f'Holm@{alpha:.0%}': r.holm}
        failed.append([k for k, v in checks.items() if not v])
        verdicts.append('too few to judge' if r.changed_mid < min_changed
                        else 'ADOPT' if all(checks.values()) else 'reject')
    out['verdict'], out['failed'] = verdicts, failed
    out['chosen'] = False
    adopted = out[out['verdict'] == 'ADOPT']
    if len(adopted):
        out.loc[adopted.groupby('stage')['dr_pool'].idxmax().to_numpy(), 'chosen'] = True
    return out
