"""SETUP-01/02/03: consolidation (base) detection, score and the daily watchlist (PRD §05).

Indices are positional within one ticker's calendar-aligned feature frame; B = [p+1, t], b = t - p.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import numpy as np
import pandas as pd
from pandas import DataFrame

from ._config import MomentumConfig

HIGH_LOOKBACK = 4      # H_p must be the high of [p-4, p]
Q_MAX_BACK = 62        # q ∈ [max(t-62, p-30), p-1]
Q_MAX_BEFORE_P = 30
TR_EDGE = 5            # contraction compares the first and last 5 bars of B
MA_DAYS, MA_MIN_DAYS = 5, 3
WATCH_COLUMNS = ['ticker', 'score', 'b', 'p', 'q', 'pivot', 'close_t', 'adr20', 'rs_max', 'setup_id']


@dataclass(frozen=True)
class Window:
    """Measurements of one candidate base ending at t (positions, not dates)."""
    b: int
    p: int
    q: int
    h_p: float
    l_q: float
    impulse: float
    pullback: float
    contraction: float
    higher_lows: bool
    ma_support_days: int
    pivot: float
    close_t: float
    adr20: float


@dataclass(frozen=True)
class Setup:
    """The chosen base for one ticker on session t; P, ADR and RS are frozen here (SETUP-03)."""
    ticker: str
    t: pd.Timestamp
    b: int
    p: pd.Timestamp
    q: pd.Timestamp
    h_p: float
    l_q: float
    impulse: float
    pullback: float
    contraction: float
    pivot: float
    close_t: float
    adr20: float
    rs_max: float
    score: float
    setup_id: str
    atr14: float  # for the portfolio gap-stress term
    adv20: float  # mean raw shares over 20 sessions, for the 0.001 × ADV20 cap


def setup_id(ticker: str, p_date, q_date, price_basis_version: int) -> str:
    key = f'{ticker}|{p_date:%Y-%m-%d}|{q_date:%Y-%m-%d}|{price_basis_version}'
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _last_argmin(values: np.ndarray) -> int:
    return len(values) - 1 - int(np.argmin(values[::-1]))


def _contraction(tr: np.ndarray) -> float:
    first = tr[:TR_EDGE].mean()
    return tr[-TR_EDGE:].mean() / first if first > 0 else np.inf


def _ma_support_days(bars: DataFrame, t: int, cfg: MomentumConfig) -> int:
    tail = bars.iloc[t - MA_DAYS + 1:t + 1]
    ma = np.maximum(tail['sma10'], tail['sma20'])
    return int(((tail['low'] <= cfg.ma_touch * ma) & (tail['close'] >= cfg.ma_hold * ma)).sum())


def measure_window(bars: DataFrame, t: int, b: int, cfg: MomentumConfig = MomentumConfig()) -> Window | str:
    """Measure the base of length b ending at t, or 'no_window' when p/q cannot be placed on complete data."""
    p = t - b
    lo, hi = max(t - Q_MAX_BACK, p - Q_MAX_BEFORE_P, 0), p - 1
    if p - HIGH_LOOKBACK < 0 or lo > hi:
        return 'no_window'
    h, l, c = (bars[k].to_numpy(float) for k in ('high', 'low', 'close'))
    span = slice(lo, t + 1)  # a NaN in [p-4, lo) fails the H_p check below
    if np.isnan(h[span]).any() or np.isnan(l[span]).any() or np.isnan(c[span]).any():
        return 'no_window'
    if h[p - HIGH_LOOKBACK:p + 1].max() != h[p]:
        return 'no_window'
    q = lo + _last_argmin(l[lo:hi + 1])
    base_lows, half = l[p + 1:t + 1], b // 2  # odd b: midpoint goes to the second half
    return Window(b=b, p=p, q=q, h_p=h[p], l_q=l[q], impulse=h[p] / l[q] - 1,
                  pullback=1 - base_lows.min() / h[p],
                  contraction=_contraction(bars['tr'].to_numpy(float)[p + 1:t + 1]),
                  higher_lows=bool(base_lows[half:].min() > base_lows[:half].min()),
                  ma_support_days=_ma_support_days(bars, t, cfg), pivot=h[p + 1:t + 1].max(), close_t=c[t],
                  adr20=float(bars['adr20'].iloc[t]))


def _pivot_ok(w: Window, cfg: MomentumConfig) -> bool:
    near_high = w.pivot >= cfg.pivot_min_of_high * w.h_p
    return near_high and w.pivot >= w.close_t and (w.pivot - w.close_t) / w.close_t <= w.adr20


GATES = (  # SETUP-01 hard gates in PRD order: (reason, passes)
    ('impulse', lambda w, cfg: w.impulse >= cfg.impulse_min),
    ('impulse_days', lambda w, cfg: w.p - w.q >= cfg.impulse_min_days),
    ('pullback', lambda w, cfg: w.pullback <= cfg.max_pullback),
    ('contraction', lambda w, cfg: w.contraction <= cfg.max_contraction),
    ('higher_lows', lambda w, cfg: w.higher_lows),
    ('ma_support', lambda w, cfg: w.ma_support_days >= MA_MIN_DAYS),
    ('pivot', _pivot_ok),
    ('early_break', lambda w, cfg: w.pivot <= cfg.max_early_break * w.h_p),
)


def failed_gate(w: Window, cfg: MomentumConfig) -> str | None:
    """First hard gate the window fails; None when it passes all of them."""
    return next((reason for reason, passes in GATES if not passes(w, cfg)), None)


def pick_best(scored: list[tuple[float, Window]]) -> tuple[float, Window] | None:
    """Highest score; ties go to the shorter b (equivalently the more recent p)."""
    return max(scored, key=lambda sw: (sw[0], -sw[1].b), default=None)


def _clip(x: float) -> float:
    return min(1.0, max(0.0, x))


def score(w: Window, rs_max: float) -> float:
    """SETUP-02 score, 0-100; ranking only, never a gate."""
    return (30 * rs_max + 20 * _clip((w.impulse - 0.3) / 0.7) + 20 * _clip(1 - w.pullback / 0.25)
            + 20 * _clip(1 - w.contraction) + 10 * _clip(1 - (w.pivot - w.close_t) / (w.close_t * w.adr20)))


def detect_setup(bars: DataFrame, t: int, rs_max: float, cfg: MomentumConfig,
                 ticker: str) -> tuple[Setup | None, list[str]]:
    """Best-scoring base over b = base_min..base_max (ties: shorter b); else the sorted rejection reasons."""
    scored, reasons = [], set()
    for b in range(cfg.base_min, cfg.base_max + 1):
        w = measure_window(bars, t, b, cfg)
        reason = w if isinstance(w, str) else failed_gate(w, cfg)
        if reason:
            reasons.add(reason)
        else:
            scored.append((score(w, rs_max), w))
    best = pick_best(scored)
    if best is None:
        return None, sorted(reasons)
    s, w = best
    dates = bars.index
    return Setup(ticker=ticker, t=dates[t], b=w.b, p=dates[w.p], q=dates[w.q], h_p=w.h_p, l_q=w.l_q,
                 impulse=w.impulse, pullback=w.pullback, contraction=w.contraction, pivot=w.pivot,
                 close_t=w.close_t, adr20=w.adr20, rs_max=rs_max, score=s,
                 setup_id=setup_id(ticker, dates[w.p], dates[w.q], cfg.price_basis_version),
                 atr14=float(bars['atr14'].iloc[t]), adv20=float(bars['adv20'].iloc[t])), []


def build_watchlist(candidates: DataFrame, setups: list[Setup], cfg: MomentumConfig,
                    reasons: dict[str, list[str]]) -> tuple[DataFrame, DataFrame]:
    """Top watchlist_max setups (score desc, shorter b, more recent p, ticker); every other candidate rejected."""
    ranked = sorted(setups, key=lambda s: (-s.score, s.b, -s.p.value, s.ticker))
    kept, cut = ranked[:cfg.watchlist_max], ranked[cfg.watchlist_max:]
    watch = pd.DataFrame([{k: getattr(s, k) for k in WATCH_COLUMNS} for s in kept], columns=WATCH_COLUMNS)
    chosen = {s.ticker for s in setups}
    rows = [{'ticker': s.ticker, 'reason': 'truncated'} for s in cut]
    rows += [{'ticker': t, 'reason': ','.join(reasons.get(t) or ['no_setup'])}
             for t in candidates['ticker'] if t not in chosen]
    return watch, pd.DataFrame(rows, columns=['ticker', 'reason'])
