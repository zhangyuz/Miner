#!/usr/bin/env python3
"""One-time repair of stored US daily bars: final OHLCV for bars stored on their own evening, and missing averages.

Without --apply it only counts. With --apply it first writes every bar it may change to --backup (concatenated BSON,
gzip), then refreshes the full history of --refresh tickers (splits too small for the settling guard to notice),
settles the last --sessions sessions and fills every missing moving average in that window. Safe to run again: each
step only touches what is still wrong. A second run needs a new --backup name; keep the first file, only it holds the
original bars. To restore: replace_one({'_id': d['_id']}, d) for every d in bson.decode_file_iter(gzip.open(FILE)).
Keep away from the 07:00 and 17:00 ET tasks.

    RUNTIME_ENV=PROD MONGO_HOST=127.0.0.1 MONGO_PORT=27017 MONGO_DB=mongogo \\
        python Misc/repair_daily_bars.py --since 20260803 --refresh SCCO --backup FILE.bson.gz [--apply]
"""
import argparse
import gzip
import logging
import math
from datetime import datetime
from pathlib import Path

import bson
import pytz
from dataminer import MarketDataShovel, SettledBars, TradeCalendarShovel
from dataminer._indicators import _calculate_indicator
from dataminer.models import TickerDailyInfo
from detonator import make_db_connection
from yfinance import Ticker as YTicker

OHLC = ('open', 'high', 'low', 'close')


def absent(value) -> bool:
    return value is None or (isinstance(value, float) and math.isnan(value))


def window(first: str) -> dict:
    return {'interval': '1d', 'trade_date': {'$gte': f'{first[:4]},{first[4:6]},{first[6:]}'}}


def maintained_tickers(db) -> set[str]:
    """Tickers whose averages the evening chain keeps up; for others (^HSI, SPY, ...) a filled average would go stale."""
    return set(db.index_tickers.distinct('tickers', {'index_name': {'$in': ['spx', 'iwd', 'iwf', 'iwm']}}))


def survey(col, first: str) -> dict:
    """Print the state of the window; returns {indicator: maintained tickers with a bar that lacks it}."""
    maintained = maintained_tickers(col.database)
    indicators = MarketDataShovel.INDICATORS
    bars = priceless = outside = 0
    missing = {name: set() for name in indicators}
    for bar in col.find(window(first), dict.fromkeys(('ticker', *OHLC, *indicators), 1)):
        bars += 1
        if any(absent(bar.get(k)) for k in OHLC):
            priceless += 1
            continue
        outside += not bar['low'] * .9999 <= min(bar['open'], bar['close']) <= max(bar['open'], bar['close']) <= bar['high'] * 1.0001
        for name in indicators:
            if bar['ticker'] in maintained and absent(bar.get(name)):
                missing[name].add(bar['ticker'])
    print(f'{bars} bars since {first}: {outside} with open/close outside high/low, {priceless} without prices; '
          f'tickers with missing averages: { {k: len(v) for k, v in missing.items()} }', flush=True)
    return missing


def back_up(col, first: str, refresh: list[str], path: Path) -> None:
    query = {'$or': [window(first), {'ticker': {'$in': refresh}, 'interval': '1d'}]}
    count = 0
    with gzip.open(path, 'xb', compresslevel=3) as out:
        for doc in col.find(query):
            out.write(bson.encode(doc))
            count += 1
    with gzip.open(path, 'rb') as saved:
        assert sum(1 for _ in bson.decode_file_iter(saved)) == count
    print(f'backed up {count} bars to {path} ({path.stat().st_size / 1e6:.0f} MB)', flush=True)


def fill_averages(missing: dict) -> None:
    failed = []
    for name, tickers in missing.items():
        for ticker in sorted(tickers):
            try:
                _calculate_indicator(ticker, indicator=name[:3], period=int(name[3:]))
            except ValueError as error:
                failed.append(f'{ticker} {name}: {error}')
    print(f'averages not computed: {failed or "none"}', flush=True)


def main(first: str, refresh: list[str], backup: Path, apply: bool) -> None:
    make_db_connection()
    col = TickerDailyInfo._get_collection()
    print('database:', col.database.name, col.database.client.address)
    survey(col, first)
    if not apply:
        return
    back_up(col, first, refresh, backup)
    shovel = MarketDataShovel.get_instance()
    for ticker in refresh:
        if not shovel.refresh_daily_history(YTicker(ticker.replace('.', '-'))):
            raise SystemExit(f'{ticker}: refresh failed, nothing settled; run again later')
        print(f'{ticker}: refreshed')
    today = datetime.now(pytz.timezone('America/New_York')).strftime('%Y%m%d')
    days = TradeCalendarShovel.get_instance().us_trade_dates_since(str(int(first) - 1))
    sessions = sum(day < today for day in days)
    settled: SettledBars = shovel.settle_us_daily_bars(sessions=sessions, before=today)
    print(f'settled {sessions} sessions: {settled.corrected} bars corrected, {len(settled.reclosed)} tickers with a '
          f'changed close, not checked: {settled.unresolved}', flush=True)
    fill_averages(survey(col, first))
    left = survey(col, first)
    print('still without an average somewhere in the window:', sorted(set().union(*left.values())))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--since', required=True, help='first session, YYYYmmdd')
    p.add_argument('--refresh', nargs='*', default=[], help='tickers whose full history is re-fetched first')
    p.add_argument('--backup', type=Path, required=True, help='new file; an existing one is never overwritten')
    p.add_argument('--apply', action='store_true')
    a = p.parse_args()
    logging.disable(logging.INFO)
    main(a.since, a.refresh, a.backup, a.apply)
