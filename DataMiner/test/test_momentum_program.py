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
