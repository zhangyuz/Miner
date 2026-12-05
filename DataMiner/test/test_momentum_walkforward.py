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
        inc = filter_increments(arms.assign(covered=True), ['noop', 'regime'], months, n_boot=200, seed=0)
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


from dataminer.momentum._program import Thresholds
from dataminer.momentum._validate import block_bootstrap
from dataminer.momentum._walkforward import concentration, environment_by_month, program_verdict

TH = Thresholds(min_cell_trades=20, holm_alpha=0.05, env_min_months=6, env_min_trades=15, min_minute_share=0.9)


def months_of(start, n):
    return list(pd.period_range(start, periods=n, freq='M'))


def trades_in(months, r, per_month=3, r2x=None):
    rows = [(m, r, r if r2x is None else r2x) for m in months for _ in range(per_month)]
    return pd.DataFrame(rows, columns=['month', 'r_net', 'r_net_2x'])


class TestCalendarBootstrap(TestCase):
    def test_zero_trade_months_dilute_the_interval(self):
        busy = months_of('2020-01', 6)
        r = pd.DataFrame({'month': busy, 'r_net': [3.0, -1.0, 2.0, -1.0, 1.0, -0.5]})
        tight = block_bootstrap(r, n_boot=2000, seed=0)
        wide = block_bootstrap(r, n_boot=2000, seed=0, months=months_of('2020-01', 24))
        self.assertEqual((tight['months'], wide['months']), (6, 24))
        self.assertEqual(tight['mean'], wide['mean'])
        self.assertGreater(wide['hi95'] - wide['lo95'], tight['hi95'] - tight['lo95'])


class TestEnvironments(TestCase):
    def spy(self, path):
        days = pd.bdate_range('2019-01-01', periods=len(path))
        return pd.DataFrame({'close': path}, index=days)

    def test_environment_rules(self):
        n = 400
        up = self.spy(np.linspace(100, 200, n))
        down = self.spy(np.linspace(200, 100, n))
        month = up.index[300].to_period('M') + 1
        self.assertEqual(environment_by_month(up, [month])[month], 'bull')
        self.assertEqual(environment_by_month(down, [month])[month], 'bear')
        dip = up.copy()
        dip.iloc[295:] = 140.0  # below a still-rising SMA200 (≈150, up from ≈146)
        self.assertEqual(environment_by_month(dip, [month])[month], 'range')
        early = up.index[50].to_period('M')
        self.assertEqual(environment_by_month(up, [early])[early], 'unknown')  # no SMA200 yet

    def test_uses_the_prior_month_end(self):
        path = np.r_[np.linspace(100, 200, 300), np.full(100, 50.0)]  # crash starts on session 300
        spy = self.spy(path)
        crash_month = spy.index[300].to_period('M')
        month_after = crash_month + 1
        envs = environment_by_month(spy, [crash_month, month_after])
        self.assertEqual(envs[crash_month], 'bull')  # judged at the end of the month before the crash
        self.assertNotEqual(envs[month_after], 'bull')


class TestVerdict(TestCase):
    def setUp(self):
        self.bull, self.bear = months_of('2020-01', 12), months_of('2021-01', 12)
        self.envs = {m: 'bull' for m in self.bull} | {m: 'bear' for m in self.bear}
        self.months = self.bull + self.bear

    def verdict(self, trades, envs=None, months=None):
        return program_verdict(trades, months or self.months, envs or self.envs, TH, n_boot=500, seed=0)

    def test_pass_needs_all_counted_envs_positive(self):
        good = pd.concat([trades_in(self.bull, 1.0), trades_in(self.bear, 0.5)])
        self.assertEqual(self.verdict(good), ('pass', []))
        mixed = pd.concat([trades_in(self.bull, 2.0), trades_in(self.bear, -0.2)])
        outcome, codes = self.verdict(mixed)
        self.assertEqual(outcome, 'fail')
        self.assertIn('negative_in_bear', codes)

    def test_one_counted_environment_is_inconclusive(self):
        short = self.bull + self.bear[:5]  # bear: 5 calendar months < 6
        thin = pd.concat([trades_in(self.bull, 1.0), trades_in(self.bear[:5], 1.0)])
        self.assertEqual(self.verdict(thin, months=short), ('inconclusive', ['too_few_environments']))
        sparse = pd.concat([trades_in(self.bull, 1.0), trades_in(self.bear, 1.0, per_month=1)])  # 12 < 15 trades
        self.assertEqual(self.verdict(sparse), ('inconclusive', ['too_few_environments']))

    def test_negative_lo95_fails_even_with_good_envs(self):
        noisy = pd.concat([trades_in(self.bull[:6], 3.0), trades_in(self.bull[6:], -2.5),
                           trades_in(self.bear[:6], 3.0), trades_in(self.bear[6:], -2.5)])
        outcome, codes = self.verdict(noisy)
        self.assertEqual((outcome, codes), ('fail', ['negative_lo95']))

    def test_cost_at_twice_fails(self):
        costly = pd.concat([trades_in(self.bull, 1.0, r2x=-0.1), trades_in(self.bear, 1.0, r2x=-0.1)])
        self.assertEqual(self.verdict(costly), ('fail', ['cost_2x']))

    def test_concentration(self):
        r = pd.DataFrame({'month': months_of('2020-01', 4), 'r_net': [10.0, 5.0, -1.0, 0.0]})
        out = concentration(r, months_of('2020-01', 10))
        self.assertEqual(out, {'mean': 3.5, 'mean_without_top2': -0.5, 'r_per_month': 1.4, 'trades': 4})


from dataminer.momentum._walkforward import _tier


class TestBoundaries(TestCase):
    def test_tier_boundaries(self):
        spec = replace(PROGRAM.folds, confirmatory_from=dt.date(2023, 7, 4))
        ts = pd.Timestamp
        self.assertEqual(_tier(ts('2023-07-04'), ts('2023-12-29'), spec), 'confirmatory')
        self.assertEqual(_tier(ts('2023-07-03'), ts('2023-12-29'), spec), 'split')
        self.assertEqual(_tier(ts('2023-01-03'), ts('2023-07-04'), spec), 'split')
        self.assertEqual(_tier(ts('2023-01-03'), ts('2023-07-03'), spec), 'development')
        folds = fold_calendar(SESSIONS, spec)
        self.assertEqual(folds[6].tier, 'split')  # first session 2023-07-03 < 2023-07-04 ≤ second session

    def test_last_window_may_be_a_single_day(self):
        spec = replace(PROGRAM.folds, last_test_end=dt.date(2025, 7, 1))
        last = fold_calendar(SESSIONS, spec)[-1]
        self.assertEqual((str(last.test_lo.date()), str(last.test_hi.date())), ('2025-07-01', '2025-07-01'))

    def test_holm_passes_at_exactly_the_threshold(self):
        self.assertEqual(holm({'a': 0.025, 'b': 0.05}, 0.05), {'a': True, 'b': True})

    def test_zero_r_fails_every_bar(self):
        bull, bear = months_of('2020-01', 12), months_of('2021-01', 12)
        envs = {m: 'bull' for m in bull} | {m: 'bear' for m in bear}
        flat = pd.concat([trades_in(bull, 0.0), trades_in(bear, 0.0)])
        self.assertEqual(program_verdict(flat, bull + bear, envs, TH, 200, 0),
                         ('fail', ['negative_lo95', 'cost_2x', 'negative_in_bull', 'negative_in_bear']))

    def test_flat_spy_is_range_and_the_month_end_is_the_session_before(self):
        days = pd.bdate_range('2019-01-01', periods=400)
        flat = pd.DataFrame({'close': 100.0}, index=days)
        month = days[300].to_period('M') + 1
        self.assertEqual(environment_by_month(flat, [month])[month], 'range')  # close = SMA, SMA flat
        k = next(i for i in range(300, 400) if days[i].month != days[i - 1].month)  # first session of a month
        path = np.r_[np.linspace(100, 200, k), np.full(400 - k, 50.0)]  # the crash is that month's first session
        crash = pd.DataFrame({'close': path}, index=days)
        self.assertEqual(environment_by_month(crash, [days[k].to_period('M')])[days[k].to_period('M')], 'bull')


class TestThresholdEdges(TestCase):
    def test_an_environment_counts_at_exactly_the_minimums(self):
        bull, bear, rng = months_of('2020-01', 4), months_of('2021-01', 6), months_of('2022-01', 10)
        envs = {m: 'bull' for m in bull} | {m: 'bear' for m in bear} | {m: 'range' for m in rng}
        trades = pd.concat([trades_in(bull, 1.0, per_month=5), trades_in(bear[:5], 1.0)])  # bear: 6 months, 15 trades
        months = bull + bear + rng
        self.assertEqual(program_verdict(trades, months, envs, TH, 200, 0), ('inconclusive', ['too_few_environments']))
        with_range = pd.concat([trades, trades_in(rng[:5], 1.0)])  # range now counts too: 10 months, 15 trades
        self.assertEqual(program_verdict(with_range, months, envs, TH, 200, 0), ('pass', []))

    def test_filter_increments_compare_each_filter_with_the_bare_rule(self):
        months = months_of('2020-01', 3)
        arms = pd.concat([trades_in(months, 0.0).assign(filter='none', covered=True),
                          trades_in(months, 1.0).assign(filter='f', covered=True),
                          trades_in(months, 5.0).assign(filter='g', covered=False)])
        inc = filter_increments(arms, ['f', 'g'], months, n_boot=100, seed=0)
        self.assertAlmostEqual(inc['f']['mean'], 1.0)
        self.assertTrue(np.isnan(inc['g']['mean']))  # uncovered trades never count


class TestFilterSetupCache(TestCase):
    def test_setups_found_once_per_fold_and_setup_parameters(self):
        from unittest import mock
        from dataminer.momentum._research import find_setups_many as real
        program = dataclasses.replace(SMALL, filters={'noop': FilterSpec('noop', {}), 'regime': FilterSpec('regime', {}, 'both'),
                                                      'adr4': FilterSpec('adr4', {'adr_min': 0.04})})
        u = universe(synthetic_snapshot(n_names=20))
        folds = fold_calendar(u.sessions, SYN_FOLDS)
        with mock.patch('dataminer.momentum._walkforward.find_setups_many', wraps=real) as found:
            filter_table(program, u, folds, {f.fold_id: program.b0 for f in folds}, lambda fold: None)
        found.assert_called_once()  # one parallel batch
        self.assertEqual(len(found.call_args.args[1]), 2 * len(folds))  # bare setups and the ADR-filtered ones


class TestArmMonthR(TestCase):
    def test_r_per_month_overall_and_by_environment(self):
        from dataminer.momentum._walkforward import arm_month_r
        jan, feb, mar = (pd.Period(m, 'M') for m in ('2024-01', '2024-02', '2024-03'))
        arms = pd.DataFrame([('none', jan, 2.0, True), ('none', feb, -1.0, True), ('none', mar, 5.0, False),
                             ('g', jan, 4.0, True), ('none', pd.Period('2024-04', 'M'), 9.0, True)],
                            columns=['filter', 'month', 'r_net', 'covered'])
        out = arm_month_r(arms, ['g'], [jan, feb, mar], {jan: 'bull', feb: 'bull', mar: 'bear'})
        self.assertEqual(out['none']['all'], 1.0 / 3)  # uncovered and out-of-window trades ignored
        self.assertEqual(out['none']['bull'], 0.5)
        self.assertEqual(out['none']['bear'], 0.0)
        self.assertTrue(np.isnan(out['none']['range']))
        self.assertEqual(out['g'], {'all': 4.0 / 3, 'bull': 2.0, 'bear': 0.0, 'range': out['g']['range']})


class TestCalendarGuards(TestCase):
    def test_too_little_history_before_the_first_test_is_refused(self):
        spec = replace(PROGRAM.folds, first_test=SESSIONS[30].date())  # 63-session embargo does not fit
        with self.assertRaisesRegex(ValueError, 'embargo'):
            fold_calendar(SESSIONS, spec)
