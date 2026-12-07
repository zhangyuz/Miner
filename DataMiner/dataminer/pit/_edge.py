"""Inference and the pre-registered verdict for the Kell edge test (docs/superpowers/specs/2026-12-07-kell-pit-edge-design.md).

Rows are trades dated by signal date. Distinct dates are cut into consecutive blocks of `block` dates; blocks are drawn
with replacement (as stage 1's block_bootstrap), so trades on one date, and overlapping trades, move together.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from dataminer.pit._select import BLOCK, DRAWS, SEED
from dataminer.swing._rules import RS_LOOKBACK

MIN_LIFT = 0.05


def _per_session(sessions, dates, x) -> tuple:
    """Per-session sums of x and row counts on the calendar `sessions`; every row date must be a session."""
    cal = pd.DatetimeIndex(sessions)
    pos = cal.get_indexer(pd.DatetimeIndex(dates))
    if (pos < 0).any():
        raise ValueError(f'{int((pos < 0).sum())} rows dated off the session calendar')
    return np.bincount(pos, x, len(cal)), np.bincount(pos, minlength=len(cal)).astype(float)


def _draw_sums(arrays: list, T: int, block: int, draws: int, rng) -> list:
    """Circular moving blocks: ceil(T / block) blocks starting uniformly in [0, T), wrapping past the end, the last
    truncated so a draw has T sessions. Returns, per input array, its sum over each draw's sessions."""
    nb = -(-T // block)
    starts = rng.integers(0, T, (draws, nb))
    lens = np.full(nb, block)
    lens[-1] = T - block * (nb - 1)
    out = []
    for a in arrays:
        p = np.r_[0.0, np.cumsum(np.r_[a, a])]
        out.append((p[starts + lens] - p[starts]).sum(1))
    return out


def _bounds(est: float, boot: np.ndarray, draws: int, redrawn: int) -> dict:
    return {'est': float(est), 'p': float((1 + (boot <= 0).sum()) / (1 + len(boot))),
            'lo': float(np.quantile(boot, 0.05)), 'hi': float(np.quantile(boot, 0.95)),
            'draws': int(len(boot)), 'redrawn': int(redrawn)}


def _resample(arrays: list, ok, stat, T: int, block: int, draws: int, seed: int) -> tuple:
    """Accepted draws in generation order up to `draws`; rejections are counted only before the last accepted one."""
    rng, got, redrawn, have = np.random.default_rng(seed), [], 0, 0
    while have < draws:
        sums = _draw_sums(arrays, T, block, draws, rng)
        good = ok(sums)
        pos = np.flatnonzero(good)
        if len(pos) >= draws - have:
            cut = pos[draws - have - 1] + 1
            good, sums = good[:cut], [z[:cut] for z in sums]
        redrawn += int((~good).sum())
        got.append(stat(sums)[good])
        have += int(good.sum())
        if redrawn > 50 * draws:
            raise RuntimeError('too few trades for the block bootstrap')
    return np.concatenate(got), redrawn


def mean_bootstrap(sessions, dates, x, block: int = BLOCK, draws: int = DRAWS, seed: int = SEED) -> dict:
    """est = mean(x). Moving-block bootstrap over the full session calendar (edge spec: Pre-registered verdict):
    statistic = drawn sessions' sum of x / drawn rows; draws without a row are redrawn and counted. lo / hi = 5th /
    95th percentiles; p = (1 + #{draw <= 0}) / (1 + draws)."""
    x = np.asarray(x, float)
    s, n = _per_session(sessions, dates, x)
    boot, redrawn = _resample([s, n], lambda z: z[1] > 0, lambda z: z[0] / np.where(z[1] > 0, z[1], 1),
                              len(s), block, draws, seed)
    return _bounds(x.mean(), boot, draws, redrawn)


def diff_bootstrap(sessions, dates, x, kept, block: int = BLOCK, draws: int = DRAWS, seed: int = SEED) -> dict:
    """est = mean(x[kept]) - mean(x[~kept]); both arms on the same drawn sessions, each arm's ratio separately;
    draws where either arm has no row are redrawn and counted."""
    x, kept = np.asarray(x, float), np.asarray(kept, bool)
    d = np.asarray(pd.DatetimeIndex(dates))
    s1, n1 = _per_session(sessions, d[kept], x[kept])
    s0, n0 = _per_session(sessions, d[~kept], x[~kept])
    boot, redrawn = _resample([s1, n1, s0, n0], lambda z: (z[1] > 0) & (z[3] > 0),
                              lambda z: z[0] / np.where(z[1] > 0, z[1], 1) - z[2] / np.where(z[3] > 0, z[3], 1),
                              len(s1), block, draws, seed)
    return _bounds(x[kept].mean() - x[~kept].mean(), boot, draws, redrawn)


def verdict(main: dict, recovery: dict, close_stops: dict, data_ok: bool) -> str:
    """Edge spec rev 3, in this order. Failed data checks: inconclusive. main: {40, 60, 90: bootstrap result} of the
    primary replay; recovery (signals' ended trades pay -100%, primary stops) and close_stops are full replays at 40.
    Edge holds: main mean >= 0.05R and LB > 0 at 40, 60, 90, and each stress has mean > 0 and LB > 0.
    No worthwhile edge: main UB < 0.05R at 40. Both or neither: inconclusive."""
    if not data_ok:
        return 'inconclusive'
    holds = (main[40]['est'] >= MIN_LIFT and all(main[L]['lo'] > 0 for L in (40, 60, 90))
             and all(s['est'] > 0 and s['lo'] > 0 for s in (recovery, close_stops)))
    none = main[40]['hi'] < MIN_LIFT
    if holds and not none:
        return 'edge holds'
    if none and not holds:
        return 'no worthwhile edge'
    return 'inconclusive'


def member_rs_rank(closes: pd.DataFrame, member: pd.DataFrame) -> pd.DataFrame:
    """RS rank among each day's members: RS_LOOKBACK-session return on the full price history minus the equal-weight
    members' market return over the same sessions, ranked (average ties, pct) among members with a finite value."""
    member = member.reindex_like(closes).fillna(False).astype(bool)
    daily = closes.pct_change(fill_method=None).where(member)
    market = (1 + daily.mean(axis=1, skipna=True).fillna(0)).cumprod()
    excess = closes.pct_change(RS_LOOKBACK, fill_method=None).sub(market.pct_change(RS_LOOKBACK), axis=0)
    return excess.where(member).rank(axis=1, pct=True)
