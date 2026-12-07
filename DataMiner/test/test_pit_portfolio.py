import unittest

import numpy as np
import pandas as pd

from dataminer.pit._portfolio import Market, Order, run


def market(close, open_=None, low=None, cost=0.0):
    c = np.asarray(close, float)
    if c.ndim == 1:
        c = c[:, None]
    o = c.copy() if open_ is None else np.asarray(open_, float).reshape(c.shape)
    lo = np.minimum(o, c) if low is None else np.asarray(low, float).reshape(c.shape)
    days = list(pd.bdate_range('2020-01-01', periods=len(c)))
    return Market.of(days, list(range(c.shape[1])), o, np.maximum(o, c), lo, c, np.full(c.shape, cost))


def once(t0, orders):
    return lambda t, book: orders if t == t0 else []


class TestFills(unittest.TestCase):
    def test_buy_fills_next_open_with_cost(self):
        m = market([10, 10, 12, 12], open_=[10, 11, 12, 12], cost=0.01)
        r = run(m, once(0, [Order(0, 1.0)]))
        tr = r.trades.iloc[0]
        self.assertAlmostEqual(tr.entry_px, 11.0)
        shares = 1.0 / 1.01 / 11.0                       # all equity, cost paid on top
        self.assertAlmostEqual(r.equity.iloc[1], shares * 10, places=9)
        self.assertEqual(tr.reason, 'end')

    def test_rebalance_trims_to_target_weight(self):
        m = market([[10, 10]] * 5)
        dec = lambda t, b: [Order(0, 0.5), Order(1, 0.5)] if t == 0 else ([Order(0, 0.25)] if t == 2 else [])
        r = run(m, dec)
        self.assertAlmostEqual(r.invested_path.iloc[1], 1.0)
        self.assertAlmostEqual(r.invested_path.iloc[3], 0.75)

    def test_cash_when_no_orders(self):
        r = run(market([10, 20, 5]), lambda t, b: [])
        np.testing.assert_allclose(r.equity, 1.0)
        self.assertEqual(r.invested, 0.0)

    def test_sell_order(self):
        m = market([10, 10, 20, 20, 30])
        dec = lambda t, b: [Order(0, 1.0)] if t == 0 else ([Order(0, None)] if t == 2 else [])
        r = run(m, dec)
        self.assertAlmostEqual(r.equity.iloc[-1], 2.0)
        self.assertEqual(r.trades.reason.iloc[0], 'sell')


class TestStops(unittest.TestCase):
    def test_stop_entry_day_checks_close_only(self):
        m = market([10, 10, 10, 10], open_=[10, 10, 10, 10], low=[10, 8, 10, 10])
        r = run(m, once(0, [Order(0, 1.0, stop=9.0)]))
        self.assertEqual(r.trades.reason.iloc[0], 'end')

    def test_stop_entry_day_close_below_exits_at_close(self):
        m = market([10, 8.5, 10, 10], open_=[10, 10, 10, 10])
        r = run(m, once(0, [Order(0, 1.0, stop=9.0)]))
        self.assertEqual(r.trades.reason.iloc[0], 'stop')
        self.assertAlmostEqual(r.trades.exit_px.iloc[0], 8.5)

    def test_stop_later_day_fills_min_stop_open(self):
        m = market([10, 10, 7, 7], open_=[10, 10, 8, 7])
        r = run(m, once(0, [Order(0, 1.0, stop=9.0)]))
        self.assertEqual(r.trades.exit_px.iloc[0], 8.0)                       # gap below the stop
        m = market([10, 10, 8.5, 8.5], open_=[10, 10, 9.5, 8.5], low=[10, 10, 8.0, 8.5])
        self.assertEqual(run(m, once(0, [Order(0, 1.0, stop=9.0)])).trades.exit_px.iloc[0], 9.0)

    def test_close_only_stop_mode(self):
        m = market([10, 10, 9.5, 9.5], open_=[10, 10, 9.5, 9.5], low=[10, 10, 8.0, 9.5])
        r = run(m, once(0, [Order(0, 1.0, stop=9.0)]), stop_mode='close')
        self.assertEqual(r.trades.reason.iloc[0], 'end')


class TestDelisting(unittest.TestCase):
    def test_delisted_position_sold_at_last_close(self):
        m = market([10, 10, 12, np.nan, np.nan])
        r = run(m, once(0, [Order(0, 1.0)]))
        self.assertEqual(r.trades.reason.iloc[0], 'ended')
        self.assertAlmostEqual(r.equity.iloc[-1], 1.2)
        z = run(m, once(0, [Order(0, 1.0)]), zero_payoff=True)
        self.assertAlmostEqual(z.equity.iloc[-1], 0.0)

    def test_missing_bar_mid_series_carries_last_close(self):
        m = market([10, 10, np.nan, 12, 12])
        r = run(m, once(0, [Order(0, 1.0)]))
        self.assertAlmostEqual(r.equity.iloc[2], 1.0)
        self.assertAlmostEqual(r.equity.iloc[3], 1.2)


class TestIdentity(unittest.TestCase):
    def test_equity_identity(self):
        rng = np.random.default_rng(0)
        c = 10 * np.exp(np.cumsum(rng.normal(0, 0.02, (60, 3)), axis=0))
        m = market(c, cost=0.002)
        dec = lambda t, b: [Order(j, 1 / 3) for j in range(3)] if t % 20 == 0 else []
        r = run(m, dec)
        np.testing.assert_allclose(r.equity.to_numpy(), r.cash_path.to_numpy() + r.value_path.to_numpy())
        self.assertGreater(r.turnover, 0)


if __name__ == '__main__':
    unittest.main()
