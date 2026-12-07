import unittest

import numpy as np
import pandas as pd

from dataminer.pit._edge import diff_bootstrap, mean_bootstrap, member_rs_rank, verdict
from dataminer.swing._rules import RS_LOOKBACK

DATES = pd.bdate_range('2019-01-01', periods=400)


class TestMeanBootstrap(unittest.TestCase):
    def test_positive_mean_small_p_and_interval_brackets_estimate(self):
        x = np.random.default_rng(0).normal(0.3, 1.0, 400)
        b = mean_bootstrap(DATES, DATES, x, draws=2000)
        self.assertAlmostEqual(b['est'], x.mean())
        self.assertLess(b['p'], 0.05)
        self.assertLess(b['lo'], b['est'])
        self.assertGreater(b['hi'], b['est'])

    def test_zero_mean_is_not_significant(self):
        x = np.tile([1.0, -1.0], 200)
        self.assertGreater(mean_bootstrap(DATES, DATES, x, draws=2000)['p'], 0.2)

    def test_same_date_rows_move_together(self):
        """Many rows on one date are one observation: a single extreme date cannot look significant."""
        d = np.r_[np.repeat(DATES[:1], 300), DATES[1:101]]
        x = np.r_[np.full(300, 1.0), np.random.default_rng(1).normal(0, 1, 100)]
        self.assertGreater(mean_bootstrap(DATES, d, x, block=1, draws=2000)['p'], 0.10)

    def test_deterministic_with_seed(self):
        x = np.random.default_rng(2).normal(0, 1, 400)
        self.assertEqual(mean_bootstrap(DATES, DATES, x, draws=500), mean_bootstrap(DATES, DATES, x, draws=500))

    def test_empty_sessions_count_in_the_calendar(self):
        """Trades only in the first 40 of 400 sessions: most draws hold no trade and are redrawn, not dropped."""
        x = np.random.default_rng(4).normal(0.2, 1, 40)
        b = mean_bootstrap(DATES, DATES[:40], x, block=40, draws=500)
        self.assertGreater(b['redrawn'], 0)
        self.assertEqual(b['draws'], 500)

    def test_circular_blocks_weight_endpoints_evenly(self):
        """A trade on the first session appears in draws as often as one mid-sample (wrap-around blocks)."""
        d = DATES[[0, 200]]
        b0 = mean_bootstrap(DATES, d[:1], [1.0], block=40, draws=4000)
        b1 = mean_bootstrap(DATES, d[1:], [1.0], block=40, draws=4000)
        self.assertLess(abs(b0['redrawn'] - b1['redrawn']) / b1['redrawn'], 0.1)

    def test_redraws_counted_only_until_the_last_required_draw(self):
        x = np.ones(112)
        b = mean_bootstrap(DATES, DATES[:112], x, block=40, draws=10_000)
        rng = np.random.default_rng(20261206)
        from dataminer.pit._edge import _draw_sums
        need, rejected, accepted = 10_000, 0, 0
        while accepted < need:
            s, n = _draw_sums([np.r_[np.ones(112), np.zeros(288)], np.r_[np.ones(112), np.zeros(288)]], 400, 40,
                              10_000, rng)
            for ok in n > 0:
                if accepted == need:
                    break
                accepted += bool(ok)
                rejected += not ok
        self.assertEqual(b['redrawn'], rejected)

    def test_rows_off_calendar_rejected(self):
        with self.assertRaises(ValueError):
            mean_bootstrap(DATES[:10], DATES[5:15], np.ones(10), draws=10)


class TestDiffBootstrap(unittest.TestCase):
    def test_difference_of_groups_on_shared_date_blocks(self):
        rng = np.random.default_rng(3)
        d = np.r_[DATES, DATES]
        x = np.r_[rng.normal(0.5, 1, 400), rng.normal(0.0, 1, 400)]
        kept = np.r_[np.ones(400, bool), np.zeros(400, bool)]
        b = diff_bootstrap(DATES, d, x, kept, draws=2000)
        self.assertAlmostEqual(b['est'], x[:400].mean() - x[400:].mean())
        self.assertLess(b['p'], 0.05)
        self.assertLess(b['lo'], b['est'])


def res(est, lo, hi):
    return {'est': est, 'lo': lo, 'hi': hi}


GOOD = {40: res(0.08, 0.01, 0.15), 60: res(0.08, 0.005, 0.16), 90: res(0.08, 0.002, 0.17)}


class TestVerdict(unittest.TestCase):
    S = res(0.03, 0.001, 0.1)

    def test_edge_holds(self):
        self.assertEqual(verdict(GOOD, self.S, self.S, True), 'edge holds')

    def test_each_condition_fails_alone(self):
        low_mean = {L: res(0.049, r['lo'], r['hi']) for L, r in GOOD.items()}
        bad = res(0.03, -0.001, 0.1)
        self.assertEqual(verdict(low_mean, self.S, self.S, True), 'inconclusive')
        self.assertEqual(verdict({**GOOD, 90: res(0.08, -0.001, 0.17)}, self.S, self.S, True), 'inconclusive')
        self.assertEqual(verdict(GOOD, bad, self.S, True), 'inconclusive')
        self.assertEqual(verdict(GOOD, self.S, bad, True), 'inconclusive')
        self.assertEqual(verdict(GOOD, self.S, res(-0.01, 0.001, 0.1), True), 'inconclusive')
        self.assertEqual(verdict(GOOD, self.S, self.S, False), 'inconclusive')

    def test_no_worthwhile_edge(self):
        main = {40: res(0.01, -0.03, 0.049), 60: res(0.01, -0.04, 0.06), 90: res(0.01, -0.05, 0.07)}
        self.assertEqual(verdict(main, res(0, -0.1, 0.1), res(0, -0.1, 0.1), True), 'no worthwhile edge')
        main[40] = res(0.01, -0.03, 0.05)
        self.assertEqual(verdict(main, res(0, -0.1, 0.1), res(0, -0.1, 0.1), True), 'inconclusive')

    def test_conflicting_gates_are_inconclusive(self):
        main = {L: res(0.06, 0.001, 0.049) for L in (40, 60, 90)}       # skewed: mean above UB
        self.assertEqual(verdict(main, self.S, self.S, True), 'inconclusive')


class TestMemberRank(unittest.TestCase):
    def setUp(self):
        n = RS_LOOKBACK + 30
        days = pd.bdate_range('2019-01-01', periods=n)
        g = np.array([0.001, 0.002, 0.003, 0.004])
        self.closes = pd.DataFrame(100 * np.exp(np.outer(np.arange(n), g)), index=days, columns=list('ABCD'))
        self.mem = pd.DataFrame(True, index=days, columns=list('ABCD'))

    def test_new_member_is_ranked_from_its_full_history(self):
        self.mem.loc[:self.mem.index[-3], 'D'] = False              # D joined two sessions ago
        r = member_rs_rank(self.closes, self.mem)
        self.assertAlmostEqual(r['D'].iloc[-1], 1.0)
        self.assertTrue(np.isnan(r['D'].iloc[-3]))

    def test_rank_is_among_members_only(self):
        self.mem['D'] = False
        r = member_rs_rank(self.closes, self.mem)
        self.assertAlmostEqual(r['C'].iloc[-1], 1.0)
        self.assertTrue(r['D'].isna().all())


if __name__ == '__main__':
    unittest.main()
