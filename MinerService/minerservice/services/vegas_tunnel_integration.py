import logging
import time as time_module
from datetime import datetime, time, timedelta, timezone
from threading import Thread
from typing import Any, Callable, Dict, List, Optional, Protocol

import pytz
from dataminer import MarketDataShovel, TradeCalendarShovel, VegasTunnel
from detonator import (IntradayTaskScheduler, get_logger, get_redis_client,
                       make_db_connection)
from pandas import DataFrame

from ..utils import send_email
from .swing_pullback import load_latest as load_swing_list
from ..utils.vegas_chart import (DISPLAY_TZ, build_chart_payload,
                                 render_charts_html, render_summary_html,
                                 summary_row)


SIGNAL_COLUMNS = ('vegas_signal', 'wedge_signal')


class AlertStore(Protocol):
    def claim(self, key: str) -> bool:
        """True the first time ``key`` is seen, False afterwards."""


class RedisAlertStore:
    """Remembers sent alerts in Redis so each signal is emailed once."""
    PREFIX = 'vegas:alert:'
    TTL_SECONDS = 7 * 24 * 3600

    def claim(self, key: str) -> bool:
        return bool(get_redis_client().set(self.PREFIX + key, '1', nx=True, ex=self.TTL_SECONDS))


class VegasTunnelIntegration:
    INTERVALS = ['30m', '65m']
    # Wait after a bar boundary so the data provider has published the last 5m bar.
    SETTLE_SECONDS = 60
    # Closed bars checked for new signals each run. Two covers a bar that was still
    # incomplete on the previous run; the alert store stops it being sent twice.
    ALERT_LOOKBACK_BARS = 2

    def __init__(self, callback: Callable[[Dict[str, Dict[str, DataFrame]]], None] = None,
                 alert_store: Optional[AlertStore] = None,
                 swing_list: Callable[[], Dict[str, str]] = load_swing_list):
        self.callback: Callable[[
            Dict[str, Dict[str, DataFrame]]], None] = callback or self._default_callback
        self.logger = get_logger('VegraTunnelIntegration', logging.DEBUG)
        self.vegas = VegasTunnel.get_instance()
        self.intraday_task_scheduler = IntradayTaskScheduler(self.INTERVALS, func=self._interval_callback_thread_func,
                                                             start_time=time(hour=9, minute=30,
                                                                             tzinfo=pytz.timezone('America/New_York')),
                                                             end_time=time(hour=16,
                                                                           tzinfo=pytz.timezone('America/New_York')),
                                                             schedule_delay=-0.1)
        self.bars: Optional[Dict[str, Dict[str, DataFrame]]] = {}
        self.trade_calendar: Optional[TradeCalendarShovel] = TradeCalendarShovel.get_instance(
        )
        self.alert_store: AlertStore = alert_store or RedisAlertStore()
        self.swing_list = swing_list

    def _interval_callback(self, intervals: List[str]) -> Any:
        # The run at a boundary evaluates the bar that just ended, so check the market
        # was open just before the boundary (this keeps the 16:00 run, skips 09:30).
        trigger = datetime.now(timezone.utc)
        if not self.trade_calendar.is_mkt_open(trigger - timedelta(minutes=1)):
            self.logger.info(
                'Market not open, skipping update vegas tunnel signal...')
            return
        time_module.sleep(self.SETTLE_SECONDS)
        mds: MarketDataShovel = MarketDataShovel.get_instance()
        tickers = [t.upper().replace('.', '-')
                   for t in mds.get_latest_index_tickers(index_name='ndx').tickers]
        if not tickers:
            self.logger.error(
                'No tickers found for ndx, skipping for %s', intervals)
            return
        self.logger.info('Intervals: %s', intervals)
        if not intervals:
            return
        bars: Dict[str, Dict[str, DataFrame]] = self.vegas.update_signals(
            tickers=tickers, intervals=intervals, live=True, closed_only=True)
        self.bars = bars
        self.logger.debug('Updated vegas: %s', self.bars.keys())
        self.callback(bars)
        for interval, ticker_bars in self.bars.items():
            self.logger.debug('Interval: %s -> %s',
                              interval, ticker_bars.keys())
            for ticker, bar in ticker_bars.items():
                self.logger.debug('Bar: %s -> %s', ticker, bar.shape)

    def _interval_callback_thread_func(self, intervals: List[str]) -> Any:
        t = Thread(target=self._interval_callback, args=(intervals,))
        t.start()

    def _new_signals(self, ticker: str, interval: str, bars: DataFrame) -> List[str]:
        """Signals on the last closed bars that have not been emailed yet."""
        new = []
        recent = bars.iloc[-self.ALERT_LOOKBACK_BARS:]
        for ts, row in recent.iterrows():
            for column in SIGNAL_COLUMNS:
                value = row.get(column)
                if value is None or value != value or int(value) == 0:  # missing / NaN / none
                    continue
                key = f'{interval}:{ticker}:{ts.isoformat()}:{column}:{int(value)}'
                try:
                    fresh = self.alert_store.claim(key)
                except Exception:  # pylint: disable=broad-exception-caught
                    # Without the store, only the newest bar is new; older ones were sent before.
                    self.logger.warning('Alert store unavailable, checking newest bar only', exc_info=True)
                    fresh = ts == recent.index[-1]
                if fresh:
                    new.append(key)
        return new

    def _default_callback(self, all_bars: Dict[str, Dict[str, DataFrame]]) -> None:
        interval_tickers: Dict[str, List[str]] = {}
        payloads, rows = [], []
        swing = self.swing_list()
        for interval, ticker_bars in all_bars.items():
            interval_tickers[interval] = []
            for ticker, bars in ticker_bars.items():
                # One bad ticker must not stop the whole email.
                try:
                    if bars is None or len(bars) < 2:
                        continue
                    new = self._new_signals(ticker, interval, bars)
                    if not new:
                        continue
                    self.logger.info('New signals: %s', new)
                    # EMAs in `bars` were computed on full history; only slice here.
                    payloads.append(build_chart_payload(bars, ticker, interval))
                    row = summary_row(bars, ticker, interval)
                    # intraday tickers use '-' (BRK-B), the daily list uses '.' (BRK.B)
                    row['swing'] = swing.get(ticker.replace('-', '.'), '')
                    rows.append(row)
                    interval_tickers[interval].append(ticker)
                except Exception:  # pylint: disable=broad-exception-caught
                    self.logger.exception('Failed to build chart for %s %s', interval, ticker)
        if not payloads:
            return
        stamp = datetime.now(pytz.timezone(DISPLAY_TZ)).strftime('%Y%m%d-%H%M')
        attachment_name = f'vegas-{stamp}.html'
        attachment = render_charts_html(payloads, title=f'Vegas tunnel signals {stamp} ET')
        send_email(interval_tickers,
                   html_body=render_summary_html(rows, attachment_name),
                   attachments=[(attachment_name, attachment)])

    @property
    def intervals(self) -> List[str]:
        return self.INTERVALS

    def interval_tickers(self, interval: str) -> List[str]:
        if interval in self.bars:
            return list(self.bars[interval].keys())
        else:
            self.logger.error('Interval %s not found', interval)
            return []

    def interval_ticker_bars(self, interval: str, ticker: str) -> DataFrame:
        if interval not in self.bars:
            self.logger.error('No bars for %s now, maybe later:', interval)
            return DataFrame()
        if ticker not in self.bars[interval]:
            self.logger.error(
                'Interval ticker %s %s not found', interval, ticker)
            return DataFrame()
        return self.bars[interval][ticker]

    def start(self):
        make_db_connection()
        self.intraday_task_scheduler.start()

    def stop(self):
        self.intraday_task_scheduler.stop()
