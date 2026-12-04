"""Momentum breakout: experiment registry guards, report and the research pipeline on a synthetic snapshot."""
import dataclasses
import json
import tempfile
from pathlib import Path
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.momentum import MomentumConfig, config_hash
from dataminer.momentum._research import (fallback_count, Universe, _group_rows, _in, _portfolio, _worst_diff, build_universe, control_setups,
                                          equity_metrics, find_setups, r_frame, regime_filter, run_segment,
                                          simulate_all, summarise, trade_metrics)

import test_momentum_sim as sim
from dataminer.momentum._runner import (COVER_ITEMS, RunGuardError, check_can_run, freeze, md_table, render_report,
                                        verdict_line, write_final_done)

REGISTRY = """version: 1
main: {stop_mode: open, regime: both}
controls: [donchian_20, donchian_55, rs_trend, spy_buy_hold, cash]
ablations:
  regime_off: {regime: 'off'}
  stop_low: {stop_mode: low}
cost_mult: [1, 2]
n_boot: 200
seed: 0
deferred_to_phase_b: [rvol, orh_pivot_double_confirm, earnings_filter]
"""


class Dirs:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.registry = root / 'experiments.yaml'
        self.registry.write_text(REGISTRY)
        self.lock = root / 'registry.lock'
        self.runs = root / 'runs'
        self.runs.mkdir()


class TestGuards(TestCase):
    def setUp(self):
        self.d = Dirs()
        self.h = config_hash(MomentumConfig())

    def tearDown(self):
        self.d.tmp.cleanup()

    def guard(self, segment, cfg_hash=None):
        check_can_run(segment, self.d.runs, self.d.lock, self.d.registry, cfg_hash or self.h)

    def test_train_runs_without_lock(self):
        self.guard('train')

    def test_validation_refuses_without_lock(self):
        with self.assertRaisesRegex(RunGuardError, 'freeze'):
            self.guard('validation')
        freeze(self.d.lock, self.d.registry, self.h, self.d.runs)
        self.guard('validation')

    def test_lock_must_match_registry_and_config(self):
        freeze(self.d.lock, self.d.registry, self.h, self.d.runs)
        with self.assertRaisesRegex(RunGuardError, 'config'):
            self.guard('validation', cfg_hash='0' * 16)
        self.d.registry.write_text(REGISTRY + '# edited\n')
        with self.assertRaisesRegex(RunGuardError, 'registry'):
            self.guard('final')

    def test_freeze_refuses_after_validation_results(self):
        (self.d.runs / f'validation-{self.h}').mkdir()
        with self.assertRaisesRegex(RunGuardError, 'validation'):
            freeze(self.d.lock, self.d.registry, self.h, self.d.runs)
        self.assertFalse(self.d.lock.exists())

    def test_freeze_records_hashes(self):
        freeze(self.d.lock, self.d.registry, self.h, self.d.runs)
        lock = json.loads(self.d.lock.read_text())
        self.assertEqual(lock['config_hash'], self.h)
        self.assertEqual(len(lock['registry_sha256']), 64)

    def test_final_runs_once(self):
        freeze(self.d.lock, self.d.registry, self.h, self.d.runs)
        self.guard('final')
        (self.d.runs / f'final-{self.h}').mkdir()
        with self.assertRaisesRegex(RunGuardError, 'once'):
            self.guard('final')

    def test_final_done_records_result(self):
        path = write_final_done(self.d.runs, 'snap', 'abc123', ['few_trades'])
        self.assertEqual(json.loads(path.read_text()),
                         {'snapshot_sha256': 'snap', 'commit': 'abc123', 'veto': ['few_trades']})

    def test_unknown_segment_rejected(self):
        with self.assertRaises(RunGuardError):
            self.guard('test')


class TestReport(TestCase):
    def test_verdict_line_format(self):
        self.assertEqual(verdict_line(['few_trades', 'cost_2x']), 'VERDICT: VETOED (few_trades, cost_2x)')
        self.assertEqual(verdict_line([]),
                         'VERDICT: NOT VETOED — proceed to phase B (paper); not a PRD §13 acceptance')

    def test_md_table(self):
        rows = [{'rule': 'main', 'mean': 0.123456, 'lo95': float('nan'), 'trades': 7}]
        self.assertEqual(md_table(rows), '| rule | mean | lo95 | trades |\n|---|---|---|---|\n| main | 0.1235 | n/a | 7 |')
        self.assertEqual(md_table([]), '_none_')

    def test_report_header_shows_minute_provenance(self):
        meta = {'snapshot_sha256': 's' * 64, 'config_hash': 'c' * 16, 'commit': 'abc', 'segment': 'train',
                'minute_sha256': 'm' * 64, 'minute_fallbacks': 3}
        text = render_report(meta, [], [])
        self.assertIn('minute data sha256: `' + 'm' * 64 + '` (3 minute-mode trades on the daily fallback)', text)

    def test_report_header_without_a_fallback_count_says_zero(self):
        meta = {'snapshot_sha256': 's' * 64, 'config_hash': 'c' * 16, 'commit': 'abc', 'segment': 'train',
                'minute_sha256': 'm' * 64}
        self.assertIn('(0 minute-mode trades on the daily fallback)', render_report(meta, [], []))

    def test_report_cover_lists_unmet_prd_items(self):
        text = render_report({'snapshot_sha256': 's' * 64, 'config_hash': 'c' * 16, 'commit': 'abc',
                              'segment': 'train'}, [('Main', 'body text')], ['negative_ci'])
        for item in COVER_ITEMS:
            self.assertIn(item, text)
        for needle in ('survivorship', '2025-03-18', 'dividend', '99%', 'earnings', '1-minute', 'not modelled'):
            self.assertIn(needle, text.lower())
        self.assertIn('s' * 64, text)
        self.assertIn('## Main', text)
        self.assertEqual(text.rstrip().splitlines()[-1], 'VERDICT: VETOED (negative_ci)')


def synthetic_snapshot(n_names=110, n_days=420, seed=3):
    """Random-walk equities plus ^SPX/SPY/QQQ rows, in snapshot shape."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range('2009-01-02', periods=n_days)
    frames = []
    for i in range(n_names):
        c = 20 * np.exp(np.cumsum(rng.normal(0.001 + 0.00002 * i, 0.025, n_days)))
        frames.append(pd.DataFrame({'ticker': f'T{i:03d}', 'date': days, 'quote_type': 'EQUITY',
                                    'sector': f'S{i % 7}', 'close': c, 'volume': 2e6}))
    for idx in ('^SPX', 'SPY', 'QQQ'):
        frames.append(pd.DataFrame({'ticker': idx, 'date': days, 'quote_type': 'ETF', 'sector': '',
                                    'close': 100 * np.exp(np.linspace(0, 0.4, n_days)), 'volume': 1e8}))
    f = pd.concat(frames, ignore_index=True)
    f['open'] = f.groupby('ticker')['close'].shift(1).fillna(f['close'])
    f['high'] = np.maximum(f['open'], f['close']) * 1.02
    f['low'] = np.minimum(f['open'], f['close']) * 0.98
    for col in ('open', 'high', 'low', 'close', 'volume'):
        f[f'raw_{col}'] = f[col]
    f['dividends'] = f['stock_splits'] = 0.0
    return f


class TestMetrics(TestCase):
    def test_trade_metrics(self):
        r = pd.DataFrame({'r_net': [3.0, -1.0, -1.0, 1.0], 'open_at_end': [False, False, True, False],
                          'hold_days': [10, 1, 3, 6], 'same_day_stop': [False, True, False, False],
                          'entry_basis': ['minute', 'daily', 'minute', 'daily']})
        m = trade_metrics(r)
        self.assertEqual((m['win_rate'], m['avg_win_r'], m['avg_loss_r']), (0.5, 2.0, -1.0))
        self.assertEqual((m['profit_factor'], m['top5pct_share'], m['avg_hold_days']), (2.0, 1.5, 5.0))
        self.assertEqual((m['open_at_end'], m['same_day_stop']), (1, 0.25))
        self.assertEqual(m['minute_share'], 0.5)

    def test_zero_r_is_a_loss_and_small_totals_still_count(self):
        m = trade_metrics(pd.DataFrame({'r_net': [0.6, 0.0, -0.4], 'open_at_end': False, 'hold_days': 1,
                                        'same_day_stop': False, 'entry_basis': 'daily'}))
        self.assertAlmostEqual(m['win_rate'], 1 / 3)
        self.assertAlmostEqual(m['avg_loss_r'], -0.2)
        self.assertAlmostEqual(m['profit_factor'], 1.5)
        self.assertAlmostEqual(m['top5pct_share'], 3.0)

    def test_top_share_undefined_without_positive_total(self):
        for r_net in ([0.5, -0.5], [-1.0, 0.5]):
            m = trade_metrics(pd.DataFrame({'r_net': r_net, 'open_at_end': False, 'hold_days': 1,
                                            'same_day_stop': False, 'entry_basis': 'daily'}))
            self.assertTrue(np.isnan(m['top5pct_share']), r_net)

    def test_trade_metrics_empty(self):
        m = trade_metrics(pd.DataFrame(columns=['r_net', 'open_at_end', 'hold_days', 'same_day_stop',
                                                  'entry_basis']))
        self.assertTrue(np.isnan(m['win_rate']) and np.isnan(m['profit_factor']))
        self.assertEqual(m['open_at_end'], 0)

    def test_equity_metrics(self):
        eq = pd.Series([100.0, 110.0, 99.0, 121.0], index=pd.bdate_range('2024-01-01', periods=4))
        m = equity_metrics(eq)
        self.assertAlmostEqual(m['max_dd'], 99 / 110 - 1)
        self.assertAlmostEqual(m['cagr'], 1.21 ** (252 / 4) - 1)
        rets = eq.pct_change().dropna()
        self.assertAlmostEqual(m['sharpe'], rets.mean() / rets.std() * np.sqrt(252))
        self.assertTrue(np.isnan(m['sortino']))  # a single down day has no sample deviation
        self.assertAlmostEqual(m['calmar'], m['cagr'] / -m['max_dd'])

    def test_sortino_uses_strictly_negative_days(self):
        eq = pd.Series([100.0, 100.0, 99.0, 101.0, 98.0], index=pd.bdate_range('2024-01-01', periods=5))
        rets = eq.pct_change().dropna()
        self.assertAlmostEqual(equity_metrics(eq)['sortino'], rets.mean() / rets[rets < 0].std() * np.sqrt(252))

    def test_no_downside_dispersion_means_no_sortino(self):
        eq = pd.Series([100.0, 50.0, 25.0, 100.0], index=pd.bdate_range('2024-01-01', periods=4))
        self.assertTrue(np.isnan(equity_metrics(eq)['sortino']))

    def test_constant_returns_have_no_sharpe(self):
        eq = pd.Series([100.0, 200.0, 400.0], index=pd.bdate_range('2024-01-01', periods=3))
        self.assertTrue(np.isnan(equity_metrics(eq)['sharpe']))

    def test_single_point_has_no_cagr(self):
        m = equity_metrics(pd.Series([1.0], index=pd.bdate_range('2024-01-01', periods=1)))
        self.assertTrue(np.isnan(m['cagr']))
        self.assertEqual(m['max_dd'], 0.0)

    def test_flat_equity_has_no_ratios(self):
        m = equity_metrics(pd.Series(1.0, index=pd.bdate_range('2024-01-01', periods=5)))
        self.assertEqual((m['cagr'], m['max_dd']), (0.0, 0.0))
        self.assertTrue(np.isnan(m['sharpe']) and np.isnan(m['sortino']) and np.isnan(m['calmar']))


def fake_universe(frame, regime_on=True):
    """One-name universe over the sim fixture's bars; SPY = QQQ rising (regime on) or falling (off)."""
    idx = frame.index
    trend = pd.DataFrame({'close': np.linspace(100, 200, len(idx))[::1 if regime_on else -1]}, index=idx)
    return Universe(panel={'X': frame}, quote_type={'X': 'EQUITY'}, sectors={'X': 'Tech'}, sessions=idx,
                    spy=trend, qqq=trend, scans=pd.DataFrame(columns=['date', 'ticker']),
                    eligible=pd.DataFrame(True, index=idx, columns=['X']))


TWO_EXITS = [sim.D, *sim.UP, (51.6, 52.0, 51.4, 51.8), (51.8, 52.2, 51.6, 52.0)]  # reduce day 4, rest at end
STOP_THEN_RISE = [sim.D, (50.0, 50.1, 49.0, 49.2), (49.3, 50.0, 49.3, 49.9), (49.9, 50.4, 49.8, 50.3),
                  (50.3, 50.8, 50.2, 50.7)]  # stopped on day 2, a new breakout above 49.50 on day 3
ALWAYS = staticmethod(lambda day: True)


def rerun_setup(frame, setup_id='s2'):
    """A second setup signalled on the stop day (t = day 2) with pivot 49.50."""
    return dataclasses.replace(sim.setup_for(frame), setup_id=setup_id, t=frame.index[sim.HIST + 1], pivot=49.5,
                               h_p=49.5, close_t=49.2)


class TestSimulateAll(TestCase):
    def ids(self, frame, setups, regime=ALWAYS):
        return [s.setup_id for s, _ in simulate_all(setups, {'X': frame}, sim.CFG, regime=regime)]

    def test_a_setup_triggers_once(self):
        frame = sim.bars(TWO_EXITS)
        self.assertEqual(self.ids(frame, [sim.setup_for(frame)] * 2), ['sid'])

    def test_higher_score_wins_the_same_day(self):
        frame = sim.bars(TWO_EXITS)
        s = sim.setup_for(frame)
        low, high = dataclasses.replace(s, setup_id='a', score=10.0), dataclasses.replace(s, setup_id='b', score=90.0)
        self.assertEqual(self.ids(frame, [low, high]), ['b'])

    def test_not_reentered_until_the_last_exit(self):
        frame = sim.bars(TWO_EXITS)
        # signalled on the reduce day (day 4); would break out on day 5 if the name were free
        later = dataclasses.replace(sim.setup_for(frame), setup_id='late', t=frame.index[sim.HIST + 4], pivot=52.1,
                                    h_p=52.1, close_t=51.8)
        self.assertEqual(self.ids(frame, [later]), ['late'])
        self.assertEqual(self.ids(frame, [sim.setup_for(frame), later]), ['sid'])

    def test_reentry_allowed_on_the_exit_day(self):
        frame = sim.bars(STOP_THEN_RISE)
        self.assertEqual(self.ids(frame, [sim.setup_for(frame), rerun_setup(frame)]), ['sid', 's2'])

    def test_minute_mode_uses_the_entry_day_minutes(self):
        frame = sim.bars([(49.80, 50.50, 49.60, 50.30), *sim.UP])
        minutes = sim.minute_bars(frame, sim.DIP_FIRST)
        asked = []

        def source(ticker, day):
            asked.append((ticker, day))
            return minutes

        pairs = simulate_all([sim.setup_for(frame)], {'X': frame}, sim.CFG, stop_mode='minute', regime=ALWAYS,
                             minutes=source)
        self.assertEqual(asked, [('X', sim.day(frame, 1))])
        self.assertEqual((pairs[0][1].entry_basis, pairs[0][1].stop0), ('minute', 49.59))

    def test_minute_mode_without_a_source_uses_the_daily_proxy(self):
        frame = sim.bars(TWO_EXITS)
        pairs = simulate_all([sim.setup_for(frame)], {'X': frame}, sim.CFG, stop_mode='minute', regime=ALWAYS)
        self.assertEqual(pairs[0][1].entry_basis, 'daily')

    def test_regime_off_blocks_entries(self):
        frame = sim.bars(TWO_EXITS)
        self.assertEqual(self.ids(frame, [sim.setup_for(frame)], regime=lambda day: False), [])


class TestResearchUnits(TestCase):
    def test_in_is_inclusive(self):
        rows = pd.DataFrame({'date': pd.bdate_range('2024-01-01', periods=5)})
        self.assertEqual(len(_in(rows['date'][1], rows['date'][3], rows)), 3)

    def test_regime_filters(self):
        frame = sim.bars(TWO_EXITS)
        day = frame.index[-1]
        off = fake_universe(frame, regime_on=False)
        self.assertFalse(regime_filter(off, 'both')(day))
        self.assertTrue(regime_filter(off, 'off')(day))
        self.assertTrue(regime_filter(fake_universe(frame), 'spy')(day))

    def test_control_setups_respect_window_segment_and_eligibility(self):
        frame = sim.bars(TWO_EXITS).assign(adr20=0.05, atr14=1.0, adv20=1e8)
        u = fake_universe(frame)
        lo, hi = frame.index[19], frame.index[30]
        got = control_setups(u, {'X': [18, 19, 30, 31]}, 20, sim.CFG, lo, hi)
        self.assertEqual([s.t for s in got], [lo, hi])
        u.eligible.loc[hi, 'X'] = False
        self.assertEqual([s.t for s in control_setups(u, {'X': [19, 30]}, 20, sim.CFG, lo, hi)], [lo])

    def test_r_frame_columns(self):
        frame = sim.bars(STOP_THEN_RISE)
        pairs = simulate_all([sim.setup_for(frame)], {'X': frame}, sim.CFG, regime=ALWAYS)
        u = fake_universe(frame, regime_on=False)
        r = r_frame(pairs, {'train': (frame.index[0], frame.index[-1])}, 'train', u)
        row = r.iloc[0]
        self.assertEqual((row['year'], row['regime'], row['sector'], row['adr_bucket'], row['liquidity']),
                         (2024, 'off', 'Tech', '(0.04, 0.06]', '5bp'))
        self.assertEqual((bool(row['same_day_stop']), row['hold_days']), (False, 2))

    def test_same_day_stop_flag(self):
        frame = sim.bars([(49.80, 50.50, 49.00, 49.50), (49.5, 49.9, 49.4, 49.6)])  # enters then stops on day 1
        pairs = simulate_all([sim.setup_for(frame)], {'X': frame}, sim.CFG, regime=ALWAYS)
        self.assertEqual(pairs[0][1].exits[0][3], 'stop')
        r = r_frame(pairs, {'train': (frame.index[0], frame.index[-1])}, 'train', fake_universe(frame))
        self.assertTrue(bool(r['same_day_stop'].iloc[0]))

    def test_portfolio_ignores_regime_already_applied_to_signals(self):
        frame = sim.bars(TWO_EXITS)
        pairs = simulate_all([sim.setup_for(frame)], {'X': frame}, sim.CFG, regime=ALWAYS)
        out = _portfolio(pairs, fake_universe(frame, regime_on=False), frame.index[0], frame.index[-1])
        self.assertEqual(out['entries'], 1)

    def test_group_rows_count_zero_r_as_a_loss(self):
        r = pd.DataFrame({'year': [2020, 2020], 'r_net': [0.0, 1.0]})
        self.assertEqual(_group_rows(r, 'year'), [{'year': '2020', 'trades': 2, 'mean_r': 0.5, 'win_rate': 0.5}])

    def test_worst_diff_skips_controls_without_trades(self):
        main = pd.DataFrame({'month': ['2020-01', '2020-02'], 'r_net': [1.0, 1.0]})
        weak, strong = main.assign(r_net=0.0), main.assign(r_net=0.5)
        empty = main.head(0)
        reg = {'n_boot': 50, 'seed': 0}
        self.assertAlmostEqual(_worst_diff(main, [weak, empty, strong], reg)['mean'], 0.5)
        self.assertTrue(np.isnan(_worst_diff(main, [empty], reg)['mean']))


class TestPipeline(TestCase):
    def test_segment_run_end_to_end(self):
        cfg = MomentumConfig()
        universe = build_universe(synthetic_snapshot(), cfg)
        segs = {'train': (universe.sessions[200], universe.sessions[-1])}
        setups, funnel = find_setups(universe, cfg, *segs['train'])
        self.assertEqual(funnel['setups'], len(setups))  # the 50-name cap does not bind in this fixture
        self.assertEqual(funnel['watchlist'], len(setups))
        result = run_segment(universe, segs, 'train', cfg, {'main': {'stop_mode': 'open', 'regime': 'both'},
                                                            'controls': ['donchian_20', 'rs_trend', 'spy_buy_hold',
                                                                         'cash'],
                                                            'ablations': {'regime_off': {'regime': 'off'}},
                                                            'cost_mult': [1, 2], 'n_boot': 100, 'seed': 0})
        self.assertEqual(set(result['rules']), {'main', 'main_cost2x', 'donchian_20', 'rs_trend', 'regime_off'})
        self.assertGreater(result['funnel']['scan_rows'], 0)
        self.assertIn('equity', result['portfolio']['main'])
        self.assertEqual(set(result['benchmarks']), {'spy_buy_hold', 'cash'})
        self.assertIsInstance(result['veto'], list)
        self.assertGreater(result['rules']['donchian_20']['boot']['trades'], 0)
        summary = summarise(result)
        self.assertEqual(set(summary['groups']), {'year', 'regime', 'sector', 'adr_bucket', 'liquidity'})
        json.dumps(summary)  # JSON-able
        for name, rule in result['rules'].items():
            self.assertEqual(set(rule['boot']), {'mean', 'lo95', 'hi95', 'months', 'trades'}, name)

    def test_minute_mode_reaches_main_ablations_and_controls(self):
        cfg = MomentumConfig()
        universe = build_universe(synthetic_snapshot(), cfg)
        segs = {'train': (universe.sessions[200], universe.sessions[-1])}
        asked = []
        registry = {'main': {'stop_mode': 'minute', 'regime': 'off'}, 'controls': ['donchian_20'],
                    'ablations': {'daily_open': {'stop_mode': 'open'}}, 'cost_mult': [1], 'n_boot': 50, 'seed': 0}
        result = run_segment(universe, segs, 'train', cfg, registry,
                             minutes=lambda ticker, day: asked.append((ticker, day)))
        main_days = {(t.ticker, t.entry_date) for _, t in result['rules']['main']['pairs']}
        control_days = {(t.ticker, t.entry_date) for _, t in result['rules']['donchian_20']['pairs']}
        self.assertTrue(main_days and main_days <= set(asked))
        self.assertTrue(control_days and control_days <= set(asked))
        self.assertEqual(result['rules']['main']['metrics']['minute_share'], 0.0)  # source had no bars

    def test_rule_without_trades_gives_empty_frame(self):
        universe = build_universe(synthetic_snapshot(n_names=5, n_days=60), MomentumConfig())
        r = r_frame([], {'final': (universe.sessions[10], universe.sessions[-1])}, 'final', universe)
        self.assertTrue(r.empty)
        self.assertTrue({'year', 'regime', 'sector', 'adr_bucket', 'liquidity', 'same_day_stop'} <= set(r.columns))

    def test_sessions_survive_a_dropped_index_bar(self):
        snap = synthetic_snapshot(n_names=3, n_days=80)
        days = snap['date'].unique()
        snap = snap[~((snap['ticker'] == '^SPX') & snap['date'].isin(days[10:13]))]  # audit dropped 3 ^SPX bars
        snap = snap[~((snap['ticker'] == 'SPY') & snap['date'].isin(days[20:22]))]
        self.assertEqual(len(build_universe(snap, MomentumConfig()).sessions), 80)

    def test_sessions_are_index_dates_only(self):
        snap = synthetic_snapshot(n_names=3, n_days=80)
        days = snap['date'].unique()
        snap = snap[~((snap['ticker'].isin(['^SPX', 'SPY', 'QQQ'])) & snap['date'].isin(days[:5]))]
        self.assertEqual(len(build_universe(snap, MomentumConfig()).sessions), 75)

    def test_missing_index_rows_are_an_error(self):
        snap = synthetic_snapshot(n_names=5, n_days=60)
        with self.assertRaisesRegex(ValueError, 'SPY'):
            build_universe(snap[snap.ticker != 'SPY'], MomentumConfig())


class TestFallbackCount(TestCase):
    def test_counts_non_minute_entries_in_minute_mode_rules_only(self):
        r = lambda *basis: pd.DataFrame({'entry_basis': list(basis), 'r_net': 0.0})
        result = {'rules': {'main': {'r': r('minute', 'daily')}, 'main_cost2x': {'r': r('minute', 'daily')},
                            'donchian_20': {'r': r('mismatch', 'minute')}, 'daily_open': {'r': r('daily', 'daily')},
                            'orh5': {'r': r('minute')}}}
        registry = {'main': {'stop_mode': 'minute'},
                    'ablations': {'daily_open': {'stop_mode': 'open'}, 'orh5': {'config': {'orh_minutes': 5}}}}
        self.assertEqual(fallback_count(result, registry), 3)

    def test_daily_main_counts_nothing(self):
        result = {'rules': {'main': {'r': pd.DataFrame({'entry_basis': ['daily'], 'r_net': 0.0})}}}
        self.assertEqual(fallback_count(result, {'main': {'stop_mode': 'open'}, 'ablations': {}}), 0)
