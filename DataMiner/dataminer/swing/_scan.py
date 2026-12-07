"""Daily scan: today's pullback setups and the status of trades opened from earlier ones."""
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Dict, List, Mapping, Optional

import pandas as pd
from pandas import DataFrame

from ._kell import (KellPosition, KellSetup, is_watch_only, kell_frame, kell_positions, kell_setup_today,
                    market_uptrend)

MARKET_INDEX = '^SPX'
from ._rules import (MAX_HOLD, STOP_ATR, add_indicators, rs_tier,
                     relative_strength_rank, simulate_trade)

# Index series and the ETF used to trade them.
INDEX_PROXIES = {'^SPX': 'SPY', '^NDX': 'QQQ', '^RUT': 'IWM'}


@dataclass(frozen=True)
class Setup:
    ticker: str
    indexes: tuple
    signal_date: date
    close: float
    rsi2: float
    ema5: float
    ema200: float
    atr: float
    stop: float              # STOP_ATR below today's close, a reference for the next open
    rs_rank: Optional[float]
    tier: int                # RS tier: 2 = top 10%, 1 = top 20%, 0 = neither
    holding: bool            # an earlier signal on this ticker is still open


@dataclass(frozen=True)
class Position:
    ticker: str
    indexes: tuple
    signal_date: date
    entry_date: date
    entry: float
    sessions: int            # sessions since entry, counting the entry session as 1
    last_close: float
    pnl_pct: float
    ema5: float
    stop: float
    action: str              # 'hold', 'sell_ema5', 'sell_time'
    stop_breached: bool
    list_rank: Optional[int] = None  # place in that day's setup list by RS rank (1 = strongest)
    tier: int = 0                    # RS tier on the signal day


@dataclass
class ScanResult:
    as_of: date
    setups: List[Setup] = field(default_factory=list)
    positions: List[Position] = field(default_factory=list)
    index_setups: List[Setup] = field(default_factory=list)
    index_positions: List[Position] = field(default_factory=list)
    kell_setups: List[KellSetup] = field(default_factory=list)
    kell_positions: List[KellPosition] = field(default_factory=list)
    kell_market: str = 'unavailable'  # 'up' / 'down': ^SPX vs its 200-day SMA on as_of
    stale: List[str] = field(default_factory=list)  # tickers whose last bar is older than as_of
    scanned: int = 0  # stock tickers expected: members plus any with data

    def stale_stock_share(self) -> float:
        stocks = [t for t in self.stale if not t.startswith('^')]
        return len(stocks) / self.scanned if self.scanned else 1.0

    def watch_tickers(self) -> List[str]:
        """Tickers with a new setup or an open trade."""
        return sorted({s.ticker for s in self.setups} | {p.ticker for p in self.positions})


def _positions(ticker: str, indexes: tuple, bars: DataFrame) -> List[Position]:
    """Open trades, or trades that must be closed at today's close (last row)."""
    last = len(bars) - 1
    out, busy_until = [], -1
    first = max(0, last - MAX_HOLD - 1)
    for i in [k for k in range(first, last) if bars['setup'].iat[k]]:
        if i < busy_until:
            continue  # signal while a trade from an earlier one was still open
        trade = simulate_trade(bars, i)
        if trade is None:
            continue
        if trade.exit_index is not None and trade.exit_index < last:
            busy_until = trade.exit_index
            continue  # closed before today
        busy_until = last + 1
        action = {'open': 'hold', 'ema5': 'sell_ema5', 'time': 'sell_time'}[trade.reason]
        close = float(bars['close'].iat[last])
        out.append(Position(
            ticker=ticker, indexes=indexes, signal_date=bars.index[i].date(),
            entry_date=bars.index[i + 1].date(), entry=trade.entry, sessions=last - i,
            last_close=close, pnl_pct=100 * (close / trade.entry - 1), ema5=float(bars['ema5'].iat[last]),
            stop=trade.stop, action=action,
            stop_breached=bool((bars['low'].iloc[i + 1:last + 1] <= trade.stop).any())))
    return out


def _setup(ticker: str, indexes: tuple, bars: DataFrame, rs_rank: Optional[float], holding: bool) -> Setup:
    row = bars.iloc[-1]
    return Setup(ticker=ticker, indexes=indexes, signal_date=bars.index[-1].date(), close=float(row.close),
                 rsi2=float(row.rsi2), ema5=float(row.ema5), ema200=float(row.ema200), atr=float(row.atr),
                 stop=float(row.close - STOP_ATR * row.atr), rs_rank=rs_rank,
                 tier=rs_tier(rs_rank), holding=holding)


def scan(stocks: Mapping[str, DataFrame], memberships: Mapping[str, tuple],
         indexes: Optional[Mapping[str, DataFrame]] = None, as_of: Optional[date] = None) -> ScanResult:
    """Scan daily bars (index: session date, columns open/high/low/close[/volume]).

    ``as_of`` is the session the scan is for; tickers whose last bar is older are listed
    in ``stale`` and skipped. Defaults to the latest date present.
    """
    frames = {t: b.sort_index() for t, b in stocks.items() if not b.empty}
    as_of = as_of or max(b.index[-1] for b in frames.values()).date()
    # members with no bars at all count as stale, so a sync that skipped them is caught
    expected = set(frames) | {t for t in memberships if not t.startswith('^')}
    result = ScanResult(as_of=as_of, scanned=len(expected))
    result.stale += sorted(expected - set(frames))

    closes = pd.DataFrame({t: b['close'] for t, b in frames.items()}).sort_index()
    ranks = relative_strength_rank(closes)
    market_ok = _market_state(result, (indexes or {}).get(MARKET_INDEX))
    index_bars = (indexes or {}).get(MARKET_INDEX)
    # history is kept when today's bar is missing, so open Wedge Pop trades still rebuild
    market_close = None if index_bars is None or index_bars.empty else index_bars['close'].sort_index()
    recent: Dict[date, list] = {}  # signal date -> [(rs rank, ticker)] over the tracking window
    for ticker, raw in frames.items():
        if raw.index[-1].date() != as_of:
            result.stale.append(ticker)
            continue
        bars = add_indicators(raw)
        member = memberships.get(ticker, ())
        positions = _positions(ticker, member, bars)
        result.positions += positions
        window = bars.iloc[-(MAX_HOLD + 2):]
        for ts in window.index[window['setup'].to_numpy()]:
            rank = ranks[ticker].get(ts, float('nan'))
            recent.setdefault(ts.date(), []).append((-1.0 if pd.isna(rank) else float(rank), ticker))
        if bars['setup'].iat[-1]:
            rank = ranks[ticker].iat[-1] if ticker in ranks else None
            rank = None if pd.isna(rank) else float(rank)
            result.setups.append(_setup(ticker, member, bars, rank,
                                        holding=any(p.action == 'hold' for p in positions)))
        if 'volume' in raw:
            _scan_kell(result, ticker, member, raw, ranks[ticker] if ticker in ranks else None, market_ok,
                       market_close)

    places = {(day, t): (k + 1, rank) for day, items in recent.items()
              for k, (rank, t) in enumerate(sorted(items, reverse=True))}
    result.positions = [replace(p, list_rank=places[key][0], tier=rs_tier(places[key][1]))
                        if (key := (p.signal_date, p.ticker)) in places else p
                        for p in result.positions]

    for name, raw in (indexes or {}).items():
        raw = raw.sort_index()
        if raw.empty or raw.index[-1].date() != as_of:
            result.stale.append(name)
            continue
        bars = add_indicators(raw)
        positions = _positions(name, (INDEX_PROXIES.get(name, ''),), bars)
        result.index_positions += positions
        if bars['setup'].iat[-1]:
            result.index_setups.append(_setup(name, (INDEX_PROXIES.get(name, ''),), bars, None,
                                              any(p.action == 'hold' for p in positions)))

    result.setups.sort(key=lambda s: (-(s.rs_rank if s.rs_rank is not None else -1), s.ticker))
    # by stage, RS-line high first, then volume: both did better in every test set
    result.kell_setups.sort(key=lambda s: (s.stage != 'wedge_pop', not s.rs_line_high, -s.rvol, s.ticker))
    result.kell_positions.sort(key=lambda p: (p.action == 'hold', p.ticker))
    result.positions.sort(key=lambda p: (p.action == 'hold', p.ticker))
    return result


def _market_state(result: ScanResult, index_bars: Optional[DataFrame]) -> pd.Series:
    """^SPX uptrend flags by date. Missing or stale index data blocks new Kell setups.

    Stale index data keeps its history, so open Kell trades are still rebuilt and their
    exits reported; ``as_of`` has no flag, which fails the filter for today's setups only.
    """
    if index_bars is None or index_bars.empty:
        result.kell_market = 'unavailable'
        return pd.Series(dtype=bool)
    flags = market_uptrend(index_bars.sort_index()['close'])
    if flags.index.max().date() != result.as_of:
        result.kell_market = 'unavailable'
        return flags[flags.index.date < result.as_of]
    result.kell_market = 'up' if bool(flags.iat[-1]) else 'down'
    return flags


def _scan_kell(result: ScanResult, ticker: str, member: tuple, raw: DataFrame,
               ranks: Optional[pd.Series], market_ok: pd.Series, market_close: Optional[pd.Series]) -> None:
    frame = kell_frame(raw, market_ok=market_ok, rs_rank=ranks if ranks is not None else pd.Series(dtype=float),
                       market_close=market_close if market_close is not None else pd.Series(dtype=float))
    positions = kell_positions(ticker, member, frame)
    result.kell_positions += positions
    rank = frame['rs'].iat[-1]
    at_high = bool(frame['rs_line_high'].iat[-1])
    setup = kell_setup_today(ticker, member, frame, None if pd.isna(rank) else float(rank),
                             holding=any(p.action == 'hold' for p in positions), rs_line_at_high=at_high)
    if setup:
        result.kell_setups.append(setup)


def shown_setups(result: ScanResult, top_n: int) -> List[Setup]:
    """Every tiered setup, topped up with the next strongest ones to ``top_n``."""
    tiered = sum(s.tier > 0 for s in result.setups)
    return result.setups[:max(top_n, tiered)]


def tracked_positions(result: ScanResult, top_n: int) -> List[Position]:
    """Positions from setups that were tiered or in the top ``top_n`` of their day."""
    return [p for p in result.positions
            if p.tier > 0 or (p.list_rank is not None and p.list_rank <= top_n)]


def to_payload(result: ScanResult, top_n: int) -> Dict:
    """JSON-friendly summary of what was emailed (stored in Redis for other alerts)."""
    return {'as_of': result.as_of.isoformat(),
            'setups': [s.ticker for s in shown_setups(result, top_n)],
            'kell': sorted({s.ticker for s in result.kell_setups if not is_watch_only(s.stage, s.signal_date)}
                           | {p.ticker for p in result.kell_positions if p.action == 'hold'}),
            'holding': sorted({p.ticker for p in tracked_positions(result, top_n) if p.action == 'hold'})}
