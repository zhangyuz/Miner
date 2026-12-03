"""SCAN-01 universe and SCAN-02 strength filter, vectorised over (session × ticker) matrices."""

from __future__ import annotations

import pandas as pd
from pandas import DataFrame

from ._config import MomentumConfig
from ._features import add_features, rs_percentile

BAR_COLUMNS = ['open', 'high', 'low', 'close', 'volume', 'raw_close', 'raw_volume']
SCAN_COLUMNS = ['date', 'ticker', 'rs_max', 'adr20', 'close', 'sma20']
SMA_RISE_LAG = 5


def prepare_panel(frame: DataFrame, calendar: pd.DatetimeIndex, cfg: MomentumConfig) -> dict[str, DataFrame]:
    """Per ticker: reindex to the calendar sessions it spans (gaps → NaN rows), add features and hist_ok."""
    panel = {}
    for ticker, g in frame.groupby('ticker'):
        bars = g.set_index('date')[BAR_COLUMNS].sort_index()
        span = calendar[(calendar >= bars.index.min()) & (calendar <= bars.index.max())]
        featured = add_features(bars.reindex(span), cfg)
        present = featured['close'].notna().astype(float)
        featured['hist_ok'] = present.rolling(cfg.min_history).sum().eq(cfg.min_history)
        panel[ticker] = featured
    return panel


def _wide(panel: dict[str, DataFrame], column: str) -> DataFrame:
    return pd.DataFrame({t: f[column] for t, f in panel.items()})


def eligible_mask(panel: dict[str, DataFrame], quote_type: dict[str, str], cfg: MomentumConfig) -> DataFrame:
    """SCAN-01: EQUITY, raw close ≥ $5, ADDV20 ≥ $5M, 127 present sessions ending that day."""
    equities = {t: f for t, f in panel.items() if quote_type.get(t) == 'EQUITY'}
    hist = _wide(equities, 'hist_ok').eq(True)  # NaN (outside a ticker's life) → False
    return hist & (_wide(equities, 'raw_close') >= cfg.min_price) & (_wide(equities, 'addv20') >= cfg.min_addv)


def scan_all(panel: dict[str, DataFrame], quote_type: dict[str, str], cfg: MomentumConfig) -> DataFrame:
    """SCAN-02 candidates for every session: RS (on the eligible set) union ≥ 0.98, ADR, SMA20 trend."""
    elig = eligible_mask(panel, quote_type, cfg)
    names = {t: panel[t] for t in elig.columns}
    rs = {n: rs_percentile(_wide(names, f'r{n}').where(elig), cfg.min_universe) for n in cfg.rs_windows}
    rs_max = pd.concat(rs.values()).groupby(level=0).max().reindex(elig.index)
    close, sma20, adr = _wide(names, 'close'), _wide(names, 'sma20'), _wide(names, 'adr20')
    keep = elig & (rs_max >= cfg.rs_min) & (adr >= cfg.adr_min) & (close >= sma20)
    keep &= sma20 > sma20.shift(SMA_RISE_LAG)
    cells = keep.stack()
    cells = cells[cells].index
    columns = {'rs_max': rs_max, 'adr20': adr, 'close': close, 'sma20': sma20}
    columns |= {f'rs{n}': rs[n] for n in cfg.rs_windows}
    out = pd.DataFrame({k: v.stack().reindex(cells) for k, v in columns.items()}, index=cells)
    out = out.rename_axis(['date', 'ticker']).reset_index()
    ordered = ['date', 'ticker', *[f'rs{n}' for n in cfg.rs_windows], *SCAN_COLUMNS[2:]]
    return out[ordered].sort_values(['date', 'ticker']).reset_index(drop=True)


def scan_day(panel: dict[str, DataFrame], quote_type: dict[str, str], day: pd.Timestamp,
             cfg: MomentumConfig) -> DataFrame:
    """Candidates for one session (same rows as scan_all on that date)."""
    every = scan_all(panel, quote_type, cfg)
    return every[every['date'] == day].reset_index(drop=True)
