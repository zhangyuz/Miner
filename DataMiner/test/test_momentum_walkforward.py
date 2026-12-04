"""Walk-forward folds, purging and plateau selection (research program step 4). No database."""
from dataclasses import replace
from pathlib import Path
from unittest import TestCase

import pandas as pd
from dataminer.momentum._program import GridPoint, load_program, neighbours
from dataminer.momentum._walkforward import fold_calendar, month_tier, plateau_pick, test_view, training_view

PROGRAM = load_program(Path(__file__).parents[1] / 'examples' / 'momentum_validation' / 'program.yaml')
SESSIONS = pd.bdate_range('2018-05-01', '2026-11-30')


def cells(means: dict[int, float], counts: dict[int, int] | None = None, default=20) -> pd.DataFrame:
    """Training rows: `counts[i]` (default 20) trades of R = means[i] for each point_id i."""
    rows = [(i, r) for i, r in means.items() for _ in range((counts or {}).get(i, default))]
    return pd.DataFrame(rows, columns=['point_id', 'r_net'])


class TestCalendar(TestCase):
    def test_calendar_matches_the_spec(self):
        folds = fold_calendar(SESSIONS, PROGRAM.folds)
        self.assertEqual(len(folds), 11)
        first, last = folds[0], folds[-1]
        self.assertEqual((str(first.test_lo.date()), str(first.test_hi.date())), ('2020-07-01', '2020-12-31'))
        self.assertEqual((str(last.test_lo.date()), str(last.test_hi.date())), ('2025-07-01', '2025-11-28'))
        self.assertEqual(str(first.train_lo.date()), '2018-05-01')
        for f in folds:
            between = SESSIONS[(SESSIONS > f.cutoff) & (SESSIONS < f.test_lo)]
            self.assertEqual(len(between), 63)  # the embargo
        self.assertEqual([f.tier for f in folds],
                         ['development'] * 6 + ['split'] + ['confirmatory'] * 4)  # 2023H2 straddles 2023-08-01

    def test_month_tier_splits_at_august_2023(self):
        self.assertEqual(month_tier(pd.Period('2023-07', 'M'), PROGRAM.folds), 'development')
        self.assertEqual(month_tier(pd.Period('2023-08', 'M'), PROGRAM.folds), 'confirmatory')


class TestViews(TestCase):
    def test_training_purges_trades_exiting_after_cutoff(self):
        fold = fold_calendar(SESSIONS, PROGRAM.folds)[0]
        before = fold.cutoff - pd.Timedelta(days=10)
        table = pd.DataFrame({
            'point_id': 0, 'covered': [True, True, False, True],
            'signal_date': [before, before, before, fold.test_lo],
            'exit_date': [fold.cutoff, fold.cutoff + pd.Timedelta(days=1), before, fold.test_hi + pd.Timedelta(days=40)],
            'r_net': [1.0, 2.0, 3.0, 4.0]})
        self.assertEqual(list(training_view(table, fold)['r_net']), [1.0])  # exits after cutoff / uncovered dropped
        self.assertEqual(list(test_view(table, fold)['r_net']), [4.0])  # held to its real exit


class TestPlateau(TestCase):
    grid, b0 = PROGRAM.grid, PROGRAM.b0

    def test_plateau_beats_a_lonely_peak(self):
        peak, flat = self.grid[0], self.grid[143]
        means = {i: 0.0 for i in range(144)}
        means[0] = 3.0
        for n in neighbours(peak, self.grid):
            means[self.grid.index(n)] = -1.0
        for n in [flat, *neighbours(flat, self.grid)]:
            means[self.grid.index(n)] = 0.4
        chosen, scores = plateau_pick(cells(means), self.grid, self.b0, 20)
        self.assertEqual(chosen, flat)
        self.assertAlmostEqual(scores[143], 0.4)
        self.assertAlmostEqual(scores[0], -1.0)

    def test_ineligible_cells_are_skipped(self):
        a, b, c = (replace(self.b0, orh_minutes=m) for m in (1, 5, 30))
        line = [a, b, c]
        train = cells({0: 5.0, 1: 0.0, 2: 0.1}, counts={0: 19})
        chosen, scores = plateau_pick(train, line, c, 20)
        self.assertEqual(chosen, c)  # with A as B's neighbour B would score 0.1 and win
        self.assertNotIn(0, scores)
        self.assertAlmostEqual(scores[1], 0.05)

    def test_tie_prefers_closer_to_b0_then_grid_order(self):
        flat = {i: 0.0 for i in range(144)}
        self.assertEqual(plateau_pick(cells(flat), self.grid, self.b0, 20)[0], self.b0)
        b0_id = self.grid.index(self.b0)
        chosen, _ = plateau_pick(cells(flat, counts={b0_id: 19}), self.grid, self.b0, 20)
        self.assertEqual(chosen, self.grid[min(self.grid.index(n) for n in neighbours(self.b0, self.grid))])

    def test_no_eligible_cell_falls_back_to_b0(self):
        chosen, scores = plateau_pick(cells({0: 2.0}, counts={0: 5}), self.grid, self.b0, 20)
        self.assertEqual((chosen, scores), (self.b0, {}))
        chosen, _ = plateau_pick(cells({}), self.grid, self.b0, 20)
        self.assertEqual(chosen, self.b0)


import dataclasses
import datetime as dt

import numpy as np
from test_momentum_runner import synthetic_snapshot
from dataminer.momentum._program import FilterSpec, FoldSpec, trade_table
from dataminer.momentum._research import build_universe
from dataminer.momentum._validate import paired_test
from dataminer.momentum._walkforward import filter_increments, filter_table, holm

SYN_FOLDS = FoldSpec(train_start=dt.date(2009, 1, 2), first_test=dt.date(2010, 1, 1), months=6, embargo_sessions=63,
                     confirmatory_from=dt.date(2010, 1, 1), last_test_end=dt.date(2010, 8, 31))
SMALL = dataclasses.replace(PROGRAM, grid=[replace(PROGRAM.b0, reduce_day=d) for d in (3, 4, 5)],
                            folds=SYN_FOLDS, filters={'noop': FilterSpec('noop', {}),
                                                      'regime': FilterSpec('regime', {}, 'both')})


def universe(frame):
    return build_universe(frame, dataclasses.replace(SMALL.base, rs_min=0.98, adr_min=0.0))


def everything_covered(table):
    return table.assign(covered=True)  # synthetic data has no minute bars


class TestHolm(TestCase):
    def test_holm_known_case(self):
        # thresholds α/4, α/3, α/2, α: 0.01 ≤ 0.0125 passes, 0.02 > 0.0167 stops the procedure
        self.assertEqual(holm({'a': 0.01, 'b': 0.02, 'c': 0.03, 'd': 0.2}, 0.05),
                         {'a': True, 'b': False, 'c': False, 'd': False})
        self.assertEqual(holm({'a': 0.04, 'b': 0.012, 'c': 0.013}, 0.05), {'a': True, 'b': True, 'c': True})
        self.assertEqual(holm({'a': 0.04, 'b': 0.012, 'c': 0.03}, 0.05), {'a': False, 'b': True, 'c': False})
        self.assertEqual(holm({'a': float('nan'), 'b': 0.001}, 0.05), {'a': False, 'b': True})
        self.assertEqual(holm({}, 0.05), {})


class TestPairedTest(TestCase):
    def test_zero_trade_months_count_and_p_is_one_sided(self):
        months = [pd.Period(m, 'M') for m in ('2020-01', '2020-02', '2020-03')]
        main = pd.DataFrame({'month': months[:2], 'r_net': [2.0, 1.0]})
        control = pd.DataFrame({'month': months[:2], 'r_net': [1.0, 0.0]})
        out = paired_test(main, control, months, n_boot=500, seed=0)
        self.assertEqual(out['months'], 3)
        self.assertAlmostEqual(out['mean'], 1.0)
        self.assertEqual(out['p'], 0.0)  # every resample with trades has main ahead
        same = paired_test(main, main, months, n_boot=200, seed=0)
        self.assertEqual((same['mean'], same['p']), (0.0, 1.0))


class TestFilterArms(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.u = universe(synthetic_snapshot())
        cls.folds = fold_calendar(cls.u.sessions, SYN_FOLDS)

    def test_increment_uses_the_same_setups(self):
        picks = {f.fold_id: SMALL.b0 for f in self.folds}
        arms = filter_table(SMALL, self.u, self.folds, picks, lambda fold: None)
        self.assertEqual(set(arms['filter']), {'none', 'noop', 'regime'})
        none, noop = (arms[arms['filter'] == n].drop(columns='filter').reset_index(drop=True) for n in ('none', 'noop'))
        self.assertGreater(len(none), 0)
        pd.testing.assert_frame_equal(none, noop)
        months = sorted(set(arms['month']))
        inc = filter_increments(arms.assign(covered=True), months, n_boot=200, seed=0)
        self.assertEqual(set(inc), {'noop', 'regime'})
        self.assertEqual((inc['noop']['mean'], inc['noop']['p']), (0.0, 1.0))

    def test_post_cutoff_data_cannot_change_selection(self):
        first = everything_covered(trade_table(SMALL, self.u, None, self.u.sessions[0], self.u.sessions[-1]))
        trade = first.sort_values('signal_date').iloc[0]
        # cut after its exit (it is in training) and on its signal day (it straddles the cutoff and must be purged)
        for cutoff, n_train in ((trade['exit_date'], len(first[first['exit_date'] <= trade['exit_date']])),
                                (trade['signal_date'], 0)):
            with self.subTest(cutoff=cutoff):
                fold = dataclasses.replace(self.folds[-1], cutoff=cutoff)
                picks = [self.pick_after_shock(fold, shocked) for shocked in (False, True)]
                self.assertEqual(picks[0][0], picks[1][0])
                pd.testing.assert_frame_equal(picks[0][1], picks[1][1])
                self.assertEqual(len(picks[0][1]), n_train)

    def pick_after_shock(self, fold, shocked):
        frame = synthetic_snapshot()
        if shocked:
            later = frame['date'] > fold.cutoff
            shock = np.random.default_rng(9).uniform(0.7, 1.3, later.sum())
            for col in ('open', 'high', 'low', 'close', 'raw_open', 'raw_high', 'raw_low', 'raw_close'):
                frame.loc[later, col] = frame.loc[later, col] * shock
        u = universe(frame)
        train = training_view(everything_covered(trade_table(SMALL, u, None, u.sessions[0], u.sessions[-1])), fold)
        return plateau_pick(train, SMALL.grid, SMALL.b0, 1), train.reset_index(drop=True).astype({'point_id': int})
