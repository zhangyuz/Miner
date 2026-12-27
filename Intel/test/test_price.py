"""WP5.2 basket weights and price confirmation (synthetic bars in the per-test database)."""
import random
import unittest
from datetime import date, datetime, timedelta

from intel.config import DEFAULTS, load_settings, save_overrides
from intel.contracts import BasketMember, Theme, ThemeMetric
from intel.scoring.price import (Bar, ForwardExcess, bars_needed, basket_weights, confirm_from_bars, forward_excess,
                                 forward_excess_from_bars, load_bars, load_bars_after, price_confirmation)

from _intel_testdb import IntelDbTestCase

CAP = DEFAULTS.theme.basket_max_weight


DAILY = 'ticker_daily_info'


def weekdays(start: date, n: int) -> list[date]:
    out, day = [], start
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def ymd(day: date) -> str:
    return day.strftime('%Y%m%d')


def insert_bars(db, ticker, days, closes, volumes=None, interval='1d', hour='00', splits=None):
    volumes = volumes if volumes is not None else [1e6] * len(days)
    splits = splits if splits is not None else [0.0] * len(days)
    db[DAILY].insert_many([
        {'ticker': ticker, 'interval': interval,
         'trade_date': day.strftime('%Y,%m,%d,') + hour + ',00,00,000000',
         'open': c, 'high': c, 'low': c, 'close': c, 'volume': v, 'stock_splits': k}
        for day, c, v, k in zip(days, closes, volumes, splits)])


def insert_calendar(db, days, is_open=True, country='us', exchange='XNYS'):
    db['trade_calendar'].insert_many([{'country': country, 'exchange': exchange, 'cal_date': ymd(d),
                                       'is_open': is_open} for d in days])


def drop_bar(db, ticker, day):
    db['ticker_daily_info'].delete_many({'ticker': ticker, 'trade_date': {'$regex': day.strftime('^%Y,%m,%d')}})


def _sums(members):
    return sum(m.weight for m in members)


class BasketWeightsTest(unittest.TestCase):
    def test_proportional_when_cap_not_binding(self):
        counts = {f'T{i}': 3 for i in range(10)}
        members = basket_weights(counts, max_weight=CAP)
        self.assertEqual(len(members), 10)
        for m in members:
            self.assertAlmostEqual(m.weight, 0.1)
        self.assertAlmostEqual(_sums(members), 1.0)

    def test_cap_redistributes(self):
        counts = {'A': 50, 'B': 10, 'C': 10, 'D': 10, 'E': 10, 'F': 10}
        weights = {m.symbol: m.weight for m in basket_weights(counts, max_weight=CAP)}
        self.assertEqual(weights['A'], 0.25)
        for sym in 'BCDEF':
            self.assertAlmostEqual(weights[sym], 0.15)
        self.assertAlmostEqual(sum(weights.values()), 1.0)

    def test_cap_cascades(self):
        counts = {'A': 40, 'B': 30, 'C': 10, 'D': 10, 'E': 10}
        weights = {m.symbol: m.weight for m in basket_weights(counts, max_weight=CAP)}
        self.assertEqual(weights['A'], 0.25)
        self.assertEqual(weights['B'], 0.25)
        for sym in 'CDE':
            self.assertAlmostEqual(weights[sym], 1 / 6)
        self.assertAlmostEqual(sum(weights.values()), 1.0)

    def test_small_basket_sums_below_one(self):
        members = basket_weights({'A': 3, 'B': 1}, max_weight=CAP)
        self.assertEqual([(m.symbol, m.weight) for m in members], [('A', 0.25), ('B', 0.25)])
        self.assertAlmostEqual(_sums(members), 0.5)

    def test_deterministic_order(self):
        counts = {'MU': 5, 'AMD': 9, 'NVDA': 9, 'TSM': 2, 'AVGO': 5, 'INTC': 1}
        expected = basket_weights(counts, max_weight=CAP)
        rng = random.Random(7)
        for _ in range(5):
            keys = list(counts)
            rng.shuffle(keys)
            self.assertEqual(basket_weights({k: counts[k] for k in keys}, max_weight=CAP), expected)
        order = [(-m.weight, m.symbol) for m in expected]
        self.assertEqual(order, sorted(order))
        self.assertEqual([m.symbol for m in expected][:2], ['AMD', 'NVDA'])

    def test_bad_counts_dropped_and_symbols_merged(self):
        counts = {'$nvda': 2, 'NVDA': 2, 'ZERO': 0, 'NEG': -1, 'NAN': float('nan'),
                  'INF': float('inf'), 'AMD': 4, 'MU': 4, 'TSM': 4}
        members = basket_weights(counts, max_weight=CAP)
        self.assertEqual(sorted(m.symbol for m in members), ['AMD', 'MU', 'NVDA', 'TSM'])
        for m in members:
            self.assertAlmostEqual(m.weight, 0.25)

    def test_max_members_keeps_top(self):
        counts = {'A': 9, 'B': 5, 'C': 5, 'D': 5, 'E': 1}
        members = basket_weights(counts, max_weight=CAP, max_members=3)
        self.assertEqual(sorted(m.symbol for m in members), ['A', 'B', 'C'])
        self.assertAlmostEqual(_sums(members), 0.75)

    def test_min_members_returns_empty(self):
        self.assertEqual(basket_weights({'A': 1, 'B': 1}, max_weight=CAP, min_members=3), [])
        self.assertEqual(basket_weights({}, max_weight=CAP), [])
        self.assertEqual(basket_weights({'A': 0}, max_weight=CAP), [])

    def test_output_valid_for_theme(self):
        rng = random.Random(11)
        for n in range(1, 25):
            counts = {f'S{i}': rng.choice([1, 1, 2, 3, 50, 0.5]) for i in range(n)}
            members = basket_weights(counts, max_weight=CAP)
            self.assertTrue(all(0 < m.weight <= CAP for m in members))
            self.assertLessEqual(_sums(members), 1.0 + 1e-9)
            if n >= 4:
                self.assertAlmostEqual(_sums(members), 1.0)
            now = datetime(2026, 12, 11)
            Theme(theme_id='th_0123456789ab', name_zh='主题', name_en='Theme', basket=members,
                  first_seen=now, last_active=now)


class PriceCfgTest(IntelDbTestCase):
    def test_price_cfg_defaults_and_override(self):
        cfg = DEFAULTS.price
        self.assertEqual((cfg.benchmark, cfg.short_window, cfg.long_window, cfg.change_lag),
                         ('SPY', 5, 20, 5))
        self.assertEqual((cfg.ma_short, cfg.ma_long, cfg.volume_recent, cfg.volume_baseline),
                         (20, 50, 5, 50))
        save_overrides(self.db, {'price': {'change_lag': 10}})
        self.assertEqual(load_settings(self.db).price.change_lag, 10)
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'price': {'rs_basis': 'median'}})
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'price': {'min_coverage': 0}})
        self.assertEqual(save_overrides(self.db, {'price': {'benchmark': ' $qqq'}}).price.benchmark, 'QQQ')
        for bad in ({'short_window': 20}, {'ma_short': 50}, {'long_window': 3},
                    {'benchmark': 'not a symbol'}, {'basket_min_members': 11},
                    {'basket_min_members': 4, 'basket_max_members': 3}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                save_overrides(self.db, {'price': bad})


DAYS = weekdays(date(2026, 8, 3), 80)


class LoadBarsTest(IntelDbTestCase):
    def test_never_returns_bar_after_as_of(self):
        insert_bars(self.db, 'AAA', DAYS[:60], [10.0 + i for i in range(60)])
        as_of = DAYS[54]
        # a later bar stored with a non-midnight time still belongs to its later date
        self.db[DAILY].update_one({'ticker': 'AAA', 'trade_date': DAYS[55].strftime('%Y,%m,%d,00,00,00,000000')},
                                  {'$set': {'trade_date': DAYS[55].strftime('%Y,%m,%d,16,00,00,000000')}})
        bars = load_bars(self.db, ['AAA'], ymd(as_of), 500)['AAA']
        self.assertEqual(len(bars), 55)
        self.assertEqual(bars[-1], Bar(date=ymd(as_of), close=64.0, volume=1e6))
        self.assertTrue(all(b.date <= ymd(as_of) for b in bars))

    def test_returns_newest_count_ascending(self):
        insert_bars(self.db, 'AAA', DAYS[:30], [float(i + 1) for i in range(30)])
        insert_bars(self.db, 'BBB', DAYS[:3], [5.0, 6.0, 7.0])
        out = load_bars(self.db, ['AAA', 'BBB', 'NONE'], ymd(DAYS[29]), 10)
        self.assertEqual(sorted(out), ['AAA', 'BBB'])
        self.assertEqual([b.close for b in out['AAA']], [float(i) for i in range(21, 31)])
        self.assertEqual([b.date for b in out['AAA']], [ymd(d) for d in DAYS[20:30]])
        self.assertEqual(len(out['BBB']), 3)

    def test_skips_other_intervals_and_bad_rows(self):
        insert_bars(self.db, 'AAA', DAYS[:5], [1.0, 2.0, 3.0, 4.0, 5.0],
                    volumes=[1.0, float('nan'), 3.0, 4.0, 5.0])
        insert_bars(self.db, 'AAA', DAYS[5:6], [99.0], interval='1wk')
        self.db[DAILY].update_one({'ticker': 'AAA', 'close': 3.0}, {'$set': {'close': 0.0}})
        self.db[DAILY].update_one({'ticker': 'AAA', 'close': 4.0}, {'$unset': {'close': 1}})
        self.db[DAILY].insert_one({'ticker': 'AAA', 'interval': '1d', 'trade_date': 'garbage', 'close': 7.0})
        bars = load_bars(self.db, ['AAA'], ymd(DAYS[10]), 50)['AAA']
        self.assertEqual([(b.close, b.volume) for b in bars], [(1.0, 1.0), (2.0, None), (5.0, 5.0)])

    def test_invalid_rows_do_not_count_against_the_limit(self):
        insert_bars(self.db, 'AAA', DAYS[:10], [float(i) + 1 for i in range(10)])
        # a second, broken row on the newest date sorts first (later stored time)
        self.db[DAILY].insert_one({'ticker': 'AAA', 'interval': '1d', 'close': None,
                                   'trade_date': DAYS[9].strftime('%Y,%m,%d,16,00,00,000000')})
        self.db[DAILY].update_one({'ticker': 'AAA', 'close': 8.0}, {'$set': {'close': 0.0}})
        newest = load_bars(self.db, ['AAA'], ymd(DAYS[9]), 1)['AAA']
        self.assertEqual(newest, [Bar(date=ymd(DAYS[9]), close=10.0, volume=1e6, split=0.0)])
        five = load_bars(self.db, ['AAA'], ymd(DAYS[9]), 5)['AAA']
        self.assertEqual([b.close for b in five], [5.0, 6.0, 7.0, 9.0, 10.0])
        after = load_bars_after(self.db, ['AAA'], ymd(DAYS[5]), 3)['AAA']
        self.assertEqual([b.close for b in after], [7.0, 9.0, 10.0])

    def test_after_is_strict(self):
        insert_bars(self.db, 'AAA', DAYS[:10], [float(i) + 1 for i in range(10)])
        bars = load_bars_after(self.db, ['AAA'], ymd(DAYS[4]), 3)['AAA']
        self.assertEqual([b.date for b in bars], [ymd(d) for d in DAYS[5:8]])
        self.assertEqual(load_bars_after(self.db, ['AAA'], ymd(DAYS[9]), 3), {})

    def test_bad_trade_date_raises(self):
        for bad in ('2026-12-11', '20261311', '2026121', 20261211):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                load_bars(self.db, ['AAA'], bad, 5)


METRIC_FIELDS = {'rs_spy_5d', 'rs_spy_20d', 'rs_change', 'pct_above_ma20', 'pct_above_ma50',
                 'volume_ratio'}
AS_OF = 69                      # index into DAYS; 70 bars up to and including as_of


def growth(start: float, rate: float, n: int) -> list[float]:
    return [start * (1 + rate) ** i for i in range(n)]


def members(**weights) -> list[BasketMember]:
    return [BasketMember(symbol=sym, weight=w) for sym, w in weights.items()]


class PriceConfirmationTest(IntelDbTestCase):
    cfg = DEFAULTS.price

    def confirm(self, basket, as_of=AS_OF, cfg=None):
        return price_confirmation(self.db, basket, ymd(DAYS[as_of]), cfg or self.cfg)

    def test_known_values(self):
        insert_bars(self.db, 'SPY', DAYS[:70], [100.0] * 70)
        insert_bars(self.db, 'AAA', DAYS[:70], growth(50.0, 0.01, 70))
        insert_bars(self.db, 'BBB', DAYS[:70], [20.0] * 70)
        res = self.confirm(members(AAA=0.25, BBB=0.25))
        self.assertEqual(res.bar_date, ymd(DAYS[AS_OF]))
        self.assertEqual(res.members, 2)
        self.assertEqual(res.spy_ret, {5: 0.0, 20: 0.0})
        self.assertAlmostEqual(res.ret_eq[5], (1.01 ** 5 - 1) / 2)
        self.assertAlmostEqual(res.ret_w[20], (1.01 ** 20 - 1) / 2)
        self.assertAlmostEqual(res.rs_spy_5d, (1.01 ** 5 - 1) / 2)
        self.assertAlmostEqual(res.rs_spy_20d, (1.01 ** 20 - 1) / 2)
        self.assertAlmostEqual(res.rs_change, 0.0)
        self.assertEqual(res.pct_above_ma20, 0.5)     # BBB at its MA is not above it
        self.assertEqual(res.pct_above_ma50, 0.5)
        self.assertEqual(res.volume_ratio, 1.0)
        self.assertEqual(res.excluded, {})
        self.assertEqual(res.used, dict.fromkeys(METRIC_FIELDS, 2))

    def test_rs_change_detects_turn(self):
        insert_bars(self.db, 'SPY', DAYS[:70], growth(100.0, 0.001, 70))
        insert_bars(self.db, 'AAA', DAYS[:70], [10.0] * 65 + growth(10.0 * 1.02, 0.02, 5))
        res = self.confirm(members(AAA=0.25))
        jump = 1.02 ** 5 - 1
        self.assertAlmostEqual(res.rs_spy_5d, jump - (1.001 ** 5 - 1))
        self.assertAlmostEqual(res.rs_spy_20d, jump - (1.001 ** 20 - 1))
        self.assertAlmostEqual(res.rs_change, jump)   # RS_20 then = -SPY_20, now = jump - SPY_20

    def test_ma20_and_ma50_disagree(self):
        # MA20 = 102.5 (close 110 above), MA50 = 119.0 (below); 130 avoids a 3:2 split-like jump
        closes = [100.0] * 20 + [130.0] * 30 + [100.0] * 15 + [110.0] * 5
        insert_bars(self.db, 'SPY', DAYS[:70], [100.0] * 70)
        insert_bars(self.db, 'AAA', DAYS[:70], closes)
        res = self.confirm(members(AAA=0.25))
        self.assertEqual((res.pct_above_ma20, res.pct_above_ma50), (1.0, 0.0))

    def test_ma_window_is_exactly_l_bars(self):
        # close 101 is above the mean of the last 20 closes (100.05) but equals the mean of 21 (101)
        closes = [120.0] * 50 + [100.0] * 19 + [101.0]
        insert_bars(self.db, 'SPY', DAYS[:70], [100.0] * 70)
        insert_bars(self.db, 'AAA', DAYS[:70], closes)
        self.assertEqual(self.confirm(members(AAA=0.25)).pct_above_ma20, 1.0)

    def test_rs_change_lag_is_exact(self):
        # +10% on the bar 6 sessions back (t[-6]): inside both 20-day windows, so no change;
        # a lag of 6 would leave it out of the earlier window and report +0.10
        closes = [10.0] * 64 + [11.0] * 6
        insert_bars(self.db, 'SPY', DAYS[:70], [100.0] * 70)
        insert_bars(self.db, 'AAA', DAYS[:70], closes)
        res = self.confirm(members(AAA=0.25))
        self.assertAlmostEqual(res.rs_spy_20d, 0.1)
        self.assertAlmostEqual(res.rs_change, 0.0)
        self.assertAlmostEqual(res.rs_spy_5d, 0.0)       # t[-6] -> t0 excludes the jump

    def _seed_flat_plus(self, sym, closes, splits=None):
        insert_bars(self.db, 'SPY', DAYS[:70], [100.0] * 70)
        insert_bars(self.db, 'BBB', DAYS[:70], growth(20.0, 0.002, 70))
        insert_bars(self.db, sym, DAYS[:70], closes, splits=splits)
        return self.confirm(members(**{sym: 0.25, 'BBB': 0.25}))

    def test_unadjusted_forward_split_excluded(self):
        # 2:1 split left unadjusted: a flat stock would show rs_spy_5d -0.5 and volume_ratio 1.6
        res = self._seed_flat_plus('AAA', [20.0] * 66 + [10.0] * 4)
        self.assertEqual(res.excluded, {'AAA': 'suspect_split'})
        self.assertEqual(res.used['rs_spy_5d'], 1)
        self.assertAlmostEqual(res.rs_spy_5d, 1.002 ** 5 - 1)

    def test_unadjusted_reverse_split_excluded(self):
        # LXP-style 1:5 reverse split: close 9.49 -> 47.89 (x5.05)
        res = self._seed_flat_plus('LXP', [9.49] * 66 + [47.89] * 4)
        self.assertEqual(res.excluded, {'LXP': 'suspect_split'})

    def test_recorded_split_far_from_ratio_excluded(self):
        # SST-style 1:10 with x10.94 (9% off 10): only the recorded stock_splits field catches it
        splits = [0.0] * 66 + [0.1] + [0.0] * 3
        res = self._seed_flat_plus('SST', [0.3802] * 66 + [4.16] * 4, splits=splits)
        self.assertEqual(res.excluded, {'SST': 'suspect_split'})

    def test_adjusted_split_day_kept(self):
        splits = [0.0] * 66 + [2.0] + [0.0] * 3        # recorded, but history was adjusted
        res = self._seed_flat_plus('AAA', [10.0] * 70, splits=splits)
        self.assertEqual(res.excluded, {})

    def test_genuine_crash_kept(self):
        res = self._seed_flat_plus('AAA', [10.0] * 66 + [7.0] * 4)   # -30% in one day
        self.assertEqual(res.excluded, {})
        self.assertAlmostEqual(res.ret_eq[5], (-0.3 + 1.002 ** 5 - 1) / 2)

    def test_plus_50_and_minus_33_percent_days_kept(self):
        # earnings-sized moves that sit on 3:2 / 4:3 ratios are common in small-cap theme baskets
        res = self._seed_flat_plus('AAA', [10.0] * 60 + [15.0] * 5 + [10.0] * 5)
        self.assertEqual(res.excluded, {})

    def test_split_before_the_bars_used_is_ignored(self):
        closes = [20.0] * 10 + [10.0] * 60               # jump 60 bars back, outside 55 used
        res = self._seed_flat_plus('AAA', closes)
        self.assertEqual(res.excluded, {})

    def test_volume_ratio_median(self):
        insert_bars(self.db, 'SPY', DAYS[:70], [100.0] * 70)
        for sym, recent in (('AAA', 2e6), ('BBB', 3e6), ('CCC', 1e6)):
            insert_bars(self.db, sym, DAYS[:70], [10.0] * 70, volumes=[1e6] * 65 + [recent] * 5)
        res = self.confirm(members(AAA=0.25, BBB=0.25, CCC=0.25))
        # median of 2, 3, 1; a baseline overlapping the recent window would give AAA 2 / 1.1
        self.assertEqual(res.volume_ratio, 2.0)

    def _seed_with_future(self):
        insert_bars(self.db, 'SPY', DAYS[:70], growth(100.0, 0.002, 70))
        insert_bars(self.db, 'AAA', DAYS[:70], growth(50.0, 0.01, 70), volumes=[1e6] * 70)
        insert_bars(self.db, 'BBB', DAYS[:70], growth(20.0, -0.004, 70), volumes=[2e6] * 70)

    def test_future_bars_do_not_change_result(self):
        self._seed_with_future()
        basket = members(AAA=0.25, BBB=0.2)
        before = self.confirm(basket)
        for sym in ('SPY', 'AAA', 'BBB'):
            insert_bars(self.db, sym, DAYS[70:], [1e5 if sym == 'SPY' else 1.0] * 10,
                        volumes=[9e12] * 10)
        after = self.confirm(basket)
        self.assertEqual(after, before)
        self.assertEqual(after.bar_date, ymd(DAYS[AS_OF]))
        # the pure function drops future bars handed to it as well
        everything = load_bars(self.db, ['SPY', 'AAA', 'BBB'], ymd(DAYS[-1]), 500)
        self.assertEqual(len(everything['SPY']), 80)
        self.assertEqual(confirm_from_bars(basket, everything, ymd(DAYS[AS_OF]), self.cfg), before)

    def _seed_missing(self):
        insert_bars(self.db, 'SPY', DAYS[:70], [100.0] * 70)
        insert_bars(self.db, 'AAA', DAYS[:70], growth(50.0, 0.01, 70))
        insert_bars(self.db, 'CCC', DAYS[:68], [10.0] * 68)                 # stale: 2 sessions behind
        insert_bars(self.db, 'DDD', DAYS[60:70], growth(10.0, 0.02, 10))   # new listing
        return members(AAA=0.25, BBB=0.25, CCC=0.25, DDD=0.25)              # BBB: no bars at all

    def test_missing_members_excluded_and_counted(self):
        basket = self._seed_missing()
        cfg = self.cfg.model_copy(update={'min_coverage': 0.25})
        res = self.confirm(basket, cfg=cfg)
        self.assertEqual(res.excluded, {'BBB': 'no_bars', 'CCC': 'stale', 'DDD': 'short_history'})
        self.assertEqual(res.used, {'rs_spy_5d': 2, 'rs_spy_20d': 1, 'rs_change': 1,
                                    'pct_above_ma20': 1, 'pct_above_ma50': 1, 'volume_ratio': 1})
        self.assertAlmostEqual(res.rs_spy_5d, ((1.01 ** 5 - 1) + (1.02 ** 5 - 1)) / 2)
        self.assertAlmostEqual(res.rs_spy_20d, 1.01 ** 20 - 1)
        self.assertEqual(res.pct_above_ma50, 1.0)

    def test_coverage_guard(self):
        res = self.confirm(self._seed_missing())       # default min_coverage 0.5 of 4 members
        self.assertIsNotNone(res.rs_spy_5d)            # 2 of 4
        self.assertIsNotNone(res.ret_eq[5])
        for name in ('rs_spy_20d', 'rs_change', 'pct_above_ma20', 'pct_above_ma50', 'volume_ratio'):
            self.assertIsNone(getattr(res, name), name)  # 1 of 4
        self.assertIsNone(res.ret_eq[20])
        self.assertIsNone(res.ret_w[20])
        self.assertEqual(res.spy_ret[20], 0.0)

    def test_no_benchmark_bars(self):
        insert_bars(self.db, 'AAA', DAYS[:70], growth(50.0, 0.01, 70))
        res = self.confirm(members(AAA=0.25))
        self.assertIsNone(res.bar_date)
        self.assertEqual(res.metric_fields(), dict.fromkeys(METRIC_FIELDS))

    def test_empty_basket(self):
        insert_bars(self.db, 'SPY', DAYS[:70], [100.0] * 70)
        res = self.confirm([])
        self.assertEqual((res.members, res.bar_date), (0, ymd(DAYS[AS_OF])))
        self.assertEqual(res.metric_fields(), dict.fromkeys(METRIC_FIELDS))

    def test_short_benchmark_history_leaves_long_indicators_empty(self):
        insert_bars(self.db, 'SPY', DAYS[60:70], [100.0] * 10)
        insert_bars(self.db, 'AAA', DAYS[:70], growth(50.0, 0.01, 70))
        res = self.confirm(members(AAA=0.25))
        self.assertIsNotNone(res.rs_spy_5d)
        self.assertIsNone(res.rs_spy_20d)
        self.assertIsNone(res.rs_change)
        self.assertEqual(res.pct_above_ma50, 1.0)       # member history is its own
        self.assertEqual(res.excluded, {})              # not the member's fault

    def test_member_ahead_of_benchmark_is_cut_to_benchmark_date(self):
        insert_bars(self.db, 'SPY', DAYS[:69], [100.0] * 69)         # SPY not updated for as_of yet
        insert_bars(self.db, 'AAA', DAYS[:70], growth(50.0, 0.01, 70))
        res = self.confirm(members(AAA=0.25))
        self.assertEqual(res.bar_date, ymd(DAYS[AS_OF - 1]))
        self.assertEqual(res.excluded, {})
        self.assertAlmostEqual(res.rs_spy_5d, 1.01 ** 5 - 1)

    def test_weekend_as_of_uses_friday(self):
        self._seed_with_future()
        friday = max(i for i in range(AS_OF + 1) if DAYS[i].weekday() == 4)
        basket = members(AAA=0.25, BBB=0.25)
        saturday = ymd(DAYS[friday] + timedelta(days=1))
        res = price_confirmation(self.db, basket, saturday, self.cfg)
        self.assertEqual(res.bar_date, ymd(DAYS[friday]))
        self.assertEqual(res.as_of, saturday)
        self.assertEqual(res.metric_fields(), self.confirm(basket, as_of=friday).metric_fields())

    def test_equal_basis(self):
        insert_bars(self.db, 'SPY', DAYS[:70], [100.0] * 70)
        insert_bars(self.db, 'AAA', DAYS[:70], growth(50.0, 0.01, 70))
        insert_bars(self.db, 'BBB', DAYS[:70], [20.0] * 70)
        basket = members(AAA=0.25, BBB=0.1)
        r5 = 1.01 ** 5 - 1
        weighted = self.confirm(basket)
        self.assertAlmostEqual(weighted.ret_w[5], 0.25 * r5 / 0.35)
        self.assertAlmostEqual(weighted.ret_eq[5], r5 / 2)
        self.assertAlmostEqual(weighted.rs_spy_5d, 0.25 * r5 / 0.35)
        equal = self.confirm(basket, cfg=self.cfg.model_copy(update={'rs_basis': 'equal'}))
        self.assertAlmostEqual(equal.rs_spy_5d, r5 / 2)

    def test_settings_come_from_db_when_cfg_omitted(self):
        self._seed_with_future()
        save_overrides(self.db, {'price': {'short_window': 3}})
        res = price_confirmation(self.db, members(AAA=0.25), ymd(DAYS[AS_OF]))
        self.assertEqual(sorted(res.ret_w), [3, 20])

    def test_metric_fields_fit_theme_metric(self):
        self._seed_with_future()
        fields = self.confirm(members(AAA=0.25, BBB=0.25)).metric_fields()
        self.assertEqual(set(fields), METRIC_FIELDS)
        self.assertTrue(all(isinstance(v, float) for v in fields.values()))
        metric = ThemeMetric(theme_id='th_0123456789ab', period='day', ts=datetime(2026, 11, 6),
                             **fields)
        self.assertEqual(metric.rs_spy_20d, fields['rs_spy_20d'])

    def test_bars_needed_covers_every_window(self):
        self.assertEqual(bars_needed(self.cfg), 55)
        cfg = self.cfg.model_copy(update={'long_window': 60, 'change_lag': 10})
        self.assertEqual(bars_needed(cfg), 71)


class ForwardExcessTest(IntelDbTestCase):
    cfg = DEFAULTS.price
    CALL = 40

    def seed(self, upto: int):
        insert_bars(self.db, 'SPY', DAYS[:upto], growth(100.0, 0.005, upto))
        insert_bars(self.db, 'AAA', DAYS[:upto], growth(50.0, 0.01, upto))
        insert_bars(self.db, 'BBB', DAYS[:upto], [20.0] * upto)

    def grade(self, basket, horizon=5, call=None, cfg=None) -> ForwardExcess:
        call = call if call is not None else ymd(DAYS[self.CALL])
        return forward_excess(self.db, basket, call, horizon, cfg or self.cfg)

    def excess(self, basket, horizon=5, call=None, cfg=None):
        return self.grade(basket, horizon, call, cfg).value

    def test_the_in_memory_core_matches_the_loaded_grade_on_a_longer_history(self):
        self.seed(self.CALL + 30)
        basket = members(AAA=0.25, BBB=0.25, ZZZ=0.25)
        history = {sym: [Bar(date=ymd(d), close=c, volume=1e6) for d, c in zip(DAYS, closes)]
                   for sym, closes in (('SPY', growth(100.0, 0.005, self.CALL + 30)),
                                       ('AAA', growth(50.0, 0.01, self.CALL + 30)),
                                       ('BBB', [20.0] * (self.CALL + 30)))}
        for horizon in (1, 5, 20):
            with self.subTest(horizon=horizon):
                self.assertEqual(forward_excess_from_bars(basket, history, ymd(DAYS[self.CALL]), horizon, self.cfg),
                                 self.grade(basket, horizon))
        self.assertIsNone(forward_excess_from_bars(basket, history, ymd(DAYS[self.CALL + 29]), 5, self.cfg).value)

    def test_result_reports_coverage(self):
        self.seed(self.CALL + 6)
        basket = members(AAA=0.25, BBB=0.25, ZZZ=0.25)
        res = self.grade(basket)
        self.assertEqual((res.members, res.used, res.excluded), (3, 2, {'ZZZ': 'no_bars'}))
        self.assertEqual((res.base_date, res.end_date), (ymd(DAYS[self.CALL]), ymd(DAYS[self.CALL + 5])))
        self.assertFalse(res.complete)                 # partial coverage: WP6.1 must not store it
        full = self.grade(members(AAA=0.25, BBB=0.25))
        self.assertTrue(full.complete)
        self.assertEqual(full.excluded, {})
        early = self.grade(basket, horizon=10)         # horizon not reached yet
        self.assertEqual((early.value, early.end_date, early.complete), (None, None, False))
        self.assertEqual(early.members, 3)

    def test_none_until_horizon_bars_exist(self):
        basket = members(AAA=0.25, BBB=0.25)
        self.seed(self.CALL + 5)                       # 4 sessions after the call date
        self.assertIsNone(self.excess(basket))
        insert_bars(self.db, 'SPY', DAYS[45:46], [100.0 * 1.005 ** 45])
        insert_bars(self.db, 'AAA', DAYS[45:46], [50.0 * 1.01 ** 45])
        insert_bars(self.db, 'BBB', DAYS[45:46], [20.0])
        self.assertAlmostEqual(self.excess(basket), (1.01 ** 5 - 1) / 2 - (1.005 ** 5 - 1))

    def test_a_missing_benchmark_bar_does_not_move_the_end(self):
        basket = members(AAA=0.25, BBB=0.25)
        self.seed(self.CALL + 9)
        whole = self.grade(basket)
        insert_calendar(self.db, DAYS[:self.CALL + 9])
        insert_calendar(self.db, [DAYS[self.CALL] + timedelta(days=n) for n in range(1, 9)
                                  if (DAYS[self.CALL] + timedelta(days=n)).weekday() >= 5], is_open=False)
        insert_calendar(self.db, [DAYS[self.CALL] + timedelta(days=n) for n in range(1, 9)], country='hk',
                        exchange='XHKG')
        drop_bar(self.db, 'SPY', DAYS[self.CALL + 3])
        self.assertEqual(self.grade(basket), whole)

    def test_no_value_while_the_benchmark_lacks_the_base_or_the_end_bar(self):
        basket = members(AAA=0.25, BBB=0.25)
        for lost in (self.CALL, self.CALL + 5):
            with self.subTest(lost=lost):
                self.db['ticker_daily_info'].delete_many({})
                self.db['trade_calendar'].delete_many({})
                self.seed(self.CALL + 9)
                insert_calendar(self.db, DAYS[:self.CALL + 9])
                whole = self.grade(basket)
                drop_bar(self.db, 'SPY', DAYS[lost])
                got = self.grade(basket)
                self.assertEqual((got.value, got.end_date, got.members), (None, None, 2))
                insert_bars(self.db, 'SPY', DAYS[lost:lost + 1], [100.0 * 1.005 ** lost])
                self.assertEqual(self.grade(basket), whole)

    def test_a_calendar_behind_the_bars_does_not_hide_sessions(self):
        basket = members(AAA=0.25, BBB=0.25)
        self.seed(self.CALL + 9)
        whole = self.grade(basket)
        for listed in (self.CALL - 3, self.CALL + 3):
            with self.subTest(listed=listed):
                self.db['trade_calendar'].delete_many({})
                insert_calendar(self.db, DAYS[:listed])
                self.assertEqual(self.grade(basket), whole)

    def test_value_and_ignores_bars_beyond_horizon(self):
        basket = members(AAA=0.25, BBB=0.25)
        self.seed(self.CALL + 6)
        first = self.excess(basket)
        insert_bars(self.db, 'AAA', DAYS[46:80], [1e6] * 34)
        insert_bars(self.db, 'SPY', DAYS[46:80], [1e-3] * 34)
        self.assertEqual(self.excess(basket), first)
        # BBB has no bar on the 20th session: excluded, AAA alone carries the basket (coverage 1/2)
        self.assertAlmostEqual(self.excess(basket, horizon=20),
                               (1e6 / (50.0 * 1.01 ** 40) - 1) - (1e-3 / (100.0 * 1.005 ** 40) - 1))

    def test_base_is_call_date_close(self):
        basket = members(AAA=0.25)
        self.seed(self.CALL + 6)
        first = self.excess(basket)
        self.db['ticker_daily_info'].update_many(
            {'trade_date': {'$lt': DAYS[self.CALL].strftime('%Y,%m,%d')}}, {'$mul': {'close': 7.0}})
        self.assertEqual(self.excess(basket), first)
        self.assertAlmostEqual(first, (1.01 ** 5 - 1) - (1.005 ** 5 - 1))

    def test_weekend_call_date_uses_friday_close(self):
        self.seed(70)
        friday = max(i for i in range(60) if DAYS[i].weekday() == 4)
        basket = members(AAA=0.25, BBB=0.25)
        saturday = ymd(DAYS[friday] + timedelta(days=1))
        self.assertEqual(self.excess(basket, call=saturday), self.excess(basket, call=ymd(DAYS[friday])))

    def test_member_without_bars_excluded_or_none_below_coverage(self):
        self.seed(self.CALL + 6)
        basket = members(AAA=0.25, BBB=0.25, ZZZ=0.25)
        self.assertAlmostEqual(self.excess(basket), (1.01 ** 5 - 1) / 2 - (1.005 ** 5 - 1))
        strict = self.cfg.model_copy(update={'min_coverage': 0.9})
        self.assertIsNone(self.excess(basket, cfg=strict))
        self.assertIsNone(self.excess([]))

    def test_split_inside_horizon_excluded(self):
        insert_bars(self.db, 'SPY', DAYS[:50], [100.0] * 50)
        insert_bars(self.db, 'AAA', DAYS[:50], [20.0] * 43 + [10.0] * 7)    # 2:1 on call + 3
        insert_bars(self.db, 'BBB', DAYS[:50], [20.0] * 50)
        res = self.grade(members(AAA=0.25, BBB=0.25))
        self.assertEqual((res.used, res.excluded), (1, {'AAA': 'suspect_split'}))
        self.assertEqual(res.value, 0.0)
        before = self.grade(members(AAA=0.25), call=ymd(DAYS[44]))          # jump before base
        self.assertEqual((before.used, before.value), (1, 0.0))

    def test_bad_horizon_raises(self):
        with self.assertRaises(ValueError):
            self.excess(members(AAA=0.25), horizon=0)


if __name__ == '__main__':
    unittest.main()
