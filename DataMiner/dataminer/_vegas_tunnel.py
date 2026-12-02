import logging
from typing import Any, Dict, List, Literal, Optional

import numpy as np
from detonator import SingletonParent, get_logger
from detonator.types import IntradayInterval
from pandas import DataFrame

from ._market_data_shovel import MarketDataShovel


class VegasTunnel(SingletonParent):
    EMA_SPANS = [10, 12, 20, 144, 169, 576, 676]
    # Bars before EMA676 is trusted; signals are suppressed until then.
    WARMUP_BARS = 2 * 676
    SLOPE_LOOKBACK = 10
    VEGAS_COOLDOWN_BARS = 26
    WEDGE_COOLDOWN_BARS = 13

    def __init__(self):
        super().__init__()
        self.logger = get_logger('VegasTunnel', logging.DEBUG)

    def _prepare_data(self, tickers: str | List[str],
                      intervals: IntradayInterval = '65m', **bar_options) -> Dict[
            str, Dict[str, DataFrame]]:
        if isinstance(tickers, str):
            tickers = [tickers]
        if isinstance(intervals, str):
            intervals = [intervals]
        mds: MarketDataShovel = MarketDataShovel.get_instance()
        full_bars: Dict[str, Dict[str, DataFrame]
                        ] = mds.get_intraday_bars(tickers, intervals, **bar_options)

        self.logger.debug(f'Raw bars shape: {len(full_bars)}')

        for interval, ticker_bars in full_bars.items():
            self.logger.debug(f'Interval: {interval}')
            for ticker, bars in ticker_bars.items():
                if bars.empty:
                    self.logger.warning(f'No intraday bars for {ticker}')
                    continue
                self.logger.debug(
                    f'Ticker: {ticker}:{bars.shape} ->\n{bars.head(1)}\n{bars.tail(1)}')
                for span in VegasTunnel.EMA_SPANS:
                    bars[f'ema{span}'] = bars['close'].ewm(
                        span=span, adjust=False, min_periods=1).mean()

        return full_bars

    @staticmethod
    def _cooldown(signal: np.ndarray, bars: int) -> np.ndarray:
        """Suppress a signal when the same direction already fired within ``bars`` bars.

        An opposite signal in between resets the cooldown.
        """
        out = signal.copy()
        last_dir, last_i = 0, 0
        for i in np.flatnonzero(signal):
            if signal[i] == last_dir and i - last_i <= bars:
                out[i] = 0
                continue
            last_dir, last_i = signal[i], i
        return out

    @staticmethod
    def _context(bars: DataFrame) -> Dict[str, Any]:
        """Tunnel edges, long-term trend and warm-up mask shared by both signal types."""
        upper = bars[['ema144', 'ema169']].max(axis=1)
        lower = bars[['ema144', 'ema169']].min(axis=1)
        trend = np.sign(bars['ema576'] - bars['ema676']).fillna(0).to_numpy()
        warm = np.arange(len(bars)) >= VegasTunnel.WARMUP_BARS
        return {'upper': upper, 'lower': lower, 'trend': trend, 'warm': warm}

    def _vegas_double_tunnel_signals(self, bars: DataFrame) -> DataFrame:
        """Vegas double-tunnel breakout signal in column ``vegas_signal``.

        ``2`` (buy) on the bar where EMA12 crosses above the 144/169 tunnel, ``-2`` (sell)
        where it crosses below. A cross only counts when all of these hold:

        - the long-term trend agrees: EMA576 above EMA676 for a buy, below for a sell;
        - the close is outside the tunnel on the breakout side;
        - EMA144 moved the same way over the last ``SLOPE_LOOKBACK`` bars;
        - the same direction has not fired in the last ``VEGAS_COOLDOWN_BARS`` bars;
        - at least ``WARMUP_BARS`` bars precede it, so EMA676 has converged.

        Every other bar is ``0``. The EMA columns must already be present.
        """
        required_cols = ['open', 'high', 'low', 'close', 'ema12', *(f'ema{s}' for s in (144, 169, 576, 676))]
        missing = [col for col in required_cols if col not in bars.columns]
        if missing:
            raise ValueError(f'Input DataFrame is missing columns {missing}.')
        ctx = self._context(bars)
        upper, lower = ctx['upper'], ctx['lower']
        ema12, close = bars['ema12'], bars['close']

        cross_up = (ema12 > upper) & (ema12.shift(1) < upper.shift(1))
        cross_down = (ema12 < lower) & (ema12.shift(1) > lower.shift(1))
        slope144 = bars['ema144'] - bars['ema144'].shift(self.SLOPE_LOOKBACK)
        buy = cross_up & (close > upper) & (slope144 > 0)
        sell = cross_down & (close < lower) & (slope144 < 0)
        raw = buy.astype(int).to_numpy() - sell.astype(int).to_numpy()
        raw = np.where((raw == ctx['trend']) & ctx['warm'], raw, 0)
        bars['vegas_signal'] = 2 * self._cooldown(raw, self.VEGAS_COOLDOWN_BARS)
        return bars

    def _update_wedge_signals(self, bars: Optional[DataFrame]) -> Optional[DataFrame]:
        """Short-term wedge pop/drop in column ``wedge_signal`` (``1`` / ``-1``).

        Pop: the close moves above both EMA10 and EMA20 after the previous close was below
        either, while EMA10 - EMA20 is rising. Drop is the mirror image. A pop only counts
        above the 144/169 tunnel in a long-term uptrend (a drop below it in a downtrend),
        after warm-up, and not within ``WEDGE_COOLDOWN_BARS`` bars of the last one.
        """
        if bars is None or bars.empty:
            self.logger.warning(f"Invalid DataFrame: {bars}")
            return bars
        ctx = self._context(bars)
        close, ema10, ema20 = bars['close'], bars['ema10'], bars['ema20']
        diff = ema10 - ema20
        # Slope of a least-squares line through 3 equally spaced points.
        slope = (diff - diff.shift(2)) / 2
        above_both = (close > ema10) & (close > ema20)
        below_both = (close < ema10) & (close < ema20)
        was_below_any = ((close < ema10) | (close < ema20)).shift(1, fill_value=False)
        was_above_any = ((close > ema10) | (close > ema20)).shift(1, fill_value=False)
        pop = above_both & was_below_any & (slope > 0) & (close > ctx['upper'])
        drop = below_both & was_above_any & (slope < 0) & (close < ctx['lower'])
        raw = pop.astype(int).to_numpy() - drop.astype(int).to_numpy()
        raw = np.where((raw == ctx['trend']) & ctx['warm'], raw, 0)
        bars['wedge_signal'] = self._cooldown(raw, self.WEDGE_COOLDOWN_BARS)
        return bars

    def update_signals(self, tickers: str | List[str],
                       intervals: Literal['5m', '10m', '15m', '30m', '65m'] | List[str],
                       **bar_options) -> Dict[str, Dict[str, DataFrame]]:
        """Bars with EMAs, ``vegas_signal`` and ``wedge_signal`` per interval and ticker.

        ``bar_options`` go to ``MarketDataShovel.get_intraday_bars`` (``live``,
        ``closed_only``, ``now_utc``).
        """
        batch_size = 110
        if isinstance(tickers, str):
            tickers = [tickers]
        if isinstance(intervals, str):
            intervals = [intervals]
        self.logger.info('%s %s', tickers, intervals)
        full_bars: Dict[str, Dict[str, DataFrame]] = {
            interval: {} for interval in intervals}
        for i in range(0, len(tickers), batch_size):
            batch_tickers = tickers[i:i + batch_size]
            batch_bars: Dict[str, Dict[str, DataFrame]
                             ] = self._prepare_data(batch_tickers, intervals, **bar_options)
            for interval, ticker_bars in batch_bars.items():
                for ticker, bars in ticker_bars.items():
                    signal_bars = self._vegas_double_tunnel_signals(bars)
                    signal_bars = self._update_wedge_signals(signal_bars)
                    batch_bars[interval][ticker] = signal_bars
                full_bars[interval] |= batch_bars[interval]
        return full_bars
