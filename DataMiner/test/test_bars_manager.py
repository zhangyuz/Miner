"""BarsManager intraday subscriptions, timing and Redis publishing.

Hermetic: an in-memory Redis stands in for the real one (localhost:6379 is the production
miner-redis container, and BarsManager() clears its subscription keys), the trade calendar is
patched (it reads Mongo), and no scheduling thread runs. Nothing here waits on the market.
"""
import json
from collections import defaultdict
from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

import pandas as pd
import pytz
from dataminer import BarsManager
from detonator._singleton_meta import SingletonMeta

ET = pytz.timezone('America/New_York')


class FakeRedis:
    """The subset of redis.Redis that BarsManager uses, in memory; publish() records messages."""

    def __init__(self):
        self.kv, self.sets, self.hashes = {}, defaultdict(set), {}
        self.published: list[tuple[str, dict]] = []

    def delete(self, *keys):
        for k in keys:
            self.kv.pop(k, None), self.sets.pop(k, None), self.hashes.pop(k, None)

    def sadd(self, key, *values):
        self.sets[key].update(values)

    def srem(self, key, *values):
        self.sets[key].difference_update(values)

    def smembers(self, key):
        return set(self.sets.get(key, set()))

    def publish(self, channel, message):
        self.published.append((channel, json.loads(message)))

    def setex(self, key, ttl, value):
        self.kv[key] = value

    def get(self, key):
        return self.kv.get(key)

    def hset(self, key, mapping):
        self.hashes[key] = {k: str(v) for k, v in mapping.items()}

    def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    def pipeline(self):
        return _Pipeline(self)


class _Pipeline:
    def __init__(self, redis: FakeRedis):
        self.redis, self.calls = redis, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __getattr__(self, name):
        return lambda *a, **kw: self.calls.append((name, a, kw))

    def execute(self):
        for name, a, kw in self.calls:
            getattr(self.redis, name)(*a, **kw)


def bars(closes: list[float], volumes: list[int]) -> pd.DataFrame:
    idx = pd.date_range('2026-12-04 10:00', periods=len(closes), freq='1min', tz=ET)
    return pd.DataFrame({'Open': closes, 'High': closes, 'Low': closes, 'Close': closes, 'Volume': volumes},
                        index=idx)


class ManagerFixture(TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        patches = [patch('dataminer._bars_manager.get_redis_client', return_value=self.redis),
                   patch.object(BarsManager, '_schedule_bar_updates', lambda self: None)]  # thread exits at once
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
        self.assertEqual(m.get_latest_bar('QQQ', '1m'), {})
        m.unsubscribe_intraday('NVDA', ['1m', '5m'])
        self.assertEqual(m.intraday_subscriptions, {})
        self.assertFalse(m.scheduling_active)

    def test_a_forming_bar_without_volume_is_not_published(self):
        m = self.manager
        m._publish_bars_to_redis({'QQQ': bars([500.0, 501.5], [10, 0])}, '1m')
        self.assertEqual(self.redis.published[0][1]['close'], 500.0)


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
