"""Research-program registry: grid, B0, filters (no database)."""
import tempfile
from pathlib import Path
from unittest import TestCase

import yaml
from dataminer.momentum import MomentumConfig
from dataminer.momentum._program import GridPoint, load_program, neighbours

REGISTRY = Path(__file__).parents[1] / 'examples' / 'momentum_validation' / 'program.yaml'


class TestProgramRegistry(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.program = load_program(REGISTRY)

    def test_grid_has_144_points_in_registry_order(self):
        grid = self.program.grid
        self.assertEqual(len(grid), 144)
        self.assertEqual(len(set(grid)), 144)
        self.assertEqual(grid[0], GridPoint(1, 3, 1 / 3, 10, 0.98, 0.30))
        self.assertEqual(grid[1], GridPoint(1, 3, 1 / 3, 10, 0.98, 0.50))  # last axis varies fastest
        self.assertEqual(grid[-1], GridPoint(30, 5, 0.5, 20, 0.99, 0.50))

    def test_b0_is_a_grid_point(self):
        b0 = self.program.b0
        self.assertEqual(b0, GridPoint(5, 4, 0.5, 10, 0.98, 0.30))
        self.assertIn(b0, self.program.grid)
        self.assertEqual(b0.setup_key, (0.98, 0.30))

    def test_b0_config_is_the_faithful_baseline(self):
        cfg = self.program.b0.config(self.program.base)
        self.assertEqual((cfg.fill, cfg.adr_min, cfg.gap_rule, cfg.emax_cap, cfg.rvol_min, cfg.trend_filter),
                         ('stop_market', 0.0, False, False, 0.0, False))
        self.assertEqual((cfg.orh_minutes, cfg.reduce_day, cfg.reduce_frac, cfg.trend_sma, cfg.rs_min,
                          cfg.impulse_min), (5, 4, 0.5, 10, 0.98, 0.30))
        self.assertEqual(self.program.base_regime, 'off')

    def test_neighbours_differ_in_one_axis_by_one_step(self):
        got = set(neighbours(self.program.b0, self.program.grid))
        b = dict(orh_minutes=5, reduce_day=4, reduce_frac=0.5, trend_sma=10, rs_min=0.98, impulse_min=0.30)
        want = {GridPoint(**(b | {k: v})) for k, v in [('orh_minutes', 1), ('orh_minutes', 30), ('reduce_day', 3),
                                                       ('reduce_day', 5), ('reduce_frac', 1 / 3), ('trend_sma', 20),
                                                       ('rs_min', 0.99), ('impulse_min', 0.50)]}
        self.assertEqual(got, want)
        corner = self.program.grid[0]
        self.assertEqual(len(neighbours(corner, self.program.grid)), 6)  # one step up on every axis

    def test_filters_map_to_config_and_regime(self):
        base = self.program.b0.config(self.program.base)
        expect = {'regime': ({}, 'both'), 'adr4': ({'adr_min': 0.04}, 'off'),
                  'emax_cap': ({'emax_cap': True}, 'off'), 'gap': ({'gap_rule': True}, 'off'),
                  'rvol15': ({'rvol_min': 1.5}, 'off'), 'trend_leader': ({'trend_filter': True}, 'off')}
        self.assertEqual(set(self.program.filters), set(expect))
        for name, (changes, regime) in expect.items():
            with self.subTest(name):
                cfg, got_regime = self.program.filters[name].apply(base, self.program.base_regime)
                self.assertEqual(got_regime, regime)
                diff = {k: getattr(cfg, k) for k in vars(cfg) if getattr(cfg, k) != getattr(base, k)}
                self.assertEqual(diff, changes)

    def test_folds_and_thresholds(self):
        p = self.program
        self.assertEqual((p.folds.months, p.folds.embargo_sessions, str(p.folds.first_test),
                          str(p.folds.confirmatory_from), str(p.folds.last_test_end), str(p.folds.train_start)),
                         (6, 63, '2020-07-01', '2023-08-01', '2025-11-30', '2018-05-01'))
        self.assertEqual((p.thresholds.min_cell_trades, p.thresholds.holm_alpha, p.thresholds.env_min_months,
                          p.thresholds.env_min_trades), (20, 0.05, 6, 15))
        self.assertEqual((p.budget_usd, str(p.holdout[0]), str(p.holdout[1])), (15, '2025-12-01', '2026-11-30'))

    def test_unknown_key_is_refused(self):
        raw = yaml.safe_load(REGISTRY.read_text())
        for where, bad in [('top', raw | {'extra': 1}),
                           ('base', raw | {'base': raw['base'] | {'nope': 1}}),
                           ('grid', raw | {'grid': raw['grid'] | {'nope': [1]}}),
                           ('filter', raw | {'filters': raw['filters'] | {'x': {'config': {}, 'oops': 1}}}),
                           ('filter config', raw | {'filters': raw['filters'] | {'x': {'config': {'nope': 1}}}}),
                           ('thresholds', raw | {'thresholds': raw['thresholds'] | {'nope': 1}})]:
            with self.subTest(where), tempfile.TemporaryDirectory() as d:
                path = Path(d) / 'p.yaml'
                path.write_text(yaml.safe_dump(bad))
                with self.assertRaisesRegex(ValueError, 'nope|extra|oops'):
                    load_program(path)

    def test_b0_must_be_on_the_grid(self):
        raw = yaml.safe_load(REGISTRY.read_text())
        bad = raw | {'b0': raw['b0'] | {'reduce_frac': 0.4}}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'p.yaml'
            path.write_text(yaml.safe_dump(bad))
            with self.assertRaisesRegex(ValueError, 'b0'):
                load_program(path)

    def test_grid_point_config_overrides_only_its_axes(self):
        base = MomentumConfig()
        cfg = GridPoint(30, 3, 1 / 3, 20, 0.99, 0.50).config(base)
        self.assertEqual((cfg.orh_minutes, cfg.reduce_day, cfg.trend_sma, cfg.fill), (30, 3, 20, base.fill))


import dataclasses
from unittest import mock

import pandas as pd
import test_momentum_sim as sim
from test_momentum_runner import synthetic_snapshot
from dataminer.momentum._program import TABLE_COLUMNS, covered_setups, trade_table
from dataminer.momentum._research import build_universe, find_setups, regime_filter, simulate_all


def small_universe():
    program = load_program(REGISTRY)
    loose = dataclasses.replace(program.base, rs_min=0.98, adr_min=0.0)
    return program, build_universe(synthetic_snapshot(), loose)


class TestCoverage(TestCase):
    def test_coverage_ignores_parameters(self):
        frame = sim.bars([(49.80, 50.60, 49.60, 50.40), *sim.UP])
        s = sim.setup_for(frame)
        other = dataclasses.replace(s, setup_id='other', ticker='Y')
        none = dataclasses.replace(s, setup_id='none', ticker='Z')
        good, bad = sim.minute_bars(frame, sim.DIP_FIRST), sim.minute_bars(frame, sim.DIP_FIRST, scale=2.0)
        lookup = {'X': good, 'Y': bad, 'Z': None}
        got = covered_setups([s, other, none], {'X': frame, 'Y': frame, 'Z': frame}, lambda tk, day: lookup[tk])
        self.assertEqual(got, {'sid'})

    def test_no_minute_source_covers_nothing(self):
        frame = sim.bars([(49.80, 50.60, 49.60, 50.40), *sim.UP])
        self.assertEqual(covered_setups([sim.setup_for(frame)], {'X': frame}, None), set())


class TestTradeTable(TestCase):
    def test_table_has_one_block_per_point(self):
        program, u = small_universe()
        lo, hi = u.sessions[200], u.sessions[-1]
        from dataminer.momentum._research import find_setups_many
        with mock.patch('dataminer.momentum._program.find_setups_many', wraps=find_setups_many) as found:
            table = trade_table(program, u, None, lo, hi)
        found.assert_called_once()
        requests = found.call_args.args[1]
        self.assertEqual(sorted((cfg.rs_min, cfg.impulse_min) for cfg, *_ in requests),
                         [(0.98, 0.3), (0.98, 0.5), (0.99, 0.3), (0.99, 0.5)])
        self.assertEqual(list(table.columns), TABLE_COLUMNS)
        self.assertLessEqual(set(table['point_id']), set(range(144)))
        loose = table[table['point_id'] == program.grid.index(program.b0)]
        self.assertGreater(len(loose), 0)
        # orh_minutes only matters with minute bars: without a source every orh value gives the same trades
        twin = program.grid.index(dataclasses.replace(program.b0, orh_minutes=30))
        self.assertEqual(list(loose['r_net']), list(table[table['point_id'] == twin]['r_net']))
        self.assertFalse(table['covered'].any())

    def test_exit_date_and_costs_recorded(self):
        program, u = small_universe()
        small = dataclasses.replace(program, grid=[program.b0])
        table = trade_table(small, u, None, u.sessions[200], u.sessions[-1])
        self.assertTrue((table['exit_date'] >= table['entry_date']).all())
        self.assertTrue((table['entry_date'] > table['signal_date']).all())
        regime = regime_filter(u, small.base_regime)
        setups, _ = find_setups(u, small.b0.config(small.base), u.sessions[200], u.sessions[-1])
        rerun = simulate_all(setups, u.panel, small.b0.config(small.base), stop_mode='minute', cost_mult=2.0,
                             regime=regime)
        self.assertEqual([round(t.r_net, 12) for _, t in rerun], [round(x, 12) for x in table['r_net_2x']])
        self.assertEqual(list(table['month']), [d.to_period('M') for d in table['signal_date']])
        self.assertEqual(set(table['entry_basis']), {'daily'})


class TestLooseUniverse(TestCase):
    def test_tighter_point_sees_only_its_own_scan_rows(self):
        program, loose_u = small_universe()
        tight = dataclasses.replace(program.base, rs_min=0.99, adr_min=0.04)
        tight_u = build_universe(synthetic_snapshot(), tight)
        lo, hi = loose_u.sessions[200], loose_u.sessions[-1]
        from_loose, _ = find_setups(loose_u, tight, lo, hi)
        from_tight, _ = find_setups(tight_u, tight, lo, hi)
        self.assertEqual([s.setup_id for s in from_loose], [s.setup_id for s in from_tight])
        self.assertTrue(all(s.rs_max >= 0.99 and s.adr20 >= 0.04 for s in from_loose))


class TestCoverageEdges(TestCase):
    def test_setup_on_the_last_session_is_not_covered(self):
        frame = sim.bars([(49.80, 50.60, 49.60, 50.40)])
        last = dataclasses.replace(sim.setup_for(frame), t=frame.index[-1])
        self.assertEqual(covered_setups([last], {'X': frame}, lambda tk, day: 1 / 0), set())

    def test_minutes_are_asked_for_the_entry_day(self):
        frame = sim.bars([(49.80, 50.60, 49.60, 50.40), *sim.UP])
        s = sim.setup_for(frame)
        good = sim.minute_bars(frame, sim.DIP_FIRST)
        lookup = lambda tk, day: good if day == sim.day(frame, 1) else None
        self.assertEqual(covered_setups([s], {'X': frame}, lookup), {'sid'})


class TestTableRows(TestCase):
    def test_exit_date_is_the_last_exit(self):
        from dataminer.momentum._program import table_rows
        frame = sim.bars([sim.D, *sim.UP, (51.5, 52.0, 51.4, 51.9), (51.9, 52.0, 49.0, 49.5)])  # sell part day 5, stop day 6
        s = sim.setup_for(frame)
        trade = sim.simulate_trade(frame, s, sim.CFG)
        self.assertGreater(len(trade.exits), 1)  # a partial sale, then the rest
        row, = table_rows([(s, trade)], {'sid'}, point_id=7)
        self.assertEqual((row['exit_date'], row['entry_date'], row['point_id'], row['covered']),
                         (trade.exits[-1][0], trade.entry_date, 7, True))
        self.assertNotEqual(trade.exits[0][0], trade.exits[-1][0])


class TestRegistryEdges(TestCase):
    def test_missing_axis_is_refused(self):
        raw = yaml.safe_load(REGISTRY.read_text())
        del raw['grid']['trend_sma']
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'p.yaml'
            path.write_text(yaml.safe_dump(raw))
            with self.assertRaisesRegex(ValueError, 'missing axes.*trend_sma'):
                load_program(path)

    def test_single_exit_trade_row(self):
        from dataminer.momentum._program import table_rows
        frame = sim.bars([(49.80, 50.50, 49.00, 49.10)])  # stopped on the entry day
        s = sim.setup_for(frame)
        trade = sim.simulate_trade(frame, s, sim.CFG)
        self.assertEqual(len(trade.exits), 1)
        self.assertEqual(table_rows([(s, trade)], set(), point_id=0)[0]['exit_date'], trade.exits[0][0])


class TestParallelSetups(TestCase):
    def test_forked_search_matches_the_serial_one(self):
        from dataminer.momentum._research import find_setups_many
        program, u = small_universe()
        lo, hi = u.sessions[200], u.sessions[-1]
        cfgs = [p.config(program.base) for p in (program.b0, dataclasses.replace(program.b0, rs_min=0.99))]
        requests = [(cfg, lo, hi) for cfg in cfgs]
        serial = [[s.setup_id for s in found] for found in find_setups_many(u, requests, workers=1)]
        forked = [[s.setup_id for s in found] for found in find_setups_many(u, requests, workers=2)]
        self.assertEqual(serial, forked)
        self.assertEqual(serial, [[s.setup_id for s in find_setups(u, cfg, lo, hi)[0]] for cfg in cfgs])
        self.assertGreater(len(serial[0]), len(serial[1]))


class TestFilterTest(TestCase):
    def test_v1_defaults_to_per_trade_on_confirmatory_months(self):
        from dataminer.momentum._program import FilterTest
        self.assertEqual(load_program(REGISTRY).filter_test, FilterTest('confirmatory', 'per_trade'))

    def test_v2_registry_tests_the_two_gates_per_month_on_all_months(self):
        from dataminer.momentum._program import FilterTest
        v2 = load_program(REGISTRY.with_name('program_v2.yaml'))
        self.assertEqual({k: f.regime for k, f in v2.filters.items()}, {'health': 'health', 'qqq_fast': 'qqq_fast'})
        self.assertEqual(v2.filter_test, FilterTest('all', 'per_month'))
        v1 = load_program(REGISTRY)
        self.assertEqual((v2.grid, v2.b0, v2.folds, v2.holdout), (v1.grid, v1.b0, v1.folds, v1.holdout))

    def test_bad_filter_test_is_refused(self):
        raw = yaml.safe_load(REGISTRY.read_text())
        for bad in [{'months': 'some'}, {'metric': 'sharpe'}, {'nope': 1}]:
            with self.subTest(bad), tempfile.TemporaryDirectory() as d:
                path = Path(d) / 'p.yaml'
                path.write_text(yaml.safe_dump(raw | {'filter_test': bad}))
                with self.assertRaisesRegex(ValueError, 'filter_test'):
                    load_program(path)
