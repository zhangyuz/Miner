"""Daily swing setups: uptrend RSI(2) pullbacks (scanner and backtest share ``_rules``)."""
from typing import Dict, Iterable, Tuple

from ..models import IndexTickers
from ._backtest import DEFAULT_PERIODS, evaluate, trade_returns
from ._data import load_daily_bars
from ._rules import (LEADER_RANK, MAX_HOLD, RSI_THRESHOLD, STOP_ATR, Trade,
                     add_indicators, relative_strength_rank, simulate_trade)
from ._scan import (INDEX_PROXIES, Position, ScanResult, Setup, scan, to_payload,
                    tracked_positions)


def latest_memberships(index_names: Iterable[str] = ('spx', 'ndx')) -> Dict[str, Tuple[str, ...]]:
    """Ticker -> index names it belongs to, from the latest stored constituent lists."""
    members: Dict[str, Tuple[str, ...]] = {}
    for name in index_names:
        doc = IndexTickers.objects(index_name=name).order_by('-as_of_date').first()
        for ticker in (doc.tickers if doc else []):
            members[ticker] = members.get(ticker, ()) + (name.upper(),)
    return members


__all__ = ['DEFAULT_PERIODS', 'INDEX_PROXIES', 'LEADER_RANK', 'MAX_HOLD', 'RSI_THRESHOLD', 'STOP_ATR',
           'Position', 'ScanResult', 'Setup', 'Trade', 'add_indicators', 'evaluate', 'latest_memberships',
           'load_daily_bars', 'relative_strength_rank', 'scan', 'simulate_trade', 'to_payload', 'tracked_positions', 'trade_returns']
