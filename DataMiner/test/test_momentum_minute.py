"""Momentum breakout: local minute-bar store and budgeted Databento fetch. No network, no database."""
import tempfile
from datetime import date
from pathlib import Path
from unittest import TestCase

import pandas as pd
from dataminer.momentum._minute import (DATA_START, BudgetExceeded, MinuteSource, MinuteStore, VenueDaily, estimate, fetch,
                                       fetch_venue_daily, plan_requests, rth, to_vendor, volume_profile)
import numpy as np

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

    def test_empty_adds_keep_a_time_index(self):
        client = FakeClient({})
        fetch(client, {DAY: ['GONE1']}, self.store, budget=1.0)  # nothing resolves: stored empty
        self.store.add(DAY, ['AAPL'], rth(vendor_frame('AAPL')))
        fetch(client, {DAY: ['GONE2']}, self.store, budget=1.0)  # empty after real bars
        frame = MinuteStore(Path(self.tmp.name))._frame(DAY)
        self.assertEqual(str(frame.index.tz), 'America/New_York')
        self.assertEqual(len(frame), 3)

    def test_profile_skips_days_without_bars(self):
        fetch(FakeClient({}), {date(2024, 3, 4): ['GONE1']}, self.store, budget=1.0)
        self.store.add(DAY, ['AAPL'], rth(vendor_frame('AAPL')))
        self.assertEqual(len(volume_profile(self.store, DAY, date(2024, 3, 4))), 390)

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


def daily_vendor(symbol, days, volume):
    idx = pd.DatetimeIndex([pd.Timestamp(d, tz='UTC') for d in days], name='ts_event')
    return pd.DataFrame({'open': 1.0, 'high': 1.0, 'low': 1.0, 'close': 1.0, 'volume': volume, 'symbol': symbol},
                        index=idx)


class TestVenueDaily(StoreCase):
    def setUp(self):
        super().setUp()
        self.venue = VenueDaily(Path(self.tmp.name))
        days = pd.bdate_range('2024-01-01', periods=25)
        self.venue.add(['AAPL', 'GONE'], daily_vendor('AAPL', days, np.arange(1, 26) * 100.0))
        self.days = days

    def test_adv_is_the_mean_of_the_prior_sessions(self):
        self.assertEqual(self.venue.adv('AAPL', self.days[21].date()), np.mean(np.arange(2, 22) * 100.0))

    def test_adv_needs_enough_history(self):
        self.assertIsNone(self.venue.adv('AAPL', self.days[5].date()))
        self.assertIsNone(self.venue.adv('GONE', self.days[21].date()))

    def test_requested_and_reopen(self):
        again = VenueDaily(Path(self.tmp.name))
        self.assertEqual(again.requested(), {'AAPL', 'GONE'})
        self.assertIsNotNone(again.adv('AAPL', self.days[21].date()))

    def test_fetch_estimates_buys_missing_symbols_in_chunks(self):
        client = FakeClient({'MSFT': daily_vendor('MSFT', self.days, 5.0)})
        spent = fetch_venue_daily(client, ['AAPL', 'MSFT', 'GONE2'], date(2024, 1, 1), date(2024, 3, 1), self.venue,
                                  budget=1.0, chunk=1)
        self.assertAlmostEqual(spent, 0.01)  # AAPL already requested; GONE2 resolves to nothing
        self.assertEqual([c['symbols'] for c in client.range_calls], [['MSFT']])
        self.assertEqual(client.range_calls[0]['schema'], 'ohlcv-1d')
        self.assertTrue({'MSFT', 'GONE2'} <= self.venue.requested())
        self.assertEqual(self.venue.adv('MSFT', self.days[21].date()), 5.0)

    def test_creates_a_missing_root(self):
        venue = VenueDaily(Path(self.tmp.name) / 'x' / 'y')
        self.assertEqual(venue.requested(), set())

    def test_fetch_spending_exactly_the_budget_is_allowed(self):
        spent = fetch_venue_daily(FakeClient({}), ['X', 'Y'], date(2024, 1, 1), date(2024, 3, 1), self.venue,
                                  budget=0.02, chunk=5)
        self.assertAlmostEqual(spent, 0.02)

    def test_fetch_refuses_over_budget(self):
        with self.assertRaises(BudgetExceeded):
            fetch_venue_daily(FakeClient({}), ['X', 'Y'], date(2024, 1, 1), date(2024, 3, 1), self.venue,
                              budget=0.01, chunk=5)


class TestVolumeProfile(StoreCase):
    def test_median_cumulative_share_by_minute(self):
        for day, vols in ((date(2024, 3, 1), [10, 30, 60]), (date(2024, 3, 4), [20, 20, 60])):
            f = vendor_frame('AAPL', day, minutes=('09:30', '09:31', '15:59'))
            f['volume'] = vols
            self.store.add(day, ['AAPL'], rth(f))
        prof = volume_profile(self.store, date(2024, 3, 1), date(2024, 3, 4))
        self.assertEqual(len(prof), 390)
        self.assertAlmostEqual(prof[0], 0.15)  # median of 0.1 and 0.2
        self.assertAlmostEqual(prof[1], 0.4)
        self.assertAlmostEqual(prof[389], 1.0)
        self.assertAlmostEqual(prof[200], 0.4)  # minutes without bars carry the last share forward

    def test_profile_ignores_days_after_its_end(self):
        early, late = date(2024, 3, 1), date(2024, 3, 4)
        for day, vols in ((early, [10, 30, 60]), (late, [90, 5, 5])):
            f = vendor_frame('AAPL', day, minutes=('09:30', '09:31', '15:59'))
            f['volume'] = vols
            self.store.add(day, ['AAPL'], rth(f))
        self.assertAlmostEqual(volume_profile(self.store, early, early)[0], 0.1)  # the fold-local fit (cutoff early)
        self.assertAlmostEqual(volume_profile(self.store, early, late)[0], 0.5)

    def test_profile_ignores_the_venue_daily_file(self):
        self.store.add(DAY, ['AAPL'], rth(vendor_frame('AAPL')))
        VenueDaily(Path(self.tmp.name)).add(['AAPL'], daily_vendor('AAPL', pd.bdate_range('2024-01-01', periods=3), 1.0))
        self.assertEqual(len(volume_profile(self.store, DAY, DAY)), 390)

    def test_profile_skips_zero_volume_but_keeps_tiny_volume(self):
        day = date(2024, 3, 1)
        frames = []
        for sym, vols in (('A', [10, 30, 60]), ('B', [1, 0, 0]), ('C', [0, 0, 0])):
            f = vendor_frame(sym, day, minutes=('09:30', '09:31', '15:59'))
            f['volume'] = vols
            frames.append(rth(f))
        self.store.add(day, ['A', 'B', 'C'], pd.concat(frames))
        self.assertAlmostEqual(volume_profile(self.store, day, day)[0], 0.55)  # median of A 0.1 and B 1.0


class TestSourceRvol(StoreCase):
    def test_attaches_expected_cumulative_volume(self):
        days = pd.bdate_range('2024-01-01', periods=25)
        venue = VenueDaily(Path(self.tmp.name))
        venue.add(['AAPL'], daily_vendor('AAPL', days, 1000.0))
        day = days[22].date()
        self.store.add(day, ['AAPL'], rth(vendor_frame('AAPL', day)))
        profile = np.linspace(0.01, 1.0, 390)
        bars = MinuteSource(self.store, venue=venue, profile=profile)('AAPL', pd.Timestamp(day))
        np.testing.assert_allclose(bars.attrs['expected_cum'], 1000.0 * profile[[0, 1, 389]])
        self.assertNotIn('expected_cum', self.store.bars('AAPL', day).attrs)  # the store's frame is untouched

    def test_venue_without_profile_no_attrs(self):
        days = pd.bdate_range('2024-01-01', periods=25)
        venue = VenueDaily(Path(self.tmp.name))
        venue.add(['AAPL'], daily_vendor('AAPL', days, 1000.0))
        day = days[22].date()
        self.store.add(day, ['AAPL'], rth(vendor_frame('AAPL', day)))
        self.assertNotIn('expected_cum', MinuteSource(self.store, venue=venue)('AAPL', pd.Timestamp(day)).attrs)

    def test_no_baseline_no_attrs(self):
        self.store.add(DAY, ['AAPL'], rth(vendor_frame('AAPL')))
        venue = VenueDaily(Path(self.tmp.name))
        bars = MinuteSource(self.store, venue=venue, profile=np.ones(390))('AAPL', pd.Timestamp(DAY))
        self.assertNotIn('expected_cum', bars.attrs)


class TestSourceDigest(StoreCase):
    def source(self, root, volume=100.0, profile=None):
        store = MinuteStore(Path(root))
        f = vendor_frame('AAPL')
        f['volume'] = volume
        store.add(DAY, ['AAPL'], rth(f))
        venue = VenueDaily(Path(root))
        venue.add(['AAPL'], daily_vendor('AAPL', pd.bdate_range(end=DAY - pd.Timedelta(days=1), periods=20), 1000.0))
        return MinuteSource(store, venue=venue, profile=profile)

    def test_same_bars_any_order_same_digest(self):
        a = self.source(self.tmp.name)
        b = MinuteSource(a.store, venue=a.venue, profile=a.profile)
        a('AAPL', pd.Timestamp(DAY)); a('MSFT', pd.Timestamp(DAY))
        b('MSFT', pd.Timestamp(DAY)); b('AAPL', pd.Timestamp(DAY)); b('AAPL', pd.Timestamp(DAY))
        self.assertEqual(a.digest(), b.digest())

    def test_different_bars_different_digest(self):
        with tempfile.TemporaryDirectory() as other:
            a, b = self.source(self.tmp.name), self.source(other, volume=101.0)
            a('AAPL', pd.Timestamp(DAY)); b('AAPL', pd.Timestamp(DAY))
            self.assertNotEqual(a.digest(), b.digest())

    def test_rvol_baseline_is_part_of_the_digest(self):
        with tempfile.TemporaryDirectory() as other:
            a, b = self.source(self.tmp.name, profile=np.ones(390)), self.source(other, profile=np.full(390, 0.5))
            a('AAPL', pd.Timestamp(DAY)); b('AAPL', pd.Timestamp(DAY))
            self.assertNotEqual(a.digest(), b.digest())

    def test_a_later_purchase_changes_the_digest(self):
        a = self.source(self.tmp.name)
        a('MSFT', pd.Timestamp(DAY))
        before = a.digest()
        a.store.add(DAY, ['MSFT'], rth(vendor_frame('MSFT')))
        b = MinuteSource(a.store)
        b('MSFT', pd.Timestamp(DAY))
        self.assertNotEqual(before, b.digest())


class TestDigestTimes(StoreCase):
    def test_bar_times_are_part_of_the_digest(self):
        early = vendor_frame('AAPL', DAY, minutes=('09:30', '09:31', '09:32'))
        late = vendor_frame('AAPL', DAY, minutes=('10:30', '10:31', '10:32'))
        assert early.reset_index(drop=True).equals(late.reset_index(drop=True))  # only the times differ
        digests = []
        for frame in (early, late):
            with tempfile.TemporaryDirectory() as root:
                store = MinuteStore(Path(root))
                store.add(DAY, ['AAPL'], rth(frame))
                source = MinuteSource(store)
                source('AAPL', pd.Timestamp(DAY))
                digests.append(source.digest())
        self.assertNotEqual(*digests)


class TestMergeWants(TestCase):
    def test_union_per_day(self):
        from dataminer.momentum._minute import merge_wants
        a, b = MinuteSource(None), MinuteSource(None)
        a.wants = {date(2024, 3, 1): {'AAPL'}, date(2024, 3, 4): {'MSFT'}}
        b.wants = {date(2024, 3, 1): {'NVDA', 'AAPL'}}
        self.assertEqual(merge_wants(a, b), {date(2024, 3, 1): {'AAPL', 'NVDA'}, date(2024, 3, 4): {'MSFT'}})
        self.assertEqual(merge_wants(), {})
        self.assertEqual(a.wants[date(2024, 3, 1)], {'AAPL'})  # sources untouched


class CountingClient(FakeClient):
    """FakeClient that records the most calls in flight at once (each call waits a little)."""

    def __init__(self, frames):
        super().__init__(frames)
        import threading
        self.lock, self.now, self.peak = threading.Lock(), 0, 0

    def _enter(self):
        import time
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)
        time.sleep(0.05)
        with self.lock:
            self.now -= 1

    def get_cost(self, **kw):
        self._enter()
        return super().get_cost(**kw)

    def get_range(self, **kw):
        self._enter()
        return super().get_range(**kw)


class TestConcurrentFetch(StoreCase):
    DAYS = [date(2024, 3, d) for d in (4, 5, 6, 7, 8, 11, 12, 13)]

    def test_days_are_requested_concurrently_and_all_stored(self):
        client = CountingClient({'AAPL': vendor_frame('AAPL')})
        plan = {d: ['AAPL'] for d in self.DAYS}
        self.assertAlmostEqual(fetch(client, plan, self.store, budget=1.0, workers=8), 0.08)
        self.assertGreater(client.peak, 1)
        self.assertEqual(len(client.range_calls), 8)
        self.assertTrue(all(self.store.requested(d) == {'AAPL'} for d in self.DAYS))

    def test_a_failed_day_keeps_every_other_paid_day(self):
        class FailsFirst(FakeClient):
            def get_range(self, **kw):
                if kw['start'].startswith('2024-03-04'):
                    raise RuntimeError('network')
                return super().get_range(**kw)
        plan = {d: ['AAPL'] for d in self.DAYS}
        with self.assertRaisesRegex(RuntimeError, 'network'):
            fetch(FailsFirst({'AAPL': vendor_frame('AAPL')}), plan, self.store, budget=1.0, workers=4)
        self.assertEqual(self.store.requested(self.DAYS[0]), set())
        self.assertTrue(all(self.store.requested(d) == {'AAPL'} for d in self.DAYS[1:]))  # paid: never re-bought

    def test_estimate_is_not_repeated_when_given(self):
        client = FakeClient({'AAPL': vendor_frame('AAPL')})
        plan = {d: ['AAPL'] for d in self.DAYS[:3]}
        costs = estimate(client, plan, workers=4)
        self.assertEqual(len(client.cost_calls), 3)
        fetch(client, plan, self.store, budget=1.0, costs=costs)
        self.assertEqual(len(client.cost_calls), 3)  # fetch reused the estimate
        self.assertEqual(len(client.range_calls), 3)
