"""Research-program development run, holdout and guards (synthetic data, no database)."""
import dataclasses
import datetime as dt
import json
import tempfile
from pathlib import Path
from unittest import TestCase

import numpy as np
import pandas as pd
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
