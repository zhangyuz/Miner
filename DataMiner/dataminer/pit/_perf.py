"""Portfolio statistics (overlay spec rev 3: Decision rule, Reported numbers). Sharpe uses monthly returns, rf = 0."""

from __future__ import annotations

import numpy as np
import pandas as pd

BLOCK, DRAWS, SEED = 6, 10_000, 20261206


def monthly(equity: pd.Series) -> pd.Series:
    """Month returns; the first month is measured from the starting equity of 1."""
    m = equity.groupby(equity.index.to_period('M')).last()
    return m / m.shift(1, fill_value=1.0) - 1


def sharpe(r) -> float:
    r = np.asarray(r, float)
    sd = r.std(ddof=1)
    return float(r.mean() / sd * np.sqrt(12)) if sd > 0 else float('nan')


def summary(equity: pd.Series, bench: pd.Series) -> dict:
    mv, mb = monthly(equity), monthly(bench).reindex(monthly(equity).index)
    years = len(mv) / 12
    path = pd.concat([pd.Series([1.0]), equity.reset_index(drop=True)])
    beta = float(np.cov(mv, mb, ddof=1)[0, 1] / mb.var(ddof=1)) if mb.var(ddof=1) > 0 else float('nan')
    return {'cagr': float(equity.iloc[-1] ** (1 / years) - 1) if years > 0 else float('nan'),
            'vol': float(mv.std(ddof=1) * np.sqrt(12)), 'sharpe': sharpe(mv),
            'maxdd': float((path / path.cummax() - 1).min()), 'beta': beta,
            'alpha_ann': float((mv.mean() - beta * mb.mean()) * 12), 'years': years}


def _stationary_idx(n: int, draws: int, block: float, rng) -> np.ndarray:
    starts = rng.integers(0, n, (draws, n))
    new = rng.random((draws, n)) < 1 / block
    new[:, 0] = True
    idx = np.empty((draws, n), int)
    idx[:, 0] = starts[:, 0]
    for k in range(1, n):
        idx[:, k] = np.where(new[:, k], starts[:, k], (idx[:, k - 1] + 1) % n)
    return idx


def sharpe_diff_test(mv, mb, draws: int = DRAWS, block: float = BLOCK, seed: int = SEED) -> dict:
    """Paired stationary bootstrap of Sharpe(V) - Sharpe(B0); p = (1 + #{diff* <= 0}) / (1 + draws); 90% bounds."""
    mv, mb = np.asarray(mv, float), np.asarray(mb, float)
    idx = _stationary_idx(len(mv), draws, block, np.random.default_rng(seed))

    def sh(x):
        sd = x.std(axis=1, ddof=1)
        return np.divide(x.mean(axis=1), sd, out=np.zeros(len(x)), where=sd > 0) * np.sqrt(12)

    d = sh(mv[idx]) - sh(mb[idx])
    diff = sharpe(mv) - sharpe(mb) if mv.std() > 0 and mb.std() > 0 else 0.0
    return {'diff': float(diff), 'p': float((1 + (d <= 0).sum()) / (1 + draws)),
            'lo': float(np.percentile(d, 5)), 'hi': float(np.percentile(d, 95))}


def holm(pvals: dict, alpha: float = 0.10) -> dict:
    order = sorted(pvals, key=pvals.get)
    out, m, going = {}, len(order), True
    for i, k in enumerate(order):
        going = going and pvals[k] <= alpha / (m - i)
        out[k] = going
    return out
