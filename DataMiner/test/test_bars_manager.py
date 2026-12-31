"""BarsManager intraday subscriptions, timing and Redis publishing.

Hermetic: an in-memory Redis stands in for the real one (localhost:6379 is the production
miner-redis container), the trade calendar is
patched (it reads Mongo), and no scheduling thread runs. Nothing here waits on the market.
"""
import json
import threading
from datetime import datetime
from queue import Queue
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd
import pytz
from dataminer import BarsManager
from detonator._singleton_meta import SingletonMeta

ET = pytz.timezone('America/New_York')


class FakeRedis:
    """The subset of redis.Redis that BarsManager uses, in memory; publish() records messages."""

    def __init__(self):
        self.kv, self.published = {}, []

    def publish(self, channel, message):
        self.published.append((channel, json.loads(message)))

    def setex(self, key, ttl, value):
        self.kv[key] = value

    def get(self, key):
        return self.kv.get(key)


def bars(closes: list[float], volumes: list[int]) -> pd.DataFrame:
    idx = pd.date_range('2026-12-04 10:00', periods=len(closes), freq='1min', tz=ET)
    return pd.DataFrame({'Open': closes, 'High': closes, 'Low': closes, 'Close': closes, 'Volume': volumes},
                        index=idx)


class ManagerFixture(TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        patches = [patch('dataminer._bars_manager.get_redis_client', return_value=self.redis),
                   patch.object(BarsManager, '_schedule_bar_updates', lambda *_: None)]  # thread exits at once
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        SingletonMeta._instances.pop(BarsManager, None)
        self.addCleanup(SingletonMeta._instances.pop, BarsManager, None)
        self.manager = BarsManager.get_instance()


class BarsManagerTestCase(ManagerFixture):
    def test_subscribe_publish_unsubscribe(self):
        m = self.manager
        m.subscribe_intraday(['QQQ', 'nvda'], ['1m', '5m', '2h'])  # '2h' is not supported
        self.assertEqual(m.get_active_intraday_tickers('1m'), {'QQQ', 'NVDA'})
        self.assertEqual(set(m.intraday_subscriptions), {'1m', '5m'})

        with patch.object(m, '_fetch_intraday_bars', return_value={'QQQ': bars([500.0, 501.5], [10, 20])}):
            m._update_bars_for_interval('1m')
        channels = [c for c, _ in self.redis.published]
        self.assertEqual(channels, ['bars:QQQ:1m', 'bars:latest:1m'])
        bar = self.redis.published[0][1]
        self.assertEqual((bar['ticker'], bar['interval'], bar['close'], bar['volume']), ('QQQ', '1m', 501.5, 20))
        self.assertEqual(m.get_latest_bar('QQQ', '1m'), bar)

        m.unsubscribe_intraday('QQQ', ['1m', '5m'])
        self.assertEqual(m.get_active_intraday_tickers('1m'), {'NVDA'})
        m.unsubscribe_intraday('NVDA', ['1m', '5m'])
        self.assertEqual(m.intraday_subscriptions, {})
        self.assertIsNone(m.scheduling_ends)

    def test_a_forming_bar_without_volume_is_not_published(self):
        m = self.manager
        m._publish_bars_to_redis({'QQQ': bars([500.0, 501.5], [10, 0])}, '1m')
        self.assertEqual(self.redis.published[0][1]['close'], 500.0)


class StandInSource:
    def __init__(self, _handle, symbols):
        self.symbols, self.stopped = symbols, False

    def start(self):
        pass

    def follow(self, symbols):
        self.symbols = symbols

    def stop(self):
        self.stopped = True


class CodeTestCase(ManagerFixture):
    """A room is named by the code as the page wrote it, Yahoo is asked with its own."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch('dataminer._bars_manager.LiveQuoteSource', StandInSource))

    def followed(self) -> set[str]:
        return self.manager.source.symbols

    def quoted(self, symbol: str) -> list[str]:
        self.redis.published.clear()
        self.manager.handle_quote({'id': symbol, 'price': 1})
        return sorted(channel for channel, _ in self.redis.published if channel.startswith('quotes:'))

    def test_only_a_share_class_is_written_in_another_way(self):
        for code, symbol in (('0700.hk', '0700.HK'), ('DX-Y.NYB', 'DX-Y.NYB'), ('BRK.B', 'BRK-B'), ('VOD.L', 'VOD.L'),
                             ('BF-A', 'BF-A'), ('^SPX', '^SPX')):
            with self.subTest(code):
                self.manager.subscribe(code)
                self.assertEqual((self.followed(), self.quoted(symbol)), ({symbol}, [f'quotes:{code.upper()}']))
                self.assertEqual(self.manager.get_latest_quote(code.upper())['price'], 1)
                self.manager.unsubscribe(code)

    def test_two_ways_to_write_a_code_share_one_source(self):
        self.manager.subscribe(['BRK.B', 'BRK-B'])
        self.assertEqual((self.followed(), self.quoted('BRK-B')), ({'BRK-B'}, ['quotes:BRK-B', 'quotes:BRK.B']))
        self.manager.unsubscribe('BRK.B')
        self.assertEqual((self.followed(), self.quoted('BRK-B')), ({'BRK-B'}, ['quotes:BRK-B']))
        source = self.manager.source
        self.assertFalse(source.stopped)
        self.manager.unsubscribe('BRK-B')
        self.assertEqual((source.stopped, self.manager.source), (True, None))

    def test_bars_are_asked_for_with_the_code_of_yahoo(self):
        for call in (lambda: self.manager.get_bars('BRK.B'),
                     lambda: self.manager._fetch_intraday_bars(['BRK.B'], '5m')):
            with patch('dataminer._bars_manager.yf.Ticker') as ticker:
                ticker.return_value.history.return_value = bars([1.0], [1])
                got = call()
            ticker.assert_called_once_with('BRK-B')
        self.assertEqual(list(got), ['BRK.B'])

    def test_to_subscribe_needs_no_redis(self):
        SingletonMeta._instances.pop(BarsManager, None)
        with patch('dataminer._bars_manager.get_redis_client', return_value=Mock(spec=())):
            manager = BarsManager.get_instance()
            for change in (manager.subscribe, manager.unsubscribe):
                change('NVDA')
            for change in (manager.subscribe_intraday, manager.unsubscribe_intraday):
                change('NVDA', '5m')
        self.assertEqual((manager.subscribed_tickers, manager.intraday_subscriptions), (set(), {}))


class SchedulingTestCase(TestCase):
    """Each round of the schedule notes its thread and then sleeps for an hour."""

    def setUp(self):
        SingletonMeta._instances.pop(BarsManager, None)
        self.addCleanup(SingletonMeta._instances.pop, BarsManager, None)
        self.rounds = Queue()
        self.enterContext(patch('dataminer._bars_manager.get_redis_client'))
        self.enterContext(patch.object(BarsManager, '_is_time_for_update', return_value=False))
        self.enterContext(patch.object(BarsManager, '_calculate_optimal_sleep_time',
                                       side_effect=lambda _: self.rounds.put(threading.current_thread()) or 3600))
        self.manager = BarsManager.get_instance()

    def test_one_schedule_serves_all_and_ends_at_once_with_the_last_page(self):
        self.manager.subscribe_intraday('NVDA', '5m')
        self.manager.subscribe_intraday('AAPL', '5m')
        schedule = self.rounds.get(timeout=30)
        self.manager.unsubscribe_intraday(['NVDA', 'AAPL'], '5m')
        schedule.join(30)
        self.assertEqual((schedule.is_alive(), self.rounds.empty()), (False, True))

    def test_the_first_chart_of_an_interval_does_not_wait_for_the_bars_of_another(self):
        self.manager.subscribe_intraday('NVDA', '65m')
        former = self.rounds.get(timeout=30)
        self.manager.subscribe_intraday('NVDA', '5m')
        schedule = self.rounds.get(timeout=30)
        former.join(30)
        self.manager.unsubscribe_intraday('NVDA', ['5m', '65m'])
        schedule.join(30)
        self.assertEqual((former.is_alive(), schedule.is_alive()), (False, False))


class TimingTestCase(ManagerFixture):
    def is_update_time(self, when: datetime, interval: str, market_open: bool = True) -> bool:
        with patch('dataminer._bars_manager.TradeCalendarShovel') as cal:
            cal.get_instance.return_value.is_mkt_open.return_value = market_open
            return self.manager._is_time_for_update(when, interval)

    def test_update_window_is_the_first_seconds_of_a_boundary(self):
        at = ET.localize(datetime(2026, 12, 4, 10, 0, 3))  # a Friday
        self.assertTrue(self.is_update_time(at, '1m'))
        self.assertTrue(self.is_update_time(at, '5m'))
        later = at.replace(minute=1, second=7)
        self.assertTrue(self.is_update_time(later, '1m'))  # within the 10-second tolerance
        self.assertFalse(self.is_update_time(later, '5m'))  # 10:01 is not a 5m boundary
        self.assertFalse(self.is_update_time(at.replace(second=30), '1m'))

    def test_closed_market_outside_regular_hours_never_updates(self):
        saturday = ET.localize(datetime(2026, 12, 5, 10, 0, 3))
        evening = ET.localize(datetime(2026, 12, 4, 18, 0, 3))
        self.assertFalse(self.is_update_time(saturday, '1m', market_open=False))
        self.assertFalse(self.is_update_time(evening, '1m', market_open=False))
