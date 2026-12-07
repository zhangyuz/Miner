"""Loose exits for the Kell loose-exits test (docs/superpowers/specs/2026-12-06-kell-loose-exits-design.md). No database."""
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.swing import kell_frame
from dataminer.swing._kell_loose import GRID, loose_exit, parse
from dataminer.swing._kell_research import trade_r


def flat(n, close=100.0, ema20=99.0, sma50=98.0):
    """Flat bars: open = close = 100, low 99.5, ATR 1; trail lines below the close."""
    c = np.full(n, close)
    return dict(o=c.copy(), lo=c - 0.5, c=c, ema20=np.full(n, ema20), sma50=np.full(n, sma50), atr=np.ones(n))


def run(bars, trail, cap, i=0, stop=90.0):
    return loose_exit(bars['o'], bars['lo'], bars['c'], bars['ema20'], bars['sma50'], bars['atr'], i, stop, trail, cap)


class LooseExitTest(TestCase):
    def test_grid_names(self):
        self.assertEqual(len(GRID), 8)
        self.assertIn('ema20/30', GRID)
        self.assertEqual(parse('sma50/none'), ('sma50', None))
        self.assertEqual(parse('ema20/120'), ('ema20', 120))

    def test_e0_parity_with_trade_r(self):
        rng = np.random.default_rng(11)
        checked = 0
        for _ in range(300):
            n = 300
            c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
            o = c * np.exp(rng.normal(0, 0.01, n))
            h = np.maximum(o, c) * (1 + rng.uniform(0, 0.02, n))
            lo = np.minimum(o, c) * (1 - rng.uniform(0, 0.02, n))
            raw = pd.DataFrame({'open': o, 'high': h, 'low': lo, 'close': c, 'volume': rng.uniform(1e5, 1e6, n)},
                               index=pd.bdate_range('2020-01-01', periods=n))
            f = kell_frame(raw, market_ok=None, rs_rank=None, market_close=None)
            a = {k: f[k].to_numpy(float) for k in ('open', 'low', 'close', 'ema20', 'sma50', 'atr')}
            for i in range(250, n, 7):
                stop = a['low'][i] - 0.5 * a['atr'][i]
                res = loose_exit(a['open'], a['low'], a['close'], a['ema20'], a['sma50'], a['atr'], i, stop, 'ema20', 30)
                ref = trade_r(a['open'], a['low'], a['close'], a['ema20'], a['atr'], i, stop)
                np.testing.assert_allclose([res.ret, res.risk], ref, rtol=0, atol=1e-12, equal_nan=True)
                checked += not np.isnan(ref[0])
        self.assertGreater(checked, 1000)

    def test_sma50_holds_through_ema20_break(self):
        b = flat(100)
        b['c'][10] = 98.5                      # below EMA20 (99), above SMA50 (98)
        b['c'][20] = 97.5                      # below SMA50
        self.assertEqual(run(b, 'ema20', 60).exit, 11)
        res = run(b, 'sma50', 60)
        self.assertEqual((res.exit, res.reason), (21, 'trail'))

    def test_sma50_trail_is_min_of_both(self):
        b = flat(100, ema20=98.0, sma50=101.0)   # close 100: above EMA20, below SMA50
        b['c'][10] = 97.5                         # first close below EMA20
        self.assertEqual(run(b, 'sma50', 60).exit, 11)
        self.assertEqual(run(b, 'ema20', 60).exit, 11)

    def test_sma50_nan_falls_back_to_ema20(self):
        b = flat(100)
        b['sma50'][:] = np.nan
        b['c'][10] = 98.5
        self.assertEqual(run(b, 'sma50', 60), run(b, 'ema20', 60))

    def test_cap_time_exit(self):
        b = flat(200)
        for cap in (60, 120):
            res = run(b, 'sma50', cap)
            self.assertEqual((res.exit, res.reason), (cap + 1, 'time'))

    def test_no_cap_runs_past_120(self):
        b = flat(400)
        b['c'][200] = 97.0
        res = run(b, 'ema20', None)
        self.assertEqual((res.exit, res.reason), (201, 'trail'))

    def test_no_cap_runs_to_data_end_is_open(self):
        res = run(flat(400), 'sma50', None)
        self.assertEqual((res.exit, res.reason), (-1, 'open'))
        self.assertTrue(np.isnan(res.ret))

    def test_stop_fills_at_min_stop_open(self):
        b = flat(100)
        b['o'][5], b['lo'][5] = 85.0, 84.0
        res = run(b, 'ema20', None)
        self.assertEqual((res.exit, res.reason), (5, 'stop'))
        self.assertAlmostEqual(res.ret, 85.0 / 100 - 1)

    def test_skipped_within_quarter_atr(self):
        self.assertEqual(run(flat(100), 'ema20', 60, stop=99.9).reason, 'skipped')

    def test_unknown_trail_raises(self):
        with self.assertRaises(ValueError):
            run(flat(100), 'sma200', 60)


# ---- Task 2: selection, verdicts, policies, concurrency ----
import json  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402

from dataminer.swing._kell_loose import (concurrency, confirm_verdicts, paired_set, pick_trails,  # noqa: E402
                                         policy_trades, read_picks, top_share, write_picks)

DAY0 = pd.Timestamp('2010-01-04')


def sig(ticker, i, stage, exits, universe='mid'):
    """Rows of the signal table for one signal: ``exits`` maps exit name -> (exit_bar, net_r)."""
    rows = []
    for e in GRID:
        bar, r = exits.get(e, exits.get('*', (i + 5, 0.0)))
        rows.append({'universe': universe, 'ticker': ticker, 'i': i, 'date': DAY0 + pd.Timedelta(days=i),
                     'stage': stage, 'exit': e, 'exit_bar': bar, 'reason': 'trail' if bar >= 0 else 'open',
                     'net_r': r if bar >= 0 else np.nan})
    return rows


class SelectionTest(TestCase):
    def test_paired_set_drops_unfinished_everywhere(self):
        s = pd.DataFrame(sig('A', 10, 'wedge_pop', {'ema20/none': (-1, np.nan)}) +
                         sig('B', 10, 'wedge_pop', {}))
        p = paired_set(s)
        self.assertEqual(set(p.ticker), {'B'})
        self.assertEqual(len(p), len(GRID))

    def test_paired_set_uses_e0_one_at_a_time(self):
        s = pd.DataFrame(sig('A', 10, 'wedge_pop', {'ema20/30': (20, 1.0)}) +
                         sig('A', 15, 'ema_crossback', {}) + sig('A', 25, 'ema_crossback', {}))
        p = paired_set(s)
        self.assertEqual(sorted(p.i.unique()), [10, 25])
        row = p[(p.i == 10) & (p.exit == 'sma50/60')].iloc[0]
        self.assertEqual((row.r0, row.dr), (1.0, -1.0))

    def test_policy_blocks_with_stage_exit(self):
        s = pd.DataFrame(sig('A', 10, 'wedge_pop', {'sma50/120': (80, 3.0)}) +
                         sig('A', 40, 'ema_crossback', {}) + sig('A', 85, 'ema_crossback', {}))
        t = policy_trades(s, {'wedge_pop': 'sma50/120', 'ema_crossback': 'ema20/120'})
        self.assertEqual(list(t.i), [10, 85])
        self.assertEqual(list(t.exit), ['sma50/120', 'ema20/120'])

    def _d(self, means):
        rows = []
        for (exit_, stage), m in means.items():
            for k in range(10):
                rows.append({'exit': exit_, 'stage': stage, 'dr': m, 'universe': 'design',
                             'date': DAY0 + pd.Timedelta(days=31 * k)})
        return pd.DataFrame(rows)

    def test_pick_larger_mean_and_tie_to_ema20(self):
        means = {}
        for cap in ('60', '120', 'none'):
            means[(f'ema20/{cap}', 'wedge_pop')] = 0.1
            means[(f'sma50/{cap}', 'wedge_pop')] = 0.2
            means[(f'ema20/{cap}', 'ema_crossback')] = 0.1
            means[(f'sma50/{cap}', 'ema_crossback')] = 0.1
        picks = pick_trails(self._d(means))
        self.assertEqual(picks['B'], {'wedge_pop': 'sma50/120', 'ema_crossback': 'ema20/120'})
        self.assertEqual(picks['C']['wedge_pop'], 'sma50/none')

    def test_pick_when_both_negative(self):
        means = {(f'{t}/{c}', s): (-0.3 if t == 'ema20' else -0.1)
                 for t in ('ema20', 'sma50') for c in ('60', '120', 'none') for s in ('wedge_pop', 'ema_crossback')}
        picks = pick_trails(self._d(means))
        self.assertEqual(picks['A'], {'wedge_pop': 'sma50/60', 'ema_crossback': 'sma50/60'})

    def test_write_picks_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'picks.json')
            write_picks({'A': {'wedge_pop': 'sma50/60'}}, path)
            self.assertEqual(read_picks(path), {'A': {'wedge_pop': 'sma50/60'}})
            with self.assertRaises(FileExistsError):
                write_picks({}, path)
            with open(path) as f:
                self.assertEqual(json.load(f), {"A": {"wedge_pop": "sma50/60"}})

    def test_read_picks_missing_message(self):
        with self.assertRaisesRegex(FileNotFoundError, 'run loose_analyze.py explore first'):
            read_picks('/nonexistent/picks.json')

    def _confirm(self, mid, fresh, n_mid=100):
        rng = np.random.default_rng(3)
        picks = {h: {'wedge_pop': f'sma50/{c}', 'ema_crossback': f'ema20/{c}'}
                 for h, c in (('A', '60'), ('B', '120'), ('C', 'none'))}
        rows = []
        for h in picks:
            for stage, e in picks[h].items():
                for u, mu, n in (('mid', mid, n_mid), ('fresh', fresh, 100)):
                    for k in range(n):
                        rows.append({'universe': u, 'stage': stage, 'exit': e, 'dr': mu + rng.normal(0, 0.01),
                                     'date': DAY0 + pd.Timedelta(days=31 * (k % 60))})
        return confirm_verdicts(pd.DataFrame(rows), picks)

    def test_confirm_adopt_requires_both_universes(self):
        v = self._confirm(0.5, -0.5)
        self.assertEqual(len(v), 6)
        self.assertTrue((v.verdict == 'reject').all())
        self.assertTrue(all('fresh>0' in f for f in v.failed))
        self.assertTrue((self._confirm(0.5, 0.5, n_mid=20).verdict == 'too few to judge').all())
        self.assertTrue((self._confirm(0.5, 0.5).verdict == 'ADOPT').all())

    def test_concurrency_counts_overlap(self):
        days = pd.bdate_range('2020-01-06', periods=5)
        t = pd.DataFrame({'entry_date': [days[0], days[1]], 'exit_date': [days[2], days[3]]})
        mean, p95 = concurrency(t, days)
        self.assertAlmostEqual(mean, (1 + 2 + 2 + 1 + 0) / 5)
        self.assertEqual(p95, 2)

    def test_top_share(self):
        r = np.array([10.0, 1.0, -1.0, -2.0] + [0.5] * 16)   # n=20 -> top 1 value
        self.assertAlmostEqual(top_share(r), 10.0 / r.sum())


class ReportingTest(TestCase):
    def test_dropped_unfinished_counts_only_open_e0_trades(self):
        from dataminer.swing._kell_loose import dropped_unfinished
        s = pd.DataFrame(sig('A', 10, 'wedge_pop', {'sma50/none': (-1, np.nan)}) +
                         sig('A', 12, 'wedge_pop', {}) +                # inside E0's hold: not taken, not dropped
                         sig('B', 10, 'wedge_pop', {}, universe='fresh'))
        self.assertEqual(dropped_unfinished(s), {'mid': 1, 'fresh': 0})

    def test_open_signals_counts_policy_opens(self):
        from dataminer.swing._kell_loose import open_signals
        s = pd.DataFrame(sig('A', 10, 'wedge_pop', {'sma50/none': (-1, np.nan)}) +
                         sig('A', 50, 'ema_crossback', {'ema20/none': (-1, np.nan)}))
        self.assertEqual(open_signals(s, {'wedge_pop': 'sma50/none', 'ema_crossback': 'sma50/none'}), 1)
        self.assertEqual(open_signals(s, {'wedge_pop': 'sma50/none', 'ema_crossback': 'ema20/none'}), 2)
