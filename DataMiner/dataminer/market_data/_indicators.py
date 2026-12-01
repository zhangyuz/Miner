"""ta-v1 indicators over a full materialized series (vectorized).

Rows whose required inputs are null produce null and do not advance recursive
state: each recursive indicator runs over the non-null subset and is then
re-aligned to the full index.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from ._contracts import IndicatorKind, IndicatorSpec


def compute_indicators(frame: pd.DataFrame, specs: tuple[IndicatorSpec, ...]) -> pd.DataFrame:
    """Return one column per output name, aligned to ``frame.index``."""
    columns: dict[str, pd.Series] = {}
    close = frame["close"].astype("float64")
    for spec in specs:
        if spec.kind is IndicatorKind.SMA:
            # rolling() yields NaN whenever the window holds a NaN, as specified.
            columns[spec.columns[0]] = close.rolling(spec.period, min_periods=spec.period).mean()
        elif spec.kind is IndicatorKind.EMA:
            columns[spec.columns[0]] = ema(close, spec.period)
        elif spec.kind is IndicatorKind.RSI:
            columns[spec.columns[0]] = rsi(close, spec.period)
        elif spec.kind is IndicatorKind.ATR:
            columns[spec.columns[0]] = atr(frame, spec.period)
        else:
            line, signal, histogram = macd(close, spec.fast, spec.slow, spec.signal)
            columns.update(zip(spec.columns, (line, signal, histogram)))
    return pd.DataFrame(columns, index=frame.index)


def ema(values: pd.Series, period: int) -> pd.Series:
    """pandas ``ewm(span=period, adjust=False)``, defined from the first valid value."""
    valid = values.dropna()
    return valid.ewm(span=period, adjust=False).mean().reindex(values.index)


def macd(close: pd.Series, fast: int, slow: int, signal: int) -> tuple[pd.Series, pd.Series, pd.Series]:
    line = ema(close, fast) - ema(close, slow)
    signal_line = ema(line, signal)
    return line, signal_line, line - signal_line


def wilder(values: pd.Series, period: int) -> pd.Series:
    """Seed with the mean of the first ``period`` values, then alpha = 1/period."""
    valid = values.dropna()
    if len(valid) < period:
        return pd.Series(np.nan, index=values.index)
    seeded = valid.iloc[period - 1:].copy()
    seeded.iloc[0] = valid.iloc[:period].mean()
    smoothed = seeded.ewm(alpha=1.0 / period, adjust=False).mean()
    return smoothed.reindex(values.index)


def rsi(close: pd.Series, period: int) -> pd.Series:
    valid = close.dropna()
    change = valid.diff().iloc[1:]
    avg_gain = wilder(change.clip(lower=0.0), period)
    avg_loss = wilder((-change).clip(lower=0.0), period)
    with np.errstate(divide="ignore", invalid="ignore"):
        value = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    value = value.where(avg_loss != 0, np.where(avg_gain > 0, 100.0, 50.0))
    value = value.where(avg_gain.notna() & avg_loss.notna())
    return value.reindex(close.index)


def atr(frame: pd.DataFrame, period: int) -> pd.Series:
    valid = frame[["high", "low", "close"]].dropna()
    previous_close = valid["close"].shift(1)
    true_range = pd.concat([
        valid["high"] - valid["low"],
        (valid["high"] - previous_close).abs(),
        (valid["low"] - previous_close).abs(),
    ], axis=1).max(axis=1)  # first bar: high - low (others are NaN and skipped)
    return wilder(true_range, period).reindex(frame.index)
