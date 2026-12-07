import unittest

import numpy as np
import pandas as pd

from dataminer.pit._portfolio import BUFFER, COST_MAX, Market, Order, run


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
    def test_shares_fixed_at_the_decision_close(self):
        m = market([10, 10, 12, 12], open_=[10, 11, 12, 12], cost=0.01)
        r = run(m, once(0, [Order(0, 1.0)]))
        tr = r.trades.iloc[0]
        self.assertAlmostEqual(tr.entry_px, 11.0)
        shares = BUFFER * 1.0 / 10                       # from the close-0 mark, not the open it fills at
        self.assertAlmostEqual(r.equity.iloc[1], 1 - shares * 11 * 1.01 + shares * 10, places=9)
        self.assertAlmostEqual(r.min_cash, (1 - shares * 11 * 1.01) / r.equity.iloc[1], places=9)  # gap up
        self.assertEqual(tr.reason, 'end')

    def test_rebalance_trims_to_target_weight(self):
        m = market([[10, 10]] * 5)
        dec = lambda t, b: [Order(0, 0.5), Order(1, 0.5)] if t == 0 else ([Order(0, 0.25)] if t == 2 else [])
        r = run(m, dec)
        self.assertAlmostEqual(r.invested_path.iloc[1], BUFFER)
        self.assertAlmostEqual(r.invested_path.iloc[3], BUFFER * 0.75)

    def test_order_does_not_follow_the_auction_price(self):
        # at the decision close the holding already sits at its target: no order, whatever the next open is
        m = market([10, 10, 10, 10], open_=[10, 10, 8, 12])
        dec = lambda t, b: [Order(0, 1.0)] if t in (0, 1) else []
        r = run(m, dec)
        self.assertEqual(list(r.fills.side), ["buy", "sell"])            # one buy, then the final sale

    def test_fill_ledger_and_official_flag(self):
        m = market([10, 10, 10, 10])
        m.official[2, 0] = False
        dec = lambda t, b: [Order(0, 1.0)] if t == 0 else ([Order(0, None)] if t == 1 else [])
        f = run(m, dec).fills
        self.assertEqual(list(f.side), ['buy', 'sell'])
        self.assertEqual(list(f.official), [True, False])

    def test_sell_waits_for_the_next_open_when_the_rebalance_open_is_missing(self):
        m = market([10, 10, 10, 10, 10], open_=[10, 10, np.nan, 10, 10])
        dec = lambda t, b: [Order(0, 1.0)] if t == 0 else ([Order(0, None)] if t == 1 else [])
        r = run(m, dec)
        self.assertEqual(list(zip(r.fills.day, r.fills.side)), [(1, 'buy'), (3, 'sell')])

    def test_proxy_flag_only_for_opens(self):
        m = market([10, 10, 10, 10])
        f = run(m, once(0, [Order(0, 1.0)])).fills                # official open buy, final sale at the close
        self.assertEqual(list(f.at_open), [True, False])

    def test_min_cash_seen_right_after_the_open(self):
        # sized at 10, filled at 11, stopped out at that day's close: the open deficit still shows
        m = market([10, 9, 9], open_=[10, 11, 9], low=[10, 8, 9])
        r = run(m, once(0, [Order(0, 1.0, 9.5)]))
        shares = BUFFER / 10
        self.assertAlmostEqual(r.min_cash, (1 - shares * 11) / (1 - shares * 11 + shares * 11), places=9)

    def test_missing_cost_charges_the_top_tier(self):
        m = market([10, 10, 10])
        m = Market.of(m.days, m.sids, m.open, m.high, m.low, m.close, np.full(m.close.shape, np.nan))
        r = run(m, once(0, [Order(0, 1.0)]))
        self.assertTrue(r.fills.conservative.all())
        self.assertAlmostEqual(r.fills.cost.iloc[0], BUFFER * COST_MAX)

    def test_window_measures_start_at_the_return_window(self):
        m = market([[10, 10]] * 6)
        dec = lambda t, b: [Order(0, 1.0)] if t == 0 else ([Order(0, None), Order(1, 1.0)] if t == 3 else [])
        part = run(m, dec, start=3)          # in the window: sell 0 and buy 1 at t=4, the final sale at t=5
        self.assertAlmostEqual(part.turnover, 3 * BUFFER / (3 / 252))
        self.assertAlmostEqual(part.invested, (BUFFER + BUFFER + 0) / 3)

    def test_cash_when_no_orders(self):
        r = run(market([10, 20, 5]), lambda t, b: [])
        np.testing.assert_allclose(r.equity, 1.0)
        self.assertEqual(r.invested, 0.0)

    def test_sell_order(self):
        m = market([10, 10, 20, 20, 30])
        dec = lambda t, b: [Order(0, 1.0)] if t == 0 else ([Order(0, None)] if t == 2 else [])
        r = run(m, dec)
        self.assertAlmostEqual(r.equity.iloc[-1], 1 - BUFFER + BUFFER * 2)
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
        self.assertAlmostEqual(r.equity.iloc[-1], 1 - BUFFER + BUFFER * 1.2)
        z = run(m, once(0, [Order(0, 1.0)]), zero_payoff=True)
        self.assertAlmostEqual(z.equity.iloc[-1], 1 - BUFFER)

    def test_missing_bar_mid_series_carries_last_close(self):
        m = market([10, 10, np.nan, 12, 12])
        r = run(m, once(0, [Order(0, 1.0)]))
        self.assertAlmostEqual(r.equity.iloc[2], 1.0)
        self.assertAlmostEqual(r.equity.iloc[3], 1 - BUFFER + BUFFER * 1.2)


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
