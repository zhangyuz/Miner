from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from pymongo.database import Database

from intel.market_time import new_york
from intel.scoring.price import DAILY_COLLECTION, load_bars, stored_date, suspect_split

WATCHLIST_COLLECTION = 'watchlist'
FAST, SLOW = 10, 20
BARS = 120
WEDGE_SESSIONS = 10
OLDEST_BAR = timedelta(days=7)


@dataclass(frozen=True)
class Signal:
    trade_date: str
    close: float
    ema10: float
    ema20: float
    wedge: str = ''
    wedge_date: str = ''
    watched: bool = False


def _ema(closes: Sequence[float], span: int) -> float:
    value = closes[0]
    for close in closes[1:]:
        value += (close - value) * 2 / (span + 1)
    return value


def _last_wedge(db: Database, symbol: str, first: str) -> dict[str, str]:
    row = db[DAILY_COLLECTION].find_one({'ticker': symbol, 'interval': '1d', 'wedge_status': {'$in': ['pop', 'drop']},
                                         'trade_date': {'$gte': stored_date(first)}}, sort=[('trade_date', -1)])
    return {'wedge': row['wedge_status'], 'wedge_date': row['trade_date'][:10].replace(',', '')} if row else {}


def signals(db: Database, symbols: Collection[str], now: datetime) -> dict[str, Signal]:
    today, out = new_york(now).date(), {}
    watched = {row['_id'] for row in db[WATCHLIST_COLLECTION].find({'_id': {'$in': [*symbols]}})}
    for symbol, bars in load_bars(db, symbols, f'{today:%Y%m%d}', BARS).items():
        if len(bars) < SLOW or bars[-1].date < f'{today - OLDEST_BAR:%Y%m%d}' or suspect_split(bars):
            continue
        closes = [bar.close for bar in bars]
        out[symbol] = Signal(bars[-1].date, closes[-1], _ema(closes, FAST), _ema(closes, SLOW),
                             watched=symbol in watched, **_last_wedge(db, symbol, bars[-WEDGE_SESSIONS:][0].date))
    return out
