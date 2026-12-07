import unittest

import numpy as np
import pandas as pd

from dataminer.pit._overlay import a_fill_rate, cost_from_dv, decide_all, gate, momentum, month_ends, strategy, verdict
from dataminer.pit._portfolio import Book, Position

DAYS = list(pd.bdate_range('2019-01-01', periods=320))
T, N = len(DAYS), 5


def panel(scale=None):
    """Name j grows at j/1000 per day, so the momentum order is 4 > 3 > 2 > 1 > 0."""
    c = 10 * np.exp(np.outer(np.arange(T), np.arange(N) / 1000.0))
    if scale is not None:
        c = c * scale
    z = np.zeros((T, N), bool)
    return {'close': c, 'member': ~z, 'signal': z.copy(), 'stop': c * 0.9, 'regime_on': np.ones(T, bool),
            'ema20': c * 0.95, 'rs': np.tile(np.arange(N, dtype=float), (T, 1))}


ME = max(month_ends(DAYS))


def orders(name, p, t=ME, book=None, n=2):
    return strategy(name, p['close'], p['member'], p['signal'], p['stop'], p['regime_on'], DAYS, n=n,
                    ema20=p['ema20'], rs=p['rs'])(t, book or Book())


def weights(os):
    return {o.sid: o.weight for o in os}


class TestBasics(unittest.TestCase):
    def test_momentum_skips_last_month(self):
        c = np.arange(1.0, 301.0)[:, None]
        s = momentum(c)
        self.assertTrue(np.isnan(s[250, 0]))
        self.assertAlmostEqual(s[299, 0], c[278, 0] / c[47, 0] - 1)

    def test_month_ends(self):
        me = month_ends(DAYS)
        self.assertIn(DAYS.index(pd.Timestamp('2019-01-31')), me)
        self.assertNotIn(DAYS.index(pd.Timestamp('2019-01-30')), me)
        self.assertNotIn(T - 1, me)


class TestRotation(unittest.TestCase):
    def test_b0_holds_top_n_equal_weight(self):
        self.assertEqual(weights(orders('B0', panel())), {4: 0.5, 3: 0.5})

    def test_no_orders_off_month_end(self):
        self.assertEqual(orders('B0', panel(), t=ME - 1), [])

    def test_regime_off_goes_to_cash(self):
        p = panel()
        p['regime_on'][:] = False
        book = Book(positions={4: Position(1.0, 1, 10.0)})
        self.assertEqual(weights(orders('B0', p, book=book)), {4: None})

    def test_ineligible_under_5_dollars(self):
        scale = np.ones(N)
        scale[4] = 0.1
        self.assertEqual(weights(orders('B0', panel(scale))), {3: 0.5, 2: 0.5})

    def test_price_floor_uses_traded_price_not_adjusted(self):
        scale = np.ones(N)
        scale[4] = 0.1                                          # adjusted close < $5 ...
        p = panel(scale)
        raw = p['close'] * 40                                   # ... but it traded far above $5 at the time
        dec = strategy('B0', p['close'], p['member'], p['signal'], p['stop'], p['regime_on'], DAYS, n=2, price=raw)
        self.assertEqual(weights(dec(ME, Book())), {4: 0.5, 3: 0.5})

    def test_no_price_floor_when_price_false(self):
        scale = np.ones(N)
        scale[4] = 0.1
        p = panel(scale)
        dec = strategy('B0', p['close'], p['member'], p['signal'], p['stop'], p['regime_on'], DAYS, n=2,
                       price=False)
        self.assertEqual(weights(dec(ME, Book())), {4: 0.5, 3: 0.5})

    def test_no_floor_still_needs_todays_close(self):
        p = panel()
        p['close'][ME, 4] = np.nan                              # top name has no bar on the decision day
        dec = strategy('B0', p['close'], p['member'], p['signal'], p['stop'], p['regime_on'], DAYS, n=2,
                       price=False)
        self.assertEqual(weights(dec(ME, Book())), {3: 0.5, 2: 0.5})

    def test_non_member_excluded(self):
        p = panel()
        p['member'][ME, 4] = False
        self.assertEqual(weights(orders('B0', p)), {3: 0.5, 2: 0.5})

    def test_b0_sells_dropped_names(self):
        book = Book(positions={0: Position(1.0, 1, 10.0)})
        self.assertEqual(weights(orders('B0', panel(), book=book)), {0: None, 4: 0.5, 3: 0.5})

    def test_b_prefers_recent_signal_within_top_40(self):
        p = panel()
        p['signal'][ME - 19, 0] = True
        self.assertEqual(weights(orders('B', p)), {0: 0.5, 4: 0.5})
        p = panel()
        p['signal'][ME - 20, 0] = True                      # outside the 20-session look-back
        self.assertEqual(weights(orders('B', p)), {4: 0.5, 3: 0.5})

    def test_c_doubles_signalled_weight(self):
        p = panel()
        p['signal'][ME, 3] = True
        w = weights(orders('C', p))
        self.assertAlmostEqual(w[3], 2 / 3)
        self.assertAlmostEqual(w[4], 1 / 3)


class TestTiming(unittest.TestCase):
    def test_a_buys_only_selected_on_signal(self):
        p = panel()
        dec = strategy('A', p['close'], p['member'], p['signal'], p['stop'], p['regime_on'], DAYS, n=2)
        self.assertEqual(dec(ME, Book()), [])                  # selection only, no signal yet
        p['signal'][ME + 1, [4, 0]] = True
        os = dec(ME + 1, Book())
        self.assertEqual([(o.sid, o.weight) for o in os], [(4, 0.5)])
        self.assertAlmostEqual(os[0].stop, p['stop'][ME + 1, 4])

    def test_a_signal_on_decision_day_counts(self):
        p = panel()
        p['signal'][ME, 3] = True
        self.assertEqual(weights(orders('A', p)), {3: 0.5})

    def test_a_sells_deselected_at_rebalance(self):
        book = Book(positions={1: Position(1.0, 1, 10.0)})
        self.assertEqual(weights(orders('A', panel(), book=book)), {1: None})

    def test_a_no_buy_when_regime_off(self):
        p = panel()
        p['signal'][ME, 4] = True
        p['regime_on'][:] = False
        self.assertEqual(orders('A', p), [])


class TestFillRate(unittest.TestCase):
    def test_a_records_selections_and_fill_rate_counts_executed_buys(self):
        p = panel()
        dec = strategy('A', p['close'], p['member'], p['signal'], p['stop'], p['regime_on'], DAYS, n=2)
        dec(ME, Book())
        self.assertEqual(dec.stats['selections'], [(ME, [3, 4])])
        fills = pd.DataFrame({'day': [ME + 2, ME + 3], 'sid': [4, 0], 'side': ['buy', 'buy']})
        self.assertEqual(a_fill_rate(dec.stats['selections'], fills, start=0, end=T), 0.5)  # 0 was never selected
        self.assertTrue(np.isnan(a_fill_rate(dec.stats['selections'], fills, start=ME + 1, end=T)))


class TestGate(unittest.TestCase):
    def test_gate(self):
        self.assertEqual(gate({'B0': 1.0, 'A': 1.2, 'B': 0.9, 'C': 1.0, 'K': 2.0}), {'A': True, 'B': False, 'C': True})


def rows(**over):
    r = {'B0': {'sharpe': 0.8, 'maxdd': -0.30}, 'SPX': {'sharpe': 0.6, 'maxdd': -0.34},
         'A': {'sharpe': 1.0, 'maxdd': -0.31}}
    for k, v in over.items():
        r['A'][k] = v
    return r


class TestVerdict(unittest.TestCase):
    def test_all_four_conditions_pass(self):
        v = verdict(rows(), {'A': 0.01}, ['A'], {'A': True})
        self.assertEqual(v['automatable'], ['A'])

    def test_each_condition_fails_alone(self):
        self.assertEqual(verdict(rows(sharpe=0.89), {'A': 0.01}, ['A'], {'A': True})['automatable'], [])   # < +0.10
        self.assertEqual(verdict(rows(), {'A': 0.2}, ['A'], {'A': True})['automatable'], [])                # Holm
        self.assertEqual(verdict(rows(maxdd=-0.33), {'A': 0.01}, ['A'], {'A': True})['automatable'], [])    # DD
        r = rows()
        r['SPX']['sharpe'] = 1.1
        self.assertEqual(verdict(r, {'A': 0.01}, ['A'], {'A': True})['automatable'], [])                   # vs SPX

    def test_robustness_flip_fails(self):
        self.assertEqual(verdict(rows(), {'A': 0.01}, ['A'], {'A': False})['automatable'], [])

    def test_no_gated_variant_is_no_overlay(self):
        v = verdict(rows(), {}, [], {})
        self.assertEqual(v['automatable'], [])
        self.assertEqual(v['result'], 'no overlay')


class TestCosts(unittest.TestCase):
    def test_cost_uses_completed_sessions_only(self):
        from dataminer.momentum import cost_per_side
        dv = pd.DataFrame({'x': [1e6] * 50 + [1e12] + [1e6] * 9})
        c = cost_from_dv(dv)[:, 0]
        self.assertTrue(np.isnan(c[:40]).all())                       # fewer than 40 completed sessions
        self.assertAlmostEqual(c[50], cost_per_side(1e6))             # the fill day's own volume is not used
        self.assertAlmostEqual(c[51], cost_per_side((49 * 1e6 + 1e12) / 50))

    def test_gaps_in_the_window_still_need_40_sessions(self):
        dv = pd.DataFrame({'x': [np.nan] * 15 + [1e6] * 45})
        c = cost_from_dv(dv)[:, 0]
        self.assertTrue(np.isnan(c[54]))                              # 39 completed sessions in the window
        self.assertFalse(np.isnan(c[55]))


class TestScenarios(unittest.TestCase):
    def series(self, edge, n=80, seed=1):
        rng = np.random.default_rng(seed)
        b = rng.normal(0.01, 0.04, n)
        return {'B0': b, 'A': b + edge + rng.normal(0, 0.002, n), 'SPX': rng.normal(0.002, 0.04, n)}

    def test_robust_only_when_every_scenario_passes_on_its_own_returns(self):
        good, bad = self.series(0.01), self.series(-0.01)
        tables = {k: rows() for k in ('main', 's1')}
        out = decide_all({'main': good, 's1': good}, tables, ['A'])
        self.assertEqual(out['verdict']['automatable'], ['A'])
        out = decide_all({'main': good, 's1': bad}, tables, ['A'])
        self.assertEqual(out['verdict']['automatable'], [])
        self.assertEqual(out['scenarios']['s1']['automatable'], [])
        self.assertLess(out['tests']['main']['A']['p'], 0.05)
        self.assertGreater(out['tests']['s1']['A']['p'], 0.5)


class TestK(unittest.TestCase):
    def test_k_respects_slot_limit_by_rs(self):
        p = panel()
        p['signal'][100, [1, 2, 3]] = True
        book = Book(positions={0: Position(1.0, 95, 10.0)})
        p['close'] = p['close'] * 1.0
        p['ema20'] = p['close'] * 0.9                           # no trail exit
        p['member'][:] = True
        os = strategy('K', p['close'], p['member'], p['signal'], p['stop'], p['regime_on'], DAYS, n=2,
                      ema20=p['ema20'], rs=p['rs'], min_bars=0)(100, book)
        self.assertEqual(weights(os), {3: 0.5})

    def test_k_missing_rs_ranks_last(self):
        p = panel()
        p['signal'][100, [1, 2, 3]] = True
        p['rs'][100] = [0, 0.4, np.nan, 0.9, 0]
        os = strategy('K', p['close'], p['member'], p['signal'], p['stop'], p['regime_on'], DAYS, n=2,
                      ema20=p['ema20'], rs=p['rs'], min_bars=0)(100, Book())
        self.assertEqual([o.sid for o in os], [3, 1])

    def test_k_trail_and_time_exits(self):
        p = panel()
        p['ema20'] = p['close'] * 1.1                           # close below ema20 -> trail exit
        dec = strategy('K', p['close'], p['member'], p['signal'], p['stop'], p['regime_on'], DAYS, n=2,
                       ema20=p['ema20'], rs=p['rs'], min_bars=0)
        self.assertEqual(weights(dec(100, Book(positions={1: Position(1.0, 99, 10.0)}))), {1: None})
        p['ema20'] = p['close'] * 0.9
        dec = strategy('K', p['close'], p['member'], p['signal'], p['stop'], p['regime_on'], DAYS, n=2,
                       ema20=p['ema20'], rs=p['rs'], min_bars=0)
        self.assertEqual(weights(dec(129, Book(positions={1: Position(1.0, 100, 10.0)}))), {1: None})  # 99 + 30
        self.assertEqual(dec(128, Book(positions={1: Position(1.0, 100, 10.0)})), [])


if __name__ == '__main__':
    unittest.main()
