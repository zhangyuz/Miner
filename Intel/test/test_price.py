import unittest
from datetime import date, timedelta

from intel.config import DEFAULTS, load_settings, save_overrides
from intel.contracts import BasketMember
from intel.scoring.price import (Bar, ForwardExcess, basket_weights, confirm_from_bars, forward_excess,
                                 forward_excess_from_bars, load_bars, price_confirmation)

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

    def test_min_members_returns_empty(self):
        self.assertEqual(basket_weights({'A': 1, 'B': 1}, max_weight=CAP, min_members=3), [])
        self.assertEqual(basket_weights({}, max_weight=CAP), [])
        self.assertEqual(basket_weights({'A': 0}, max_weight=CAP), [])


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

    def test_skips_other_intervals_and_bad_rows(self):
        insert_bars(self.db, 'AAA', DAYS[:5], [1.0, 2.0, 3.0, 4.0, 5.0],
                    volumes=[1.0, float('nan'), 3.0, 4.0, 5.0])
        insert_bars(self.db, 'AAA', DAYS[5:6], [99.0], interval='1wk')
        self.db[DAILY].update_one({'ticker': 'AAA', 'close': 3.0}, {'$set': {'close': 0.0}})
        self.db[DAILY].update_one({'ticker': 'AAA', 'close': 4.0}, {'$unset': {'close': 1}})
        self.db[DAILY].insert_one({'ticker': 'AAA', 'interval': '1d', 'trade_date': 'garbage', 'close': 7.0})
        bars = load_bars(self.db, ['AAA'], ymd(DAYS[10]), 50)['AAA']
        self.assertEqual([(b.close, b.volume) for b in bars], [(1.0, 1.0), (2.0, None), (5.0, 5.0)])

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

    def test_recorded_split_far_from_ratio_excluded(self):
        # SST-style 1:10 with x10.94 (9% off 10): only the recorded stock_splits field catches it
        splits = [0.0] * 66 + [0.1] + [0.0] * 3
        res = self._seed_flat_plus('SST', [0.3802] * 66 + [4.16] * 4, splits=splits)
        self.assertEqual(res.excluded, {'SST': 'suspect_split'})

    def test_adjusted_split_day_kept(self):
        splits = [0.0] * 66 + [2.0] + [0.0] * 3        # recorded, but history was adjusted
        res = self._seed_flat_plus('AAA', [10.0] * 70, splits=splits)
        self.assertEqual(res.excluded, {})

    def test_plus_50_and_minus_33_percent_days_kept(self):
        # earnings-sized moves that sit on 3:2 / 4:3 ratios are common in small-cap theme baskets
        res = self._seed_flat_plus('AAA', [10.0] * 60 + [15.0] * 5 + [10.0] * 5)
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
