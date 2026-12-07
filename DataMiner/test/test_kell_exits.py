"""Exit rules for the Kell exits test (docs/superpowers/specs/2026-12-06-kell-exits-design.md). No database."""
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.swing import kell_frame
from dataminer.swing._kell import kell_trade_exits
from dataminer.swing._kell_research import RULES, ExitBars, exit_bars, exit_trade, trade_r


def bars(o, h, l, c, ema10=None, ema20=None, rvol=None) -> ExitBars:
    n = len(o)

    def arr(x, default):
        return np.full(n, default, float) if x is None else np.asarray(x, float)

    return ExitBars(arr(o, 0), arr(h, 0), arr(l, 0), arr(c, 0), arr(ema10, 0.0), arr(ema20, 0.0),
                    np.ones(n), arr(rvol, 1.0))


def with_(values, **at):
    out = list(values)
    for k, v in at.items():
        out[int(k[1:])] = v
    return out


# E1 fixture: bar 1 is an ignition bar (range 3 >= 1.5 ATR, up close, upper half)
E1_O = [100, 100, 102, 101, 101]
E1_H = [101, 103, 102, 101, 101]
E1_L = [99, 100, 99.5, 100.5, 101]
E1_C = [100, 102.5, 101, 101, 101]
E1_E20 = [0, 0, 0, 200, 0]

# E2 fixture: high 105 on bar 1, rest on bars 2-4, breakout on bar 5, pivot low 102
E2_H = [100, 105, 104, 103, 103.5, 106, 106]
E2_L = [99, 104, 103, 102, 102.5, 105, 101.9]
E2_C = [99.5, 104.5, 103.5, 102.5, 103, 105.5, 105.5]
E2_O = [99.5, 104.5, 103.5, 102.5, 103, 105.5, 104]

# E3 fixture: extension close on bar 1, close below EMA10 (above EMA20) on bar 2
E3_O = [100, 100, 104, 103, 103]
E3_H = [100.5, 105.4, 104.4, 103.4, 103.4]
E3_L = [99.5, 104.5, 102.6, 102.6, 102.6]
E3_C = [100, 105, 103, 103, 103]
E3_E10 = [0, 102, 103.5, 0, 0]
E3_E20 = [0, 0, 100, 0, 0]


class ExitTradeTest(TestCase):
    def test_e0_matches_trade_r_and_production_exit(self):
        rng = np.random.default_rng(7)
        checked = 0
        for _ in range(300):
            c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 80)))
            o = c * np.exp(rng.normal(0, 0.01, 80))
            h = np.maximum(o, c) * (1 + rng.uniform(0, 0.02, 80))
            lo = np.minimum(o, c) * (1 - rng.uniform(0, 0.02, 80))
            raw = pd.DataFrame({'open': o, 'high': h, 'low': lo, 'close': c, 'volume': rng.uniform(1e5, 1e6, 80)},
                               index=pd.bdate_range('2020-01-01', periods=80))
            f = kell_frame(raw, market_ok=None, rs_rank=None, market_close=None)
            b = exit_bars(f)
            stops = f['low'].to_numpy() - 0.5 * f['atr'].to_numpy()
            exits = kell_trade_exits(f, stops=stops, cost=0)[1]
            for i in np.flatnonzero(np.isfinite(f['atr'].to_numpy())):
                got = exit_trade(b, i, stops[i], 'E0')
                ret, risk = trade_r(b.open, b.low, b.close, b.ema20, b.atr, i, stops[i])
                self.assertEqual(np.isnan(got.ret), np.isnan(ret))
                if np.isfinite(ret):
                    self.assertAlmostEqual(got.ret, ret, places=12)
                    self.assertAlmostEqual(got.risk, risk, places=12)
                    self.assertEqual(got.exit, exits[i])
                    checked += 1
        self.assertGreater(checked, 1000)

    def test_ignition_bar_raises_stop_from_next_bar(self):
        b = bars(E1_O, E1_H, E1_L, E1_C, ema20=E1_E20)
        e1 = exit_trade(b, 0, 95.0, 'E1')
        self.assertEqual((e1.exit, e1.reason), (2, 'ratchet'))
        self.assertAlmostEqual(e1.ret, 0.0)
        self.assertAlmostEqual(e1.risk, 0.05)
        e0 = exit_trade(b, 0, 95.0, 'E0')
        self.assertEqual((e0.exit, e0.reason), (4, 'trail'))
        self.assertAlmostEqual(e0.ret, 0.01)

    def test_ignition_by_volume_alone(self):
        b = bars(E1_O, with_(E1_H, b1=101), E1_L, with_(E1_C, b1=100.8), ema20=E1_E20, rvol=with_([1] * 5, b1=2.0))
        e1 = exit_trade(b, 0, 95.0, 'E1')
        self.assertEqual((e1.exit, e1.reason), (2, 'ratchet'))

    def test_not_ignition_below_both_thresholds(self):
        b = bars(E1_O, with_(E1_H, b1=101.4), E1_L, with_(E1_C, b1=101.2), ema20=E1_E20,
                 rvol=with_([1] * 5, b1=1.9))
        self.assertEqual(exit_trade(b, 0, 95.0, 'E1'), exit_trade(b, 0, 95.0, 'E0'))

    def test_down_close_or_zero_range_is_not_ignition(self):
        vol = with_([1] * 5, b1=3.0)
        down = bars(E1_O, E1_H, E1_L, with_(E1_C, b1=99.5), ema20=E1_E20, rvol=vol)
        self.assertEqual(exit_trade(down, 0, 95.0, 'E1'), exit_trade(down, 0, 95.0, 'E0'))
        flat = bars(with_(E1_O, b1=100.5), with_(E1_H, b1=100.5), with_(E1_L, b1=100.5), with_(E1_C, b1=100.5),
                    ema20=E1_E20, rvol=vol)
        self.assertEqual(exit_trade(flat, 0, 95.0, 'E1'), exit_trade(flat, 0, 95.0, 'E0'))

    def test_reconfirmation_raises_to_pivot_low(self):
        b = bars(E2_O, E2_H, E2_L, E2_C)
        e2 = exit_trade(b, 0, 90.0, 'E2')
        self.assertEqual((e2.exit, e2.reason), (6, 'ratchet'))
        self.assertAlmostEqual(e2.ret, 102 / 104.5 - 1)

    def test_reconfirmation_needs_three_rest_sessions(self):
        h = [100, 105, 104, 103, 106, 106, 106]
        lo = [99, 104, 103, 102, 105, 101.9, 105]
        c = [99.5, 104.5, 103.5, 102.5, 105.5, 105.5, 105.5]
        e2 = exit_trade(bars(c, h, lo, c), 0, 90.0, 'E2')
        self.assertNotEqual(e2.exit, 5)
        self.assertEqual(e2.reason, 'open')

    def test_reconfirmation_repeats(self):
        h = E2_H[:6] + [106, 105.5, 106, 107, 107]
        lo = E2_L[:6] + [104, 103.5, 104.5, 106, 103.4]
        c = E2_C[:6] + [105, 104, 105, 106.5, 106.5]
        o = E2_O[:6] + [105, 104, 105, 106.5, 105]
        e2 = exit_trade(bars(o, h, lo, c), 0, 90.0, 'E2')
        self.assertEqual((e2.exit, e2.reason), (10, 'ratchet'))
        self.assertAlmostEqual(e2.ret, 103.5 / 104.5 - 1)

    def test_adaptive_trail_switches_after_extension(self):
        b = bars(E3_O, E3_H, E3_L, E3_C, ema10=E3_E10, ema20=E3_E20)
        e3 = exit_trade(b, 0, 90.0, 'E3')
        self.assertEqual((e3.exit, e3.reason), (3, 'trail'))
        self.assertNotEqual(exit_trade(b, 0, 90.0, 'E0').exit, 3)

    def test_adaptive_trail_inactive_without_extension(self):
        b = bars(E3_O, E3_H, E3_L, with_(E3_C, b1=103), ema10=E3_E10, ema20=E3_E20)
        self.assertEqual(exit_trade(b, 0, 90.0, 'E3'), exit_trade(b, 0, 90.0, 'E0'))

    def test_combined_equals_each_part_when_others_inactive(self):
        e1 = bars(E1_O, E1_H, E1_L, E1_C, ema20=E1_E20)
        e2 = bars(E2_O, E2_H, E2_L, E2_C)
        e3 = bars(E3_O, E3_H, E3_L, E3_C, ema10=E3_E10, ema20=E3_E20)
        self.assertEqual(exit_trade(e1, 0, 95.0, 'E4'), exit_trade(e1, 0, 95.0, 'E1'))
        self.assertEqual(exit_trade(e2, 0, 90.0, 'E4'), exit_trade(e2, 0, 90.0, 'E2'))
        self.assertEqual(exit_trade(e3, 0, 90.0, 'E4'), exit_trade(e3, 0, 90.0, 'E3'))

    def test_wedge_drop_needs_close_below_both_emas(self):
        b = bars(E1_O, E1_H, E1_L, E1_C, ema10=[0, 0, 100.5, 0, 0], ema20=[0, 0, 101.5, 0, 0])
        self.assertEqual(exit_trade(b, 0, 95.0, 'E0')[2:], (3, 'trail'))
        self.assertNotEqual(exit_trade(b, 0, 95.0, 'wedge_drop').exit, 3)

    def test_time_cap_for_every_rule(self):
        flat = [100.0] * 33
        b = bars(flat, flat, flat, flat)
        for rule in RULES:
            self.assertEqual(exit_trade(b, 0, 95.0, rule)[2:], (31, 'time'), rule)

    def test_open_and_skipped(self):
        flat = [100.0] * 3
        got = exit_trade(bars(flat, flat, flat, flat), 0, 95.0, 'E0')
        self.assertEqual((got.reason, got.exit), ('open', -1))
        self.assertTrue(np.isnan(got.ret))
        o = [100, 95.2, 95.2]
        got = exit_trade(bars(o, o, o, o), 0, 95.0, 'E0')
        self.assertEqual(got.reason, 'skipped')

    def test_unknown_rule_raises(self):
        flat = [100.0] * 3
        with self.assertRaises(ValueError):
            exit_trade(bars(flat, flat, flat, flat), 0, 95.0, 'E9')


UNIVERSES = ('design', 'mid', 'explored', 'fresh')
STAGES = ('wedge_pop', 'ema_crossback')


def trades(shift=None, n=400, seed=3):
    """Synthetic paired differences; ``shift`` maps (stage, rule, universe) -> mean dr (default 0)."""
    from dataminer.swing._kell_research import DECIDED
    rng = np.random.default_rng(seed)
    months = pd.date_range('2005-01-31', '2020-12-31', freq='ME')
    parts = []
    for u in UNIVERSES:
        for s in STAGES:
            for r in DECIDED:
                mu = (shift or {}).get((s, r, u), 0.0)
                parts.append(pd.DataFrame({'universe': u, 'stage': s, 'rule': r,
                                           'date': rng.choice(months, n), 'ticker': rng.choice(list('ABCDEFGHIJ'), n),
                                           'dr': mu + rng.normal(0, 0.3, n)}))
    return pd.concat(parts, ignore_index=True)


def row(out, stage, rule):
    return out[(out.stage == stage) & (out.rule == rule)].iloc[0]


class PairedVerdictsTest(TestCase):
    def test_clear_gain_is_adopted_and_chosen(self):
        from dataminer.swing._kell_research import paired_verdicts
        out = paired_verdicts(trades({('wedge_pop', 'E1', u): 0.10 for u in UNIVERSES}))
        self.assertEqual(len(out), 8)
        r = row(out, 'wedge_pop', 'E1')
        self.assertEqual(r.verdict, 'ADOPT')
        self.assertTrue(r.chosen)
        rest = out[~((out.stage == 'wedge_pop') & (out.rule == 'E1'))]
        self.assertFalse((rest.verdict == 'ADOPT').any())
        self.assertFalse(rest.chosen.any())

    def test_negative_mid_rejects(self):
        from dataminer.swing._kell_research import paired_verdicts
        shift = {('wedge_pop', 'E2', u): 0.10 for u in UNIVERSES}
        shift[('wedge_pop', 'E2', 'mid')] = -0.10
        r = row(paired_verdicts(trades(shift)), 'wedge_pop', 'E2')
        self.assertEqual(r.verdict, 'reject')
        self.assertIn('mid>0', r.failed)

    def test_few_changed_trades_too_few_to_judge(self):
        from dataminer.swing._kell_research import paired_verdicts
        d = trades({('ema_crossback', 'E3', u): 0.10 for u in UNIVERSES})
        cell = np.flatnonzero(((d.stage == 'ema_crossback') & (d.rule == 'E3') & (d.universe == 'mid')).to_numpy())
        d.loc[d.index[cell[20:]], 'dr'] = 0.0
        r = row(paired_verdicts(d), 'ema_crossback', 'E3')
        self.assertEqual(r.changed_mid, 20)
        self.assertEqual(r.verdict, 'too few to judge')

    def test_holm_uses_all_eight(self):
        from dataminer.swing._kell_research import holm, paired_verdicts
        shift = {('wedge_pop', 'E1', u): 0.05 for u in UNIVERSES}
        shift.update({('ema_crossback', 'E4', u): 0.03 for u in UNIVERSES})
        out = paired_verdicts(trades(shift))
        p = {(s, r): v for s, r, v in zip(out.stage, out.rule, out.p)}
        expected = holm(p, 0.10)
        self.assertEqual([expected[(s, r)] for s, r in zip(out.stage, out.rule)], list(out.holm))

    def test_missing_universe_or_stage_is_nan_not_error(self):
        from dataminer.swing._kell_research import paired_verdicts
        d = trades()
        d = d[(d.universe != 'fresh') & (d.stage == 'wedge_pop')]
        out = paired_verdicts(d)
        self.assertEqual(set(out.stage), {'wedge_pop'})
        self.assertTrue(out.dr_fresh.isna().all())
