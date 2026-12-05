"""Sample segments, month-block bootstrap, control signals and the phase-A veto (spec §6.6)."""

from __future__ import annotations

import numpy as np
import pandas as pd
from pandas import DataFrame

from ._config import MomentumConfig
from ._prices import round_down_tick
from ._setup import Setup, setup_id
from ._sim import Trade, mark_at, simulate_from_entry

SAMPLE_START, SAMPLE_END = pd.Timestamp('2010-01-01'), pd.Timestamp('2026-11-30')
SPLITS = (0.6, 0.8)
MIN_TRADES, MIN_MONTHS = 300, 24
RS_BAND = 0.10
SEGMENT_COLUMNS = ['segment', 'ticker', 'entry_date', 'r_net', 'open_at_end', 'month']
MATCH_COLUMNS = ['ticker', 'entry_date', 'r_net', 'matched_to']


def segments(sessions: pd.DatetimeIndex, embargo: int = 126,
             start: pd.Timestamp = SAMPLE_START) -> dict[str, tuple[pd.Timestamp, pd.Timestamp]]:
    """60/20/20 split of the start..2026-11 sessions; `embargo` sessions dropped before validation and final."""
    s = sessions[(sessions >= start) & (sessions <= SAMPLE_END)]
    a, b = int(len(s) * SPLITS[0]), int(len(s) * SPLITS[1])
    if b + embargo >= len(s):
        raise ValueError(f'{len(s)} sessions are too few for a {embargo}-session embargo before each segment')
    return {'train': (s[0], s[a - 1]), 'validation': (s[a + embargo], s[b - 1]), 'final': (s[b + embargo], s[-1])}


def assign_segment(trades: list[Trade], segs: dict) -> DataFrame:
    """One row per trade whose entry lies in a segment, marked at that segment's last close if still open."""
    rows = []
    for trade in trades:
        for name, (lo, hi) in segs.items():
            if lo <= trade.entry_date <= hi:
                seen = mark_at(trade, hi)
                rows.append((name, trade.ticker, trade.entry_date, seen.r_net, seen.open_at_end,
                             trade.entry_date.to_period('M')))
    return pd.DataFrame(rows, columns=SEGMENT_COLUMNS)


def _month_totals(r: DataFrame, months) -> tuple[np.ndarray, np.ndarray]:
    grouped = r.groupby('month')['r_net'].agg(['sum', 'count']).reindex(months, fill_value=0)
    return grouped['sum'].to_numpy(float), grouped['count'].to_numpy(float)


def _draws(n_months: int, n_boot: int, seed: int) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, n_months, size=(n_boot, n_months))


def _interval(values: np.ndarray) -> tuple[float, float]:
    lo, hi = np.nanpercentile(values, [2.5, 97.5])
    return float(lo), float(hi)


NAN_STATS = {'mean': float('nan'), 'lo95': float('nan'), 'hi95': float('nan')}


def block_bootstrap(r: DataFrame, n_boot: int = 10_000, seed: int = 0, months=None) -> dict:
    """Mean net R with a percentile 95% interval from resampling whole calendar months: the months with trades,
    or every month in `months` (zero-trade months included)."""
    if r.empty:
        return NAN_STATS | {'months': 0 if months is None else len(months), 'trades': 0}
    months = sorted(r['month'].unique()) if months is None else list(months)
    sums, counts = _month_totals(r, months)
    idx = _draws(len(months), n_boot, seed)
    with np.errstate(invalid='ignore', divide='ignore'):
        lo, hi = _interval(sums[idx].sum(axis=1) / counts[idx].sum(axis=1))
    return {'mean': float(r['r_net'].mean()), 'lo95': lo, 'hi95': hi, 'months': len(months), 'trades': len(r)}


def _boot_diffs(main: DataFrame, control: DataFrame, months, n_boot: int, seed: int) -> np.ndarray:
    """Per resample of whole months: main's mean R minus control's (NaN where an arm has no trades)."""
    m_sum, m_cnt = _month_totals(main, months)
    c_sum, c_cnt = _month_totals(control, months)
    idx = _draws(len(months), n_boot, seed)
    with np.errstate(invalid='ignore', divide='ignore'):
        return m_sum[idx].sum(axis=1) / m_cnt[idx].sum(axis=1) - c_sum[idx].sum(axis=1) / c_cnt[idx].sum(axis=1)


def paired_diff(main: DataFrame, control: DataFrame, n_boot: int = 10_000, seed: int = 0) -> dict:
    """Mean R difference (main − control) over the same resampled months, with its percentile interval."""
    months = sorted(set(main['month']) | set(control['month']))
    if main.empty or control.empty:
        return NAN_STATS | {'months': len(months)}
    lo, hi = _interval(_boot_diffs(main, control, months, n_boot, seed))
    return {'mean': float(main['r_net'].mean() - control['r_net'].mean()), 'lo95': lo, 'hi95': hi,
            'months': len(months)}


def paired_test(main: DataFrame, control: DataFrame, months, n_boot: int = 10_000, seed: int = 0) -> dict:
    """paired_diff over an explicit month list (zero-trade months included), plus the one-sided bootstrap
    p-value: the share of resamples in which main does not beat control."""
    if main.empty or control.empty:
        return NAN_STATS | {'months': len(months), 'p': float('nan')}
    diffs = _boot_diffs(main, control, months, n_boot, seed)
    lo, hi = _interval(diffs)
    return {'mean': float(main['r_net'].mean() - control['r_net'].mean()), 'lo95': lo, 'hi95': hi,
            'months': len(months), 'p': float(np.mean(diffs[~np.isnan(diffs)] <= 0))}


def paired_month_test(main: DataFrame, control: DataFrame, months, n_boot: int = 10_000, seed: int = 0) -> dict:
    """R per month, main − control: per-month sums of net R (a month without trades is 0), averaged over
    `months`; percentile interval and one-sided p (share of resamples ≤ 0) from resampling whole months.
    Unlike R per trade it stays defined, and honest, when a gate removes trades."""
    diffs = _month_totals(main, months)[0] - _month_totals(control, months)[0]
    boot = diffs[_draws(len(months), n_boot, seed)].mean(axis=1)
    lo, hi = _interval(boot)
    return {'month_mean': float(diffs.mean()), 'month_lo95': lo, 'month_hi95': hi,
            'month_p': float(np.mean(boot <= 0))}


def donchian_signals(panel: dict[str, DataFrame], n: int) -> dict[str, list[int]]:
    """Positions where the close is above the high of the n sessions before it."""
    out = {}
    for ticker, bars in panel.items():
        prior_high = bars['high'].shift(1).rolling(n).max()
        hits = np.flatnonzero((bars['close'] > prior_high).to_numpy())
        if len(hits):
            out[ticker] = hits.tolist()
    return out


def rs_trend_signals(panel: dict[str, DataFrame], scans: DataFrame) -> dict[str, list[int]]:
    """SCAN candidates without the SETUP gates: positions of each ticker's scan dates."""
    out = {}
    for ticker, rows in scans.groupby('ticker'):
        out[ticker] = sorted(panel[ticker].index.get_indexer(rows['date']).tolist())
    return out


def control_setup(bars: DataFrame, t: int, ticker: str, window: int, cfg: MomentumConfig) -> Setup:
    """A Setup whose pivot is the high of the `window` sessions ending at t, for control signals."""
    day = bars.index[t]
    nan = float('nan')
    return Setup(ticker=ticker, t=day, b=window, p=day, q=day, h_p=nan, l_q=nan, impulse=nan, pullback=nan,
                 contraction=nan, pivot=float(bars['high'].iloc[t - window + 1:t + 1].max()),
                 close_t=float(bars['close'].iloc[t]), adr20=float(bars['adr20'].iloc[t]), rs_max=nan, score=0.0,
                 setup_id=setup_id(ticker, day, day, cfg.price_basis_version),
                 atr14=float(bars['atr14'].iloc[t]), adv20=float(bars['adv20'].iloc[t]))


def _best_match(day_rows: DataFrame, main_row: pd.Series, taken: set[str]) -> pd.Series | None:
    pool = day_rows[~day_rows['ticker'].isin(taken)]
    pool = pool.assign(gap=(pool['rs_max'] - main_row['rs_max']).abs())
    pool = pool[pool['gap'] <= RS_BAND].sort_values(['gap', 'ticker'])
    return None if pool.empty else pool.iloc[0]


def _matched_trade(trade: Trade, match: pd.Series, main_row: pd.Series, panel, cfg) -> Trade | None:
    bars = panel[match['ticker']]
    t = bars.index.get_loc(trade.signal_date)
    if t + 1 >= len(bars) or np.isnan(bars['open'].iloc[t + 1]):
        return None
    k = bars['raw_close'].iloc[t] / bars['close'].iloc[t]
    entry = round_down_tick(bars['open'].iloc[t + 1] * k)
    units = (trade.entry_price - trade.stop0) / (trade.entry_price * main_row['adr20'])
    stop = round_down_tick(entry * (1 - units * match['adr20']))
    return simulate_from_entry(bars, t, entry, stop, cfg, ticker=match['ticker'],
                               setup_id=f'matched:{trade.setup_id}')


def matched_controls(trades: list[Trade], panel: dict[str, DataFrame], scans: DataFrame,
                     cfg: MomentumConfig) -> DataFrame:
    """Descriptive only: per main trade, the same-day scan name without a trade and closest RS (±0.10),
    entered at the next open with the same stop distance in ADR units and the same exits."""
    traded = {(t.signal_date, t.ticker) for t in trades}
    rows = []
    for trade in trades:
        day_rows = scans[scans['date'] == trade.signal_date]
        main_rows = day_rows[day_rows['ticker'] == trade.ticker]
        if main_rows.empty:
            continue
        taken = {tk for d, tk in traded if d == trade.signal_date}
        match = _best_match(day_rows, main_rows.iloc[0], taken)
        matched = None if match is None else _matched_trade(trade, match, main_rows.iloc[0], panel, cfg)
        if matched is not None:
            rows.append((matched.ticker, matched.entry_date, matched.r_net, trade.ticker))
    return pd.DataFrame(rows, columns=MATCH_COLUMNS)


VETO_RULES = (  # (code, passes(final, final_2x, vs_donchian, vs_rs_trend)); NaN fails every comparison
    ('few_trades', lambda f, f2, d, r: f['trades'] >= MIN_TRADES and f['months'] >= MIN_MONTHS),
    ('negative_ci', lambda f, f2, d, r: f['hi95'] > 0),
    ('nonpositive_mean', lambda f, f2, d, r: f['mean'] > 0),
    ('cost_2x', lambda f, f2, d, r: f2['mean'] > 0),
    ('no_gain_vs_donchian', lambda f, f2, d, r: d['mean'] > 0),
    ('no_gain_vs_rs_trend', lambda f, f2, d, r: r['mean'] > 0),
)


def veto(final: dict, final_2x: dict, vs_donchian: dict, vs_rs_trend: dict) -> list[str]:
    """Phase-A veto codes on the final segment (spec §6.6); empty means not vetoed."""
    return [code for code, passes in VETO_RULES if not passes(final, final_2x, vs_donchian, vs_rs_trend)]
