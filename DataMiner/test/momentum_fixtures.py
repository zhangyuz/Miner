"""Synthetic bars for momentum tests (shared helper, not a test module)."""
import numpy as np
import pandas as pd

START = '2023-01-02'


def make_bars(closes, high_mult=1.03, low_mult=0.99, volume=1e6, raw_close=None, start=START):
    """Daily bars: open = previous close, high/low = close × multipliers, raw_* = adjusted unless given."""
    c = np.asarray(closes, float)
    idx = pd.bdate_range(start, periods=len(c))
    o = np.r_[c[0], c[:-1]]
    frame = pd.DataFrame({'open': o, 'high': np.maximum(o, c) * high_mult, 'low': np.minimum(o, c) * low_mult,
                          'close': c, 'volume': float(volume)}, index=idx)
    frame['raw_close'] = frame['close'] if raw_close is None else raw_close
    frame['raw_volume'] = frame['volume']
    return frame


def trending(n, daily_growth, base=50.0):
    return base * np.exp(daily_growth * np.arange(n))


def to_long(panel_bars: dict) -> pd.DataFrame:
    """dict[ticker -> bars] → long snapshot-like frame with a date column."""
    rows = [b.assign(ticker=t).rename_axis('date').reset_index() for t, b in panel_bars.items()]
    return pd.concat(rows, ignore_index=True)
