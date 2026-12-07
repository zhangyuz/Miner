"""Oliver Kell price-cycle stages that held up out of sample: Wedge Pop and EMA Crossback.

Definitions (daily bars, everything known at the close of signal bar ``i``):

Uptrend context: close > SMA200 and SMA50 > SMA200.

Wedge Pop
  wedge  : at least 3 of the previous 5 closes below EMA10, and the least-squares slope of the
           previous 10 highs <= 0 (price drifting down/sideways into the EMAs);
  pop    : close above EMA10 and EMA20 after the previous close was below either, close in the
           upper half of the day's range, and volume >= 2x the prior 50-session average;
  stop   : the pop day's low.

EMA Crossback
  advance: within the previous 15 sessions the close was >= 2 ATR above EMA10, EMA10 > EMA20 >
           SMA50, SMA50 above its value 20 sessions ago, close > SMA200;
  touch  : today's low reaches EMA10 for the first time since the last >= 2 ATR extension bar
           (every low from that bar through yesterday stayed above EMA10) and the close holds
           above EMA20;
  stop   : min(low, EMA20) - 0.25 ATR.

Filters (validated on S&P 500 + NDX 2000-14, hold-out 2015-26 and unseen Russell 2000 names):
  market : both stages only while ^SPX closes above its 200-day SMA (no edge below it);
  RS     : EMA Crossback only for the top 20% by relative strength (no edge for the rest).

  RS line: Wedge Pop only while the RS line (close / ^SPX) is at a 50-session high. Kell favours
           leaders making new highs while the index lags; in the frozen-rule validation the other
           pops had no edge outside S&P 500 + NDX (Russell 2000 0.00%, fresh names -0.30%).

Trade: buy at the next open (skip when it opens within 0.25 ATR of the stop); the stop is hit
intraday; after a close below EMA20, or at the close of the MAX_HOLD-th session, sell at the next
open (the email arrives after the close, so the next open is the first executable price). One
trade per ticker at a time: signals while a trade is open are ignored, in the backtest as in the
daily tracking.

Base n Break, Exhaustion Extension and a pre-pop ATR-contraction filter were tested and did not
beat the baseline out of sample (docs/plans/2026-12-01-kell-stages.md).
"""
from dataclasses import dataclass
from datetime import date
from typing import Optional, Tuple

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view
from pandas import DataFrame

from ._rules import _wilder

MAX_HOLD = 30
MIN_HISTORY = 250
POP_RVOL = 2.0
MIN_RISK_ATR = 0.25
MARKET_SMA = 200
CROSSBACK_MIN_RS = 0.8
RS_LINE_WINDOW = 50
STAGES = ('wedge_pop', 'ema_crossback')
# Watch-only from this signal date: listed for review, not tracked as a trade. Wedge pops showed no edge on
# survivorship-free S&P 500 data (2019-2025: -0.10R lift, n=80; docs/plans/2026-12-01-kell-stages.md).
WATCH_ONLY_FROM = {'wedge_pop': date(2026, 12, 7)}


def is_watch_only(stage: str, signal_date: date) -> bool:
    start = WATCH_ONLY_FROM.get(stage)
    return start is not None and signal_date >= start


def resolve_stages(days, wedge_pop: np.ndarray, crossback: np.ndarray) -> tuple:
    """One bar, one trade: a tradable wedge pop takes the bar from a crossback. A watch-only wedge pop does not,
    so the crossback is still tracked with its own stop. Returns (crossback flags, bars that use the wedge stop)."""
    watch = np.array([is_watch_only('wedge_pop', d.date()) for d in pd.DatetimeIndex(days)], dtype=bool)
    crossback = crossback & ~(wedge_pop & ~watch)
    return crossback, wedge_pop & ~crossback


_SLOPE_X = np.arange(10) - 4.5


def _rolling_slope(series: pd.Series, window: int = 10) -> pd.Series:
    values = series.to_numpy(dtype=float)
    out = np.full(len(values), np.nan)
    if len(values) >= window:
        out[window - 1:] = sliding_window_view(values, window) @ _SLOPE_X / (_SLOPE_X @ _SLOPE_X)
    return pd.Series(out, index=series.index)


def market_uptrend(index_close: pd.Series) -> pd.Series:
    """True on sessions where the market index closes above its MARKET_SMA-day average."""
    return index_close > index_close.rolling(MARKET_SMA).mean()


def rs_line_high(close: pd.Series, market_close: pd.Series, window: int = RS_LINE_WINDOW) -> pd.Series:
    """True where close / market close is at its ``window``-session high (market forward-filled)."""
    line = close / market_close.reindex(close.index).ffill()
    return (line >= line.rolling(window).max()).fillna(False)


def wedge_drift(frame: DataFrame) -> pd.Series:
    """Before today: at least 3 of the last 5 closes below EMA10 and the last 10 highs not rising."""
    c, e10, atr = frame['close'], frame['ema10'], frame['atr']
    return ((c < e10).shift().rolling(5).sum() >= 3) & (_rolling_slope(frame['high'].shift()) / atr.shift() <= 0)


def reclaim(frame: DataFrame) -> pd.Series:
    """Close above EMA10 and EMA20 after the previous close was below either."""
    c, e10, e20 = frame['close'], frame['ema10'], frame['ema20']
    return (c > e10) & (c > e20) & ((c.shift() < e10.shift()) | (c.shift() < e20.shift()))


def kell_frame(bars: DataFrame, *, market_ok: Optional[pd.Series], rs_rank: Optional[pd.Series],
               market_close: Optional[pd.Series]) -> DataFrame:
    """Indicators, ``wedge_pop`` / ``ema_crossback`` flags and ``stop`` for daily OHLCV bars.

    ``market_ok``: ``market_uptrend`` of ^SPX; ``rs_rank``: this ticker's relative-strength
    percentile; ``market_close``: ^SPX closes for the RS line (Wedge Pops need it at a
    50-session high). All are by date; a date missing from ``market_ok`` or ``rs_rank`` fails
    the filter. Pass ``None`` to switch a filter off (research and tests only; production
    always passes all three).
    """
    c, h, lo, v = bars['close'], bars['high'], bars['low'], bars['volume']
    out = bars[['open', 'high', 'low', 'close', 'volume']].copy()
    out['market_ok'] = (True if market_ok is None
                        else market_ok.reindex(out.index).fillna(False).astype(bool))
    out['rs'] = np.nan if rs_rank is None else rs_rank.reindex(out.index)
    e10 = out['ema10'] = c.ewm(span=10, adjust=False).mean()
    e20 = out['ema20'] = c.ewm(span=20, adjust=False).mean()
    sma50 = out['sma50'] = c.rolling(50).mean()
    sma200 = out['sma200'] = c.rolling(200).mean()
    true_range = pd.concat([h - lo, (h - c.shift()).abs(), (lo - c.shift()).abs()], axis=1).max(axis=1)
    atr = out['atr'] = _wilder(true_range, 14)
    out['rvol'] = v / v.shift().rolling(50).mean()
    out['clv'] = (c - lo) / (h - lo).replace(0, np.nan)
    ext10 = (c - e10) / atr

    uptrend = (c > sma200) & (sma50 > sma200)
    wedge = wedge_drift(out)
    cross_up = reclaim(out)
    pop = cross_up & (out['clv'] >= 0.5) & (out['rvol'] >= POP_RVOL)
    advance = ((ext10.shift().rolling(15).max() >= 2) & (e10 > e20) & (e20 > sma50)
               & (sma50 > sma50.shift(20)) & (c > sma200))
    bar = pd.Series(np.arange(len(out)), index=out.index, dtype=float)
    last_extension = bar.where(ext10 >= 2).ffill().shift()          # latest extension bar before today
    last_touch = bar.where(lo <= e10).ffill().shift().fillna(-1)     # latest EMA10 touch before today
    touch = (lo <= e10) & (c > e20) & (last_touch < last_extension)

    history = np.arange(len(out)) >= MIN_HISTORY
    market = out['market_ok'].to_numpy(dtype=bool)
    leader = np.ones(len(out), bool) if rs_rank is None else (out['rs'] > CROSSBACK_MIN_RS).to_numpy()
    out['rs_line_high'] = (np.ones(len(out), bool) if market_close is None
                           else rs_line_high(c, market_close.sort_index()).to_numpy(dtype=bool))
    out['wedge_pop'] = (wedge & pop & uptrend).to_numpy() & history & market & out['rs_line_high'].to_numpy()
    out['ema_crossback'], pop_stop = resolve_stages(out.index, out['wedge_pop'].to_numpy(),
                                                    (advance & touch).to_numpy() & history & market & leader)
    out['stop'] = np.where(pop_stop, lo, np.minimum(lo, e20) - 0.25 * atr)
    return out


@dataclass(frozen=True)
class KellTrade:
    signal_index: int
    entry: float
    stop: float
    exit_index: Optional[int]   # bar whose price closed the trade; None while open
    exit: Optional[float]
    reason: str                 # 'stop', 'trail', 'time', 'open' or 'skipped'


def simulate_kell_trade(frame: DataFrame, i: int) -> Optional[KellTrade]:
    """Follow the trade signalled on bar ``i`` of ``kell_frame`` output."""
    n = len(frame)
    if i + 1 >= n:
        return None
    o, lo, c, e20 = (frame[k].to_numpy() for k in ('open', 'low', 'close', 'ema20'))
    entry, stop = float(o[i + 1]), float(frame['stop'].iat[i])
    if entry - stop < MIN_RISK_ATR * float(frame['atr'].iat[i]):
        return KellTrade(i, entry, stop, i + 1, None, 'skipped')
    for j in range(i + 1, min(i + MAX_HOLD, n - 1) + 1):
        if lo[j] <= stop:
            return KellTrade(i, entry, stop, j, float(min(stop, o[j])), 'stop')
        if c[j] < e20[j] or j == i + MAX_HOLD:
            # sold at the next open; while that bar does not exist yet the exit is pending
            return KellTrade(i, entry, stop, j + 1, float(o[j + 1]) if j + 1 < n else None,
                             'trail' if c[j] < e20[j] else 'time')
    return KellTrade(i, entry, stop, None, None, 'open')


def kell_trade_exits(frame: DataFrame, stops: Optional[np.ndarray] = None,
                     cost: float = 0.0005) -> Tuple[np.ndarray, np.ndarray]:
    """Net return and exit bar of the trade signalled on every bar.

    Return is NaN and exit -1 when the trade is skipped or not finished by the last bar.
    ``stops`` overrides the per-bar stop (the baseline uses close - 1.25 ATR).
    """
    o, lo, c, e20, atr = (frame[k].to_numpy() for k in ('open', 'low', 'close', 'ema20', 'atr'))
    stop = frame['stop'].to_numpy() if stops is None else np.asarray(stops, dtype=float)
    n = len(c)
    ret, exits = np.full(n, np.nan), np.full(n, -1)
    for i in range(n - 1):
        entry = o[i + 1]
        if not entry - stop[i] >= MIN_RISK_ATR * atr[i]:
            continue
        for j in range(i + 1, min(i + MAX_HOLD, n - 1) + 1):
            if lo[j] <= stop[i]:
                ret[i], exits[i] = min(stop[i], o[j]) / entry - 1, j
                break
            if c[j] < e20[j] or j == i + MAX_HOLD:
                if j + 1 < n:
                    ret[i], exits[i] = o[j + 1] / entry - 1, j + 1
                break
    return ret - 2 * cost, exits


def kell_trade_returns(frame: DataFrame, stops: Optional[np.ndarray] = None, cost: float = 0.0005) -> np.ndarray:
    """Net return of the trade signalled on every bar (NaN when skipped or incomplete)."""
    return kell_trade_exits(frame, stops, cost)[0]


def one_at_a_time(signals: np.ndarray, exits: np.ndarray) -> np.ndarray:
    """Signals taken when one trade per ticker is open at a time (as ``kell_positions`` tracks them).

    A signal is ignored while an earlier trade is open, i.e. before that trade's exit bar; a
    skipped or unfinished signal (exit -1) does not block later ones.
    """
    taken = np.zeros(len(signals), bool)
    busy_until = -1
    for i in np.flatnonzero(signals):
        if i < busy_until or exits[i] < 0:
            continue
        taken[i] = True
        busy_until = exits[i]
    return taken


@dataclass(frozen=True)
class KellSetup:
    ticker: str
    indexes: tuple
    stage: str               # 'wedge_pop' or 'ema_crossback'
    signal_date: date
    close: float
    stop: float
    risk_pct: float          # (close - stop) / close; the real risk is set by the next open
    ema20: float             # trail: a close below it ends the trade
    rvol: float
    rs_rank: Optional[float]
    holding: bool            # an earlier Kell trade on this ticker is still open
    rs_line_high: bool = False  # RS line (close / ^SPX) at a 50-session high on the signal day


@dataclass(frozen=True)
class KellPosition:
    ticker: str
    indexes: tuple
    stage: str
    signal_date: date
    entry_date: date
    entry: float
    stop: float
    sessions: int            # sessions since entry, the entry session counting as 1
    last_close: float
    pnl_pct: float
    r_multiple: float        # (last close - entry) / (entry - stop)
    ema20: float
    action: str              # 'hold', 'sell_trail' / 'sell_time' (next open), 'stopped' (today)


_ACTIONS = {'open': 'hold', 'trail': 'sell_trail', 'time': 'sell_time', 'stop': 'stopped'}


def kell_positions(ticker: str, indexes: tuple, frame: DataFrame) -> list:
    """Trades still open at the last bar, or closed by it (stopped today / exit due)."""
    last = len(frame) - 1
    out, busy_until = [], -1
    for i in range(max(0, last - MAX_HOLD - 2), last):
        day = frame.index[i].date()
        stage = next((s for s in STAGES if frame[s].iat[i] and not is_watch_only(s, day)), None)
        if stage is None or i < busy_until:
            continue
        trade = simulate_kell_trade(frame, i)
        if trade is None or trade.reason == 'skipped':
            continue
        pending = trade.reason in ('trail', 'time') and trade.exit is None   # sell at the next open
        if not pending and trade.exit_index is not None and (trade.exit_index < last or trade.reason != 'stop'):
            busy_until = trade.exit_index
            continue  # closed before today, or sold at today's open
        busy_until = last + 1
        close = float(frame['close'].iat[last])
        mark = trade.exit if trade.reason == 'stop' else close
        out.append(KellPosition(
            ticker=ticker, indexes=indexes, stage=stage, signal_date=frame.index[i].date(),
            entry_date=frame.index[i + 1].date(), entry=trade.entry, stop=trade.stop, sessions=last - i,
            last_close=close, pnl_pct=100 * (mark / trade.entry - 1),
            r_multiple=(mark - trade.entry) / (trade.entry - trade.stop), ema20=float(frame['ema20'].iat[last]),
            action=_ACTIONS[trade.reason]))
    return out


def kell_setup_today(ticker: str, indexes: tuple, frame: DataFrame, rs_rank: Optional[float],
                     holding: bool, rs_line_at_high: bool = False) -> Optional[KellSetup]:
    row = frame.iloc[-1]
    day = frame.index[-1].date()
    hits = [s for s in STAGES if row[s]]
    stage = next((s for s in hits if not is_watch_only(s, day)), hits[0] if hits else None)  # tradable first
    if stage is None:
        return None
    return KellSetup(ticker=ticker, indexes=indexes, stage=stage, signal_date=frame.index[-1].date(),
                     close=float(row['close']), stop=float(row['stop']),
                     risk_pct=100 * float((row['close'] - row['stop']) / row['close']), ema20=float(row['ema20']),
                     rvol=float(row['rvol']), rs_rank=rs_rank, holding=holding, rs_line_high=rs_line_at_high)
