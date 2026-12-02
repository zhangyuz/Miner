"""Read daily bars from ``ticker_daily_info`` (read-only, needs an open mongoengine connection)."""
from datetime import date
from typing import Dict, Iterable, Optional

import pandas as pd
from pandas import DataFrame

from ..models import TickerDailyInfo

PRICE_COLUMNS = ['open', 'high', 'low', 'close', 'volume']


def _trade_date_key(day: date) -> str:
    # trade_date is stored as 'YYYY,MM,DD,HH,MM,SS,ffffff'; a prefix compares correctly.
    return day.strftime('%Y,%m,%d')


def load_daily_bars(tickers: Iterable[str], start: Optional[date] = None,
                    end: Optional[date] = None) -> Dict[str, DataFrame]:
    """Daily OHLCV per ticker, indexed by session date, invalid rows dropped."""
    tickers = sorted(set(tickers))
    query: dict = {'ticker': {'$in': tickers}, 'interval': '1d'}
    span = {}
    if start:
        span['$gte'] = _trade_date_key(start)
    if end:
        span['$lte'] = _trade_date_key(end) + ',99'
    if span:
        query['trade_date'] = span
    projection = {'_id': 0, 'ticker': 1, 'trade_date': 1, **{c: 1 for c in PRICE_COLUMNS}}
    docs = list(TickerDailyInfo._get_collection().find(query, projection))
    if not docs:
        return {}
    frame = pd.DataFrame(docs)
    frame['date'] = pd.to_datetime(frame['trade_date'].astype(str).str[:10], format='%Y,%m,%d', errors='coerce')
    for col in PRICE_COLUMNS:
        if col not in frame:
            frame[col] = float('nan')
    prices = frame[['open', 'high', 'low', 'close']].astype(float)
    valid = frame['date'].notna() & (prices > 0).all(axis=1) & (prices['high'] >= prices['low'])
    frame = frame[valid].sort_values(['ticker', 'date'])
    out = {}
    for ticker, group in frame.groupby('ticker', sort=False):
        bars = group.drop_duplicates('date', keep='last').set_index('date')[PRICE_COLUMNS].astype(float)
        bars.index.name = 'date'
        out[ticker] = bars
    return out
