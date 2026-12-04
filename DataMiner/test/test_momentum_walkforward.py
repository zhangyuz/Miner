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
