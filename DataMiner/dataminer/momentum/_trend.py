"""Trend leader (research program step 3 filter): a stock in an established long-term uptrend."""
from __future__ import annotations

from pandas import DataFrame

SLOPE_LAG = 21  # SMA200 must be above its value this many sessions earlier
NEAR_HIGH = 0.75  # close ≥ 75% of the 252-session high
ABOVE_LOW = 1.30  # close ≥ 130% of the 252-session low


def is_trend_leader(bars: DataFrame, t: int) -> bool:
    """Close > SMA50 > SMA200, SMA200 rising over 21 sessions, close near its 52-week high and well above its low.

    False whenever an input is missing (short history, a gap in the window)."""
    if t < SLOPE_LAG:
        return False
    row, earlier = bars.iloc[t], bars['sma200'].iloc[t - SLOPE_LAG]
    close = row['close']
    return bool(close > row['sma50'] > row['sma200'] > earlier
                and close / row['hi252'] >= NEAR_HIGH and close / row['lo252'] >= ABOVE_LOW)
