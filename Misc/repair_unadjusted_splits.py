#!/usr/bin/env python3
"""Find tickers whose stored daily history was never adjusted for a split, and optionally refresh them.

Before 2026-12-07 the daily update only appended new bars, so a split left every earlier stored bar off by the split
ratio (e.g. NFLX 10:1 on 2025-11-17 shows a -90% day). Detection reads ticker_daily_info only; --apply re-fetches each
flagged ticker's full history from Yahoo and upserts it date by date (MarketDataShovel.refresh_daily_history; nothing
is deleted; only sessions before today, so an unfinished bar is never stored), recomputes the moving averages from the
new closes, then checks the split again.

    RUNTIME_ENV=PROD MONGO_HOST=127.0.0.1 MONGO_PORT=27017 MONGO_DB=mongogo python Misc/repair_unadjusted_splits.py
    ... --apply
"""
import argparse
import time

import pandas as pd
from yfinance import Ticker as YTicker

from dataminer import Indicators, MarketDataShovel
from dataminer._market_data_shovel import unadjusted_splits
from dataminer.models import TickerDailyInfo
from detonator import make_db_connection


def split_pairs(col) -> dict:
    """ticker -> [(day, k)] of split bars that look unadjusted (the bar before vs the split bar)."""
    flagged = {}
    for d in col.find({'interval': '1d', 'stock_splits': {'$gt': 0}}, {'ticker': 1, 'trade_date': 1, 'close': 1,
                                                                      'stock_splits': 1}):
        prev = col.find_one({'ticker': d['ticker'], 'interval': '1d', 'trade_date': {'$lt': d['trade_date']}},
                            {'trade_date': 1, 'close': 1}, sort=[('trade_date', -1)])
        if prev is None or prev.get('close') is None or d.get('close') is None:
            continue
        frame = pd.DataFrame({'close': [prev['close'], d['close']], 'stock_splits': [0.0, d['stock_splits']]},
                             index=[prev['trade_date'], d['trade_date']])
        for day, k in unadjusted_splits(frame):
            flagged.setdefault(d['ticker'], []).append((day, k))
    return flagged


def main(apply: bool) -> None:
    make_db_connection()
    col = TickerDailyInfo._get_collection()
    print('database:', col.database.name, col.database.client.address)
    flagged = split_pairs(col)
    for t, evs in sorted(flagged.items()):
        print(f'{t:8s}', ', '.join(f'{d[:10].replace(",", "-")} x{k:g}' for d, k in evs))
    print(f'{len(flagged)} tickers with unadjusted splits')
    if not apply:
        return
    shovel = MarketDataShovel.get_instance()
    failed = []
    for t in sorted(flagged):
        before = col.count_documents({'ticker': t, 'interval': '1d'})
        ok = shovel.refresh_daily_history(YTicker(t.replace('.', '-'))) and Indicators().update_indicators_for_tickers([t])
        after = col.count_documents({'ticker': t, 'interval': '1d'})
        still = split_pairs_for(col, t)
        print(f'{t:8s} refresh={ok} docs {before}->{after} still unadjusted: {still or "none"}')
        if not ok or still:
            failed.append(t)
        time.sleep(1.5)
    print('failed or still unadjusted:', failed or 'none')


def split_pairs_for(col, ticker: str) -> list:
    out = []
    for d in col.find({'ticker': ticker, 'interval': '1d', 'stock_splits': {'$gt': 0}}, {'trade_date': 1}):
        bars = list(col.find({'ticker': ticker, 'interval': '1d', 'trade_date': {'$lte': d['trade_date']}},
                             {'trade_date': 1, 'close': 1, 'stock_splits': 1}).sort('trade_date', -1).limit(2))
        if len(bars) == 2:
            frame = pd.DataFrame(bars[::-1]).set_index('trade_date')
            frame['stock_splits'] = frame['stock_splits'].fillna(0).where(frame.index == d['trade_date'], 0.0)
            out += unadjusted_splits(frame)
    return out


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--apply', action='store_true', help='refresh the flagged tickers (default: list only)')
    main(p.parse_args().apply)
