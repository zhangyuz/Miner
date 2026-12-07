"""Stage-1 selection rule (spec: Decision rules / Stage 1 and the bootstrap rule).

Quintile cutoffs from the pooled explore distribution, ties to the lower quintile; favourable = the 2 quintiles in the
hypothesised direction; a feature is picked when lift is monotone in design and in explored and the pooled
favourable-vs-other difference has a 40-session date-block bootstrap one-sided p < 0.025. F8 is report-only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
from pandas import DataFrame

from dataminer.pit._features import DIRECTION

P_PICK, BLOCK, DRAWS, SEED, MAX_REDRAW = 0.025, 40, 10_000, 20261206, 0.01
REPORT_ONLY = ('F8',)


def cutoffs(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, float)
    return np.percentile(x[~np.isnan(x)], [20, 40, 60, 80])


def quintile(x: np.ndarray, cuts: np.ndarray) -> np.ndarray:
    """0-4 with values on a cutoff in the lower quintile; NaN -> -1."""
    x = np.asarray(x, float)
    return np.where(np.isnan(x), -1, np.searchsorted(cuts, x, side='left'))


def favourable(q: np.ndarray, direction: int) -> np.ndarray:
    q = np.asarray(q)
    return (q >= 3) if direction > 0 else ((q >= 0) & (q <= 1))


def monotone(lift: np.ndarray, q: np.ndarray, direction: int):
    """Mean lift per quintile non-decreasing in the hypothesised direction; None if a quintile is empty."""
    lift, q = np.asarray(lift, float), np.asarray(q)
    means = []
    for k in range(5):
        sel = q == k
        if not sel.any():
            return None
        means.append(lift[sel].mean())
    steps = np.diff(means) * direction
    return bool((steps >= 0).all())


def block_bootstrap(dates, x, kept, block: int = BLOCK, draws: int = DRAWS, seed: int = SEED) -> dict:
    """est = mean(x[kept]) - mean(x[~kept]); blocks of `block` consecutive distinct dates resampled with replacement;
    p = (1 + #{est* <= 0}) / (1 + draws). Draws with an empty group are redrawn and counted."""
    x, kept = np.asarray(x, float), np.asarray(kept, bool)
    if kept.all() or not kept.any():
        return {'est': np.nan, 'p': np.nan, 'redraw_share': np.nan, 'status': 'inconclusive'}
    est = float(x[kept].mean() - x[~kept].mean())
    uniq, pos = np.unique(np.asarray(dates), return_inverse=True)
    b = pos // block
    nb = int(b.max()) + 1
    sk, nk = np.bincount(b, x * kept, nb), np.bincount(b, kept.astype(float), nb)
    so, no = np.bincount(b, x * ~kept, nb), np.bincount(b, (~kept).astype(float), nb)
    rng = np.random.default_rng(seed)
    out, redraws = [], 0
    while len(out) < draws:
        idx = rng.integers(0, nb, (draws - len(out), nb))
        n1, n0 = nk[idx].sum(1), no[idx].sum(1)
        ok = (n1 > 0) & (n0 > 0)
        redraws += int((~ok).sum())
        out.extend((sk[idx].sum(1)[ok] / n1[ok] - so[idx].sum(1)[ok] / n0[ok]).tolist())
        if redraws > 50 * draws:
            break
    boot = np.asarray(out[:draws])
    share = redraws / (redraws + len(boot))
    p = float((1 + (boot <= 0).sum()) / (1 + len(boot)))
    return {'est': est, 'p': p, 'redraw_share': float(share),
            'status': 'inconclusive' if share > MAX_REDRAW or len(boot) < draws else 'ok'}


def pick(table: DataFrame) -> dict:
    """table: rows (feature, universe in design/explored, quintile 0-4, lift_mean, n) plus one row per feature with
    universe 'pooled' carrying p and status. Returns {feature: {'picked', 'reason'}}."""
    out = {}
    for f, g in table.groupby('feature'):
        d = DIRECTION[f]
        if f in REPORT_ONLY:
            out[f] = {'picked': False, 'reason': 'report-only (sector missing for delisted names)'}
            continue
        mono = {}
        for u in ('design', 'explored'):
            gu = g[g['universe'] == u]
            if set(gu['quintile']) != set(range(5)) or (gu['n'] <= 0).any():
                mono[u] = None
            else:
                means = gu.sort_values('quintile')['lift_mean'].to_numpy()
                mono[u] = bool((np.diff(means) * d >= 0).all())
        pooled = g[g['universe'] == 'pooled'].iloc[0]
        if None in mono.values():
            out[f] = {'picked': False, 'reason': 'inconclusive: empty quintile'}
        elif pooled['status'] != 'ok':
            out[f] = {'picked': False, 'reason': 'inconclusive: bootstrap'}
        elif not all(mono.values()):
            out[f] = {'picked': False, 'reason': f'not monotone {mono}'}
        elif not pooled['p'] < P_PICK:
            out[f] = {'picked': False, 'reason': f"p {pooled['p']:.4f} >= {P_PICK}"}
        else:
            out[f] = {'picked': True, 'reason': f"monotone in both, p {pooled['p']:.4f}"}
    return out


def write_picks(path, picks: dict) -> None:
    """Write once: an existing file is never replaced."""
    path = Path(path)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    with os.fdopen(fd, 'w') as fh:
        json.dump(picks, fh, indent=2, default=str)


SIGNAL_END, EXIT_END = '2018-03-01', '2018-05-01'  # explore: signal date < SIGNAL_END, exit date < EXIT_END


def explore_window(signal_date, exit_date) -> bool:
    """True when a trade belongs to the stage-1 explore set (exit_date NaT = unfinished -> False)."""
    import pandas as pd
    if pd.isna(exit_date):
        return False
    return pd.Timestamp(signal_date) < pd.Timestamp(SIGNAL_END) and pd.Timestamp(exit_date) < pd.Timestamp(EXIT_END)
