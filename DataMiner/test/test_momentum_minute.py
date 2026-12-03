"""Momentum breakout: local minute-bar store and budgeted Databento fetch. No network, no database."""
import tempfile
from datetime import date
from pathlib import Path
from unittest import TestCase

import pandas as pd
from dataminer.momentum._minute import (DATA_START, BudgetExceeded, MinuteSource, MinuteStore, fetch, plan_requests,
                                       rth, to_vendor)

DAY = date(2024, 3, 1)


def vendor_frame(symbol, day=DAY, minutes=('09:29', '09:30', '09:31', '15:59', '16:00'), price=10.0):
    """Databento-shaped ohlcv-1m frame: UTC ts_event index, a `symbol` column."""
    ts = pd.DatetimeIndex([pd.Timestamp(f'{day} {m}', tz='America/New_York') for m in minutes]).tz_convert('UTC')
    return pd.DataFrame({'open': price, 'high': price + 0.1, 'low': price - 0.1, 'close': price, 'volume': 100,
                         'symbol': symbol}, index=pd.Index(ts, name='ts_event'))


class FakeClient:
    """Records calls; get_cost charges $0.01 per symbol-day; get_range returns canned frames."""

    def __init__(self, frames):
        self.frames, self.cost_calls, self.range_calls = frames, [], []
        self.metadata, self.timeseries = self, self

    def get_cost(self, **kw):
        self.cost_calls.append(kw)
        if not any(s in self.frames or not s.startswith('GONE') for s in kw['symbols']):
            raise RuntimeError('422 symbology_invalid_request\nNone of the symbols could be resolved')
        return 0.01 * len(kw['symbols'])

    def get_range(self, **kw):
        self.range_calls.append(kw)
        rows = [self.frames[s] for s in kw['symbols'] if s in self.frames]
        out = pd.concat(rows) if rows else vendor_frame('X').head(0)
        return type('Store', (), {'to_df': lambda _self: out})()


class StoreCase(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = MinuteStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()


class TestSymbols(TestCase):
    def test_yahoo_class_shares_map_to_dots(self):
        self.assertEqual(to_vendor('BRK-B'), 'BRK.B')
        self.assertEqual(to_vendor('AAPL'), 'AAPL')


class TestRth(TestCase):
    def test_keeps_regular_session_in_new_york_time(self):
        out = rth(vendor_frame('AAPL'))
        self.assertEqual([t.strftime('%H:%M') for t in out.index], ['09:30', '09:31', '15:59'])
        self.assertEqual(str(out.index.tz), 'America/New_York')
        self.assertEqual(list(out.columns), ['symbol', 'open', 'high', 'low', 'close', 'volume'])


class TestStore(StoreCase):
    def test_round_trip_and_requested_set(self):
        self.store.add(DAY, ['AAPL', 'ZZZZ'], rth(vendor_frame('AAPL')))
        self.assertEqual(self.store.requested(DAY), {'AAPL', 'ZZZZ'})
        self.assertEqual(len(self.store.bars('AAPL', DAY)), 3)
        self.assertIsNone(self.store.bars('ZZZZ', DAY))  # asked for, vendor had nothing
        self.assertIsNone(self.store.bars('AAPL', date(2024, 3, 4)))

    def test_add_merges_with_earlier_requests(self):
        self.store.add(DAY, ['AAPL'], rth(vendor_frame('AAPL')))
        self.store.add(DAY, ['MSFT'], rth(vendor_frame('MSFT', price=20.0)))
        self.assertEqual(self.store.requested(DAY), {'AAPL', 'MSFT'})
        self.assertEqual(self.store.bars('MSFT', DAY)['open'].iloc[0], 20.0)
        self.assertEqual(self.store.bars('AAPL', DAY)['open'].iloc[0], 10.0)

    def test_reopened_store_reads_from_disk(self):
        self.store.add(DAY, ['AAPL', 'GONE'], rth(vendor_frame('AAPL')))
        again = MinuteStore(Path(self.tmp.name))
        self.assertEqual(again.requested(DAY), {'AAPL', 'GONE'})
        self.assertEqual(len(again.bars('AAPL', DAY)), 3)

    def test_creates_a_missing_root(self):
        store = MinuteStore(Path(self.tmp.name) / 'a' / 'b')
        store.add(DAY, ['AAPL'], rth(vendor_frame('AAPL')))
        self.assertEqual(store.requested(DAY), {'AAPL'})

    def test_plan_skips_what_was_already_requested(self):
        self.store.add(DAY, ['AAPL'], rth(vendor_frame('AAPL')))
        plan = plan_requests({DAY: {'AAPL', 'BRK-B'}, date(2024, 3, 4): {'MSFT'}}, self.store)
        self.assertEqual(plan, {DAY: ['BRK.B'], date(2024, 3, 4): ['MSFT']})


class TestFetch(StoreCase):
    def test_estimates_then_fetches_rth_window(self):
        client = FakeClient({'AAPL': vendor_frame('AAPL')})
        spent = fetch(client, {DAY: ['AAPL', 'ZZZZ']}, self.store, budget=1.0)
        self.assertAlmostEqual(spent, 0.02)
        call = client.range_calls[0]
        self.assertEqual((call['dataset'], call['schema'], call['symbols']), ('XNAS.ITCH', 'ohlcv-1m', ['AAPL', 'ZZZZ']))
        self.assertEqual((call['start'], call['end']), ('2024-03-01T09:30:00-05:00', '2024-03-01T16:00:00-05:00'))
        self.assertEqual(self.store.requested(DAY), {'AAPL', 'ZZZZ'})
        self.assertEqual(len(self.store.bars('AAPL', DAY)), 3)

    def test_spending_exactly_the_budget_is_allowed(self):
        self.assertAlmostEqual(fetch(FakeClient({}), {DAY: ['A', 'B']}, self.store, budget=0.02), 0.02)

    def test_refuses_over_budget_before_buying(self):
        client = FakeClient({})
        with self.assertRaisesRegex(BudgetExceeded, '0.03'):
            fetch(client, {DAY: ['A', 'B', 'C']}, self.store, budget=0.02)
        self.assertEqual(client.range_calls, [])
        self.assertEqual(self.store.requested(DAY), set())

    def test_day_where_no_symbol_resolves_is_recorded_without_buying(self):
        client = FakeClient({})
        self.assertEqual(fetch(client, {DAY: ['GONE1', 'GONE2']}, self.store, budget=1.0), 0.0)
        self.assertEqual(client.range_calls, [])
        self.assertEqual(self.store.requested(DAY), {'GONE1', 'GONE2'})

    def test_other_vendor_errors_propagate(self):
        client = FakeClient({})
        client.get_cost = lambda **kw: (_ for _ in ()).throw(RuntimeError('500 server error'))
        with self.assertRaisesRegex(RuntimeError, '500'):
            fetch(client, {DAY: ['AAPL']}, self.store, budget=1.0)

    def test_rerun_buys_nothing_twice(self):
        client = FakeClient({'AAPL': vendor_frame('AAPL')})
        fetch(client, {DAY: ['AAPL']}, self.store, budget=1.0)
        self.assertEqual(fetch(client, plan_requests({DAY: {'AAPL'}}, self.store), self.store, budget=1.0), 0.0)
        self.assertEqual(len(client.range_calls), 1)


class TestMinuteSource(StoreCase):
    def test_serves_stored_bars_and_records_misses(self):
        self.store.add(DAY, ['AAPL', 'GONE'], rth(vendor_frame('AAPL')))
        source = MinuteSource(self.store)
        self.assertEqual(len(source('AAPL', pd.Timestamp(DAY))), 3)
        self.assertIsNone(source('GONE', pd.Timestamp(DAY)))  # requested before, vendor had nothing: not a miss
        self.assertIsNone(source('BRK-B', pd.Timestamp(DAY)))
        self.assertEqual(source.wants, {DAY: {'BRK-B'}})

    def test_days_before_the_vendor_history_are_not_wanted(self):
        source = MinuteSource(self.store)
        self.assertIsNone(source('AAPL', pd.Timestamp(DATA_START) - pd.Timedelta(days=1)))
        self.assertEqual(source.wants, {})
        source('AAPL', pd.Timestamp(DATA_START))
        self.assertEqual(source.wants, {DATA_START: {'AAPL'}})
