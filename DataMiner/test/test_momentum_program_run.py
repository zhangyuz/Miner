"""Research-program development run, holdout and guards (synthetic data, no database)."""
import dataclasses
import datetime as dt
import json
import tempfile
from pathlib import Path
from unittest import TestCase

import numpy as np
import pandas as pd
from momentum_fixtures import path_minutes
from test_momentum_runner import synthetic_snapshot
from test_momentum_walkforward import PROGRAM
from dataminer.momentum._program import FilterSpec, FoldSpec
from dataminer.momentum._program_run import (INTERPRETATIONS, SURVIVORSHIP, develop, holdout, holdout_config)
from dataminer.momentum._runner import (RunGuardError, check_holdout, freeze_program, render_program_report,
                                        write_holdout_done)

FOLDS = FoldSpec(train_start=dt.date(2009, 1, 2), first_test=dt.date(2010, 1, 1), months=3, embargo_sessions=21,
                 confirmatory_from=dt.date(2010, 4, 1), last_test_end=dt.date(2010, 6, 30))
SMALL = dataclasses.replace(PROGRAM, grid=[dataclasses.replace(PROGRAM.b0, reduce_day=d) for d in (3, 4, 5)],
                            folds=FOLDS, holdout=(dt.date(2010, 7, 1), dt.date(2010, 8, 12)), n_boot=200,
                            filters={'regime': FilterSpec('regime', {}, 'both'),
                                     'adr4': FilterSpec('adr4', {'adr_min': 0.04})})


def poisoned(frame):
    """Holdout-period prices scrambled: a development run that reads them would change."""
    out = frame.copy()
    later = out['date'] > pd.Timestamp(FOLDS.last_test_end)
    shock = np.random.default_rng(5).uniform(0.5, 1.5, later.sum())
    for col in ('open', 'high', 'low', 'close', 'raw_open', 'raw_high', 'raw_low', 'raw_close'):
        out.loc[later, col] = out.loc[later, col] * shock
    return out


class TestDevelop(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frame = synthetic_snapshot()
        cls.summary, cls.tables = develop(SMALL, cls.frame, None, lambda fold: None)

    def test_develop_never_reads_holdout_dates(self):
        summary, tables = develop(SMALL, poisoned(self.frame), None, lambda fold: None)
        self.assertEqual(json.dumps(summary, default=str, sort_keys=True),
                         json.dumps(self.summary, default=str, sort_keys=True))
        pd.testing.assert_frame_equal(tables['grid_trades'], self.tables['grid_trades'])
        self.assertLessEqual(self.tables['grid_trades']['exit_date'].max(), pd.Timestamp(FOLDS.last_test_end))
        self.assertLessEqual(self.summary['data_end'], str(FOLDS.last_test_end))  # nothing later was even loaded

    def test_summary_has_every_part(self):
        s = self.summary
        self.assertEqual(len(s['folds']), 2)
        self.assertEqual(len(s['grid']), len(SMALL.grid) * 2)
        self.assertEqual(set(s['tiers']), {'development', 'confirmatory'})
        self.assertEqual(set(s['filters']), {'regime', 'adr4'})
        self.assertEqual(set(self.tables['control_trades']['control']), {'selected', 'donchian_20', 'rs_trend'})
        self.assertTrue(all('holm_pass' in v for v in s['filters'].values()))
        self.assertIn(s['holdout_point'], [dataclasses.asdict(p) for p in SMALL.grid])
        self.assertIn(s['tiers']['confirmatory']['selected']['outcome'], {'pass', 'fail', 'inconclusive'})

    def test_report_lists_every_grid_point_and_caveat(self):
        meta = {'snapshot_sha256': 's', 'config_hash': 'c', 'commit': 'k', 'minute_sha256': 'm'}
        text = render_program_report(self.summary, meta)
        grid_rows = [line for line in text.splitlines() if line.startswith('| ') and '| development |' in line
                     or line.startswith('| ') and '| confirmatory |' in line]
        self.assertGreaterEqual(len(grid_rows), len(SMALL.grid) * 2)
        for needle in [SURVIVORSHIP, *INTERPRETATIONS, 'development', 'confirmatory', 'Holm', 'holdout point']:
            self.assertIn(needle, text)


class TestHoldout(TestCase):
    def test_holdout_config_adds_every_passing_filter(self):
        cfg, regime = holdout_config(SMALL, SMALL.b0, ['regime', 'adr4'])
        self.assertEqual((cfg.adr_min, regime), (0.04, 'both'))
        self.assertEqual(holdout_config(SMALL, SMALL.b0, [])[1], 'off')

    def test_holdout_trades_only_the_holdout_window(self):
        result, trades = holdout(SMALL, synthetic_snapshot(), SMALL.b0, [], None)
        if len(trades):
            self.assertTrue((trades['signal_date'] >= pd.Timestamp(SMALL.holdout[0])).all())
        self.assertIn(result['result']['outcome'], {'pass', 'fail', 'inconclusive'})


class TestGuards(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.registry, self.lock, self.done = d / 'program.yaml', d / 'program.lock', d / 'holdout.done'
        self.registry.write_text('version: 1\n')
        self.summary = {'holdout_point': dataclasses.asdict(SMALL.b0), 'holdout_filters': ['regime']}

    def tearDown(self):
        self.tmp.cleanup()

    def freeze(self):
        freeze_program(self.lock, self.registry, 'cfg', 'commit', 'minutes', self.summary, self.done)

    def test_holdout_refuses_without_freeze(self):
        with self.assertRaisesRegex(RunGuardError, 'freeze'):
            check_holdout(self.lock, self.registry, 'cfg', self.done)

    def test_frozen_lock_carries_the_rule(self):
        self.freeze()
        lock = check_holdout(self.lock, self.registry, 'cfg', self.done)
        self.assertEqual((lock['holdout_point'], lock['holdout_filters']), (self.summary['holdout_point'], ['regime']))

    def test_holdout_refuses_a_changed_registry_or_config(self):
        self.freeze()
        with self.assertRaisesRegex(RunGuardError, 'config'):
            check_holdout(self.lock, self.registry, 'other', self.done)
        self.registry.write_text('version: 2\n')
        with self.assertRaisesRegex(RunGuardError, 'registry'):
            check_holdout(self.lock, self.registry, 'cfg', self.done)

    def test_holdout_runs_once(self):
        self.freeze()
        write_holdout_done(self.done, {'outcome': 'fail'})
        with self.assertRaisesRegex(RunGuardError, 'once'):
            check_holdout(self.lock, self.registry, 'cfg', self.done)
        with self.assertRaisesRegex(RunGuardError, 'holdout'):
            self.freeze()  # no refreezing after the holdout ran


from dataminer.momentum._program_run import (develop_frame, evaluate, grid_summary, holdout_pick, oos_trades,
                                              proxy_count, tier_months)
from dataminer.momentum._walkforward import fold_calendar

SESSIONS = pd.bdate_range('2018-05-01', '2025-11-28')
THREE = dataclasses.replace(PROGRAM, grid=SMALL.grid)
REAL_FOLDS = fold_calendar(SESSIONS, PROGRAM.folds)


def table(rows):
    """rows: (point_id, signal, exit, r, covered) → trade-table frame."""
    f = pd.DataFrame(rows, columns=['point_id', 'signal_date', 'exit_date', 'r_net', 'covered'])
    f['signal_date'], f['exit_date'] = pd.to_datetime(f['signal_date']), pd.to_datetime(f['exit_date'])
    f['month'] = f['signal_date'].dt.to_period('M')
    f['r_net_2x'] = f['r_net'] - 0.1
    return f


class TestDevelopHelpers(TestCase):
    def test_develop_frame_keeps_the_last_test_day(self):
        f = pd.DataFrame({'date': pd.to_datetime(['2025-11-28', '2025-11-30', '2025-12-01'])})
        self.assertEqual(len(develop_frame(f, PROGRAM)), 2)

    def test_tier_months(self):
        dev, conf = (tier_months(REAL_FOLDS, PROGRAM, t) for t in ('development', 'confirmatory'))
        self.assertEqual((str(dev[0]), str(dev[-1]), len(dev)), ('2020-07', '2023-07', 37))
        self.assertEqual((str(conf[0]), str(conf[-1]), len(conf)), ('2023-08', '2025-11', 28))

    def test_oos_trades_take_each_folds_pick(self):
        f0, f1 = REAL_FOLDS[0], REAL_FOLDS[1]
        t = table([(0, f0.test_lo, f0.test_hi, 1.0, True), (1, f0.test_lo, f0.test_hi, 2.0, True),
                   (0, f1.test_lo, f1.test_hi, 3.0, True), (1, f1.test_lo, f1.test_hi, 4.0, True),
                   (1, f1.test_lo, f1.test_hi, 9.0, False)])
        picks = {f0.fold_id: THREE.grid[0], f1.fold_id: THREE.grid[1]}
        out = oos_trades(t, [f0, f1], picks, THREE.grid)
        self.assertEqual(list(out['r_net']), [1.0, 4.0])
        self.assertEqual(list(out['fold_id']), [0, 1])
        self.assertEqual(proxy_count(t, [f0, f1], picks, THREE.grid), 1)

    def test_holdout_pick_purges_before_the_holdout(self):
        cutoff = SESSIONS[-64]  # 63 sessions between it and the holdout start
        early = SESSIONS[0]  # training starts at the first session
        rows = [(0, early, cutoff, 1.0, True)] * 20 + [(1, early, SESSIONS[-63], 1.0, True)] * 20
        # point 1 (= B0) would tie point 0 and win the tie if its trades, closed after the cutoff, counted
        self.assertEqual(holdout_pick(table(rows), SESSIONS, dataclasses.replace(THREE, b0=THREE.grid[1])),
                         THREE.grid[0])

    def test_grid_summary_by_tier(self):
        dev, conf = REAL_FOLDS[0], REAL_FOLDS[-1]
        t = table([(0, dev.test_lo, dev.test_hi, 1.0, True), (0, conf.test_lo, conf.test_hi, 3.0, True),
                   (0, conf.test_lo, conf.test_hi, 5.0, True), (1, conf.test_lo, conf.test_hi, 7.0, False)])
        rows = {(r['point_id'], r['tier']): r for r in grid_summary(t, REAL_FOLDS, THREE)}
        self.assertEqual(len(rows), 6)
        self.assertEqual((rows[0, 'development']['trades'], rows[0, 'development']['mean_r']), (1, 1.0))
        self.assertEqual((rows[0, 'confirmatory']['trades'], rows[0, 'confirmatory']['mean_r']), (2, 4.0))
        self.assertEqual(rows[1, 'confirmatory']['trades'], 0)

    def test_evaluate_reports_each_environment(self):
        months = list(pd.period_range('2024-01', periods=3, freq='M'))
        envs = {months[0]: 'bull', months[1]: 'bull', months[2]: 'bear'}
        t = table([(0, '2024-01-10', '2024-01-20', 1.0, True), (0, '2024-03-05', '2024-03-09', -1.0, True),
                   (0, '2023-12-01', '2023-12-09', 9.0, True)])  # outside the months: ignored
        out = evaluate(t, months, envs, dataclasses.replace(PROGRAM, n_boot=50))
        self.assertEqual(out['environments']['bull'], {'months': 2, 'trades': 1, 'mean_r': 1.0})
        self.assertEqual(out['environments']['bear'], {'months': 1, 'trades': 1, 'mean_r': -1.0})
        self.assertEqual(out['environments']['range'], {'months': 0, 'trades': 0, 'mean_r': None})
        self.assertEqual(out['concentration']['trades'], 2)


class TestDailyControls(TestCase):
    def test_controls_and_their_baseline_trade_on_daily_bars(self):
        from dataminer.momentum._program_run import control_table
        from dataminer.momentum._research import build_universe
        from dataminer.momentum._program_run import scan_config
        u = build_universe(synthetic_snapshot(), scan_config(SMALL))
        folds = fold_calendar(u.sessions, FOLDS)
        picks = {f.fold_id: SMALL.b0 for f in folds}
        table = control_table(SMALL, u, folds, picks)  # no minute source: none is needed
        self.assertEqual(set(table['control']), {'selected', 'donchian_20', 'rs_trend'})
        self.assertEqual(set(table['entry_basis']), {'daily'})
        self.assertTrue(table['covered'].all())  # every arm is daily, so every trade is comparable


class TestGatedDevelop(TestCase):
    @classmethod
    def setUpClass(cls):
        from dataminer.momentum._program import FilterTest
        cls.program = dataclasses.replace(SMALL, filters={'health': FilterSpec('health', {}, 'health'),
                                                          'qqq_fast': FilterSpec('qqq_fast', {}, 'qqq_fast')},
                                          filter_test=FilterTest('all', 'per_month'))
        frame = synthetic_snapshot()
        minutes = path_minutes(frame)
        cls.summary, cls.tables = develop(cls.program, frame, minutes, lambda fold: minutes)

    def test_gates_are_tested_per_month_over_every_month(self):
        from dataminer.momentum._walkforward import holm
        filters = self.summary['filters']
        self.assertEqual(set(filters), {'health', 'qqq_fast'})
        self.assertTrue(all(v['months'] == 6 for v in filters.values()))  # both former tiers
        passed = holm({k: v['month_p'] for k, v in filters.items()}, SMALL.thresholds.holm_alpha)
        self.assertEqual({k: v['holm_pass'] for k, v in filters.items()}, passed)

    def test_health_gated_trades_were_signalled_on_healthy_days(self):
        health = self.tables['breakout_health'].set_index('date')['health']
        self.assertTrue(health.notna().any())
        arms = self.tables['filter_trades']
        gated = arms[arms['filter'] == 'health']
        self.assertTrue((health.reindex(gated['signal_date']) > 0).all())

    def test_each_arm_reports_r_per_month_by_environment(self):
        env = self.summary['filters_env']
        self.assertEqual(set(env), {'none', 'health', 'qqq_fast'})
        self.assertEqual(set(env['none']), {'all', 'bull', 'bear', 'range'})
        arms = self.tables['filter_trades']
        none = arms[(arms['filter'] == 'none') & arms['covered']]
        self.assertGreater(len(none), 0)
        self.assertAlmostEqual(env['none']['all'], none['r_net'].sum() / 6)

    def test_report_shows_r_per_month(self):
        meta = {'snapshot_sha256': 's', 'config_hash': 'c', 'commit': 'k', 'minute_sha256': 'm'}
        text = render_program_report(self.summary, meta)
        self.assertIn('R/month diff', text)
        self.assertIn('Filters, all walk-forward months (Holm on R per month)', text)

    def test_every_table_is_written_including_health(self):
        from dataminer.momentum._runner import write_tables
        with tempfile.TemporaryDirectory() as d:
            write_tables(self.tables, Path(d))
            written = {p.stem for p in Path(d).glob('*.parquet')}
            self.assertIn('breakout_health', written)
            self.assertEqual(written, {k for k, v in self.tables.items() if len(v)})
            back = pd.read_parquet(Path(d) / 'breakout_health.parquet')
            self.assertEqual(list(back.columns), ['date', 'health'])

    def test_holdout_with_the_health_gate_builds_its_own_health(self):
        frame = synthetic_snapshot()
        result, _ = holdout(self.program, frame, SMALL.b0, ['health'], path_minutes(frame))
        self.assertIn('result', result)


class TestFreezeAndHoldoutWiring(TestCase):
    def test_per_month_freeze_needs_bear_and_range_not_worse(self):
        from dataminer.momentum._program import FilterTest
        from dataminer.momentum._program_run import freeze_filters
        filters = {'a': {'holm_pass': True}, 'b': {'holm_pass': True}, 'c': {'holm_pass': False}}
        env = {'none': {'bear': 1.0, 'range': 2.0}, 'a': {'bear': 1.0, 'range': float('nan')},
               'b': {'bear': 0.5, 'range': 3.0}, 'c': {'bear': 9.0, 'range': 9.0}}
        v2 = dataclasses.replace(SMALL, filter_test=FilterTest('all', 'per_month'))
        self.assertEqual(freeze_filters(v2, filters, env), ['a'])  # b loses in bear months; c failed Holm
        self.assertEqual(freeze_filters(SMALL, filters, env), ['a', 'b'])  # v1: Holm alone

    def test_health_start_refuses_a_short_history(self):
        from dataminer.momentum._program_run import health_start
        sessions = pd.bdate_range('2024-01-01', periods=100)
        self.assertEqual(health_start(sessions, sessions[50]), sessions[10])
        with self.assertRaises(ValueError):
            health_start(sessions, sessions[39])

    def test_holdout_cutoff_is_the_one_the_holdout_point_was_picked_with(self):
        from dataminer.momentum._program_run import develop_frame, holdout_cutoff, scan_config
        from dataminer.momentum._research import build_universe
        frame = synthetic_snapshot()
        u = build_universe(develop_frame(frame, SMALL), scan_config(SMALL))
        self.assertEqual(holdout_cutoff(frame, SMALL), u.sessions[-(SMALL.folds.embargo_sessions + 1)])

    def test_fetch_plans_every_day_a_health_holdout_asks_for(self):
        from dataminer.momentum._program import FilterTest
        from dataminer.momentum._program_run import ask_holdout_days, scan_config
        from dataminer.momentum._research import build_universe
        program = dataclasses.replace(SMALL, holdout=(dt.date(2010, 3, 1), dt.date(2010, 5, 31)),
                                      filters={'health': FilterSpec('health', {}, 'health')},
                                      filter_test=FilterTest('all', 'per_month'))
        frame = synthetic_snapshot()
        planned, used = set(), set()
        ask_holdout_days(program, build_universe(frame, scan_config(program)),
                         lambda ticker, day: planned.add((ticker, day)))
        holdout(program, frame, program.b0, ['health'], lambda ticker, day: used.add((ticker, day)))
        self.assertTrue(used)
        self.assertLessEqual(used, planned)
