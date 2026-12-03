"""Momentum breakout: SETUP-01/02/03 consolidation detection, score and watchlist. No database."""
import dataclasses
from unittest import TestCase

import numpy as np
import pandas as pd
from dataminer.momentum import MomentumConfig, Setup, add_features, build_watchlist, detect_setup, setup_id
from dataminer.momentum._setup import Window, failed_gate, measure_window, pick_best, score

CFG = MomentumConfig()


def frame(highs, lows, closes):
    idx = pd.bdate_range('2024-01-02', periods=len(closes))
    c = np.asarray(closes, float)
    bars = pd.DataFrame({'open': c, 'high': highs, 'low': lows, 'close': c, 'volume': 1e6,
                         'raw_close': c, 'raw_volume': 1e6}, index=idx)
    return add_features(bars, CFG)


def textbook():
    """40 flat bars at 50, a 15-bar run to 72, then a 20-bar base: ranges 3%→1%, lows rising, closes 70→71.5."""
    lead = np.full(40, 50.0)
    run = np.linspace(50 + 22 / 15, 72.0, 15)
    k = np.arange(20)
    centre, half = 70 + 1.5 * k / 19, 0.015 - 0.010 * k / 19
    closes = np.r_[lead, run, centre]
    highs = np.r_[lead + 0.5, run * 1.01, centre * (1 + half)]
    lows = np.r_[lead - 0.5, run * 0.99, centre * (1 - half)]
    return frame(highs, lows, closes)


def window(**kw):
    base = dict(b=20, p=50, q=40, h_p=100.0, l_q=70.0, impulse=0.5, pullback=0.1, contraction=0.5,
                higher_lows=True, ma_support_days=5, pivot=100.0, close_t=99.0, adr20=0.05)
    return Window(**(base | kw))


class TestDetect(TestCase):
    def test_textbook_base_passes(self):
        bars = textbook()
        setup, reasons = detect_setup(bars, len(bars) - 1, 0.99, CFG, 'X')
        self.assertEqual(reasons, [])
        self.assertIsInstance(setup, Setup)
        self.assertGreaterEqual(setup.impulse, 0.30)
        self.assertEqual(setup.t, bars.index[-1])
        b_slice = bars.iloc[len(bars) - setup.b:]
        self.assertAlmostEqual(setup.pivot, b_slice['high'].max())
        self.assertEqual(setup.setup_id, setup_id('X', setup.p, setup.q, CFG.price_basis_version))
        self.assertEqual(setup.rs_max, 0.99)
        self.assertEqual((setup.atr14, setup.adv20), (bars['atr14'].iloc[-1], bars['adv20'].iloc[-1]))

    def test_flat_history_has_no_setup(self):
        flat = np.full(80, 50.0)
        setup, reasons = detect_setup(frame(flat + 0.5, flat - 0.5, flat), 79, 0.99, CFG, 'X')
        self.assertIsNone(setup)
        self.assertIn('impulse', reasons)

    def test_too_little_history_is_no_window(self):
        bars = textbook().iloc[-14:]
        setup, reasons = detect_setup(bars, len(bars) - 1, 0.99, CFG, 'X')
        self.assertIsNone(setup)
        self.assertEqual(reasons, ['no_window'])

    def test_q_is_most_recent_lowest_low(self):
        bars = textbook()
        w = measure_window(bars, len(bars) - 1, 20)
        self.assertEqual(w.p, 54)
        self.assertEqual(w.q, 39)  # lead lows tie at 49.5: the most recent wins
        self.assertAlmostEqual(w.l_q, 49.5)
        self.assertAlmostEqual(w.h_p, 72.0 * 1.01)

    def test_p_must_be_the_high_of_its_last_five_bars(self):
        bars = textbook()
        highs = bars['high'].to_numpy().copy()
        highs[52] = highs[54] + 1  # a higher high two bars before p
        bars2 = frame(highs, bars['low'], bars['close'])
        self.assertEqual(measure_window(bars2, len(bars2) - 1, 20), 'no_window')

    def test_zero_tr_denominator_rejects(self):
        bars = textbook()
        h, l, c = bars['high'].to_numpy().copy(), bars['low'].to_numpy().copy(), bars['close'].to_numpy().copy()
        h[55:60] = l[55:60] = c[55:60] = c[54]  # first five base bars: no range and no gap
        w = measure_window(frame(h, l, c), len(c) - 1, 20)
        self.assertEqual(w.contraction, np.inf)
        self.assertEqual(failed_gate(w, CFG), 'contraction')

    def test_odd_length_midpoint_in_second_half(self):
        bars = textbook()
        lows = bars['low'].to_numpy().copy()
        t, b = len(lows) - 1, 11
        lows[t - b + 1 + b // 2] = 60.0  # the midpoint bar holds the lowest low of the base
        w = measure_window(frame(bars['high'], lows, bars['close']), t, b)
        self.assertFalse(w.higher_lows)  # midpoint counted in the second half → second-half min is lower

    def test_best_b_tie_breaks_shorter_then_recent(self):
        self.assertEqual(pick_best([(50.0, window(b=20)), (50.0, window(b=12)), (49.0, window(b=10))])[1].b, 12)
        self.assertEqual(pick_best([(48.0, window(b=12)), (50.0, window(b=30))])[1].b, 30)
        self.assertIsNone(pick_best([]))

    def test_detect_picks_highest_scoring_b(self):
        bars = textbook()
        best, _ = detect_setup(bars, len(bars) - 1, 1.0, CFG, 'X')
        t = len(bars) - 1
        scores = {b: score(w, 1.0) for b in range(10, 43)
                  if isinstance(w := measure_window(bars, t, b), Window) and failed_gate(w, CFG) is None}
        self.assertEqual(best.b, max(scores, key=scores.get))
        self.assertAlmostEqual(best.score, max(scores.values()))

    def test_b_range_is_inclusive_at_both_ends(self):
        bars = textbook()
        t = len(bars) - 1
        valid = [b for b in range(10, 43)
                 if isinstance(w := measure_window(bars, t, b), Window) and failed_gate(w, CFG) is None]
        for b in (min(valid), max(valid)):
            only = dataclasses.replace(CFG, base_min=b, base_max=b)
            self.assertEqual(detect_setup(bars, t, 1.0, only, 'X')[0].b, b)

    def test_nan_inside_the_window_is_no_window(self):
        bars = textbook()
        t = len(bars) - 1
        for col, i in (('high', t), ('low', t - 30), ('close', t - 25)):
            broken = bars.copy()
            broken.iloc[i, broken.columns.get_loc(col)] = np.nan
            self.assertEqual(measure_window(broken, t, 20), 'no_window', (col, i))


def oracle(bars, t, b):
    """SETUP-01 measurements written directly from the PRD text, for comparison."""
    H, L, C, TR = (bars[k].to_numpy() for k in ('high', 'low', 'close', 'tr'))
    p = t - b
    lo = max(t - 62, p - 30, 0)
    if p < 4 or lo > p - 1 or H[p] != max(H[p - 4:p + 1]):
        return 'no_window'
    q = max(i for i in range(lo, p) if L[i] == min(L[lo:p]))
    B = list(range(p + 1, t + 1))
    first, second = B[:b // 2], B[b // 2:]
    ma = [np.nan if np.isnan(bars['sma20'].iloc[i]) else max(bars['sma10'].iloc[i], bars['sma20'].iloc[i])
          for i in range(t - 4, t + 1)]  # an undefined MA gives no support
    days = sum(L[i] <= 1.03 * m and C[i] >= 0.97 * m for i, m in zip(range(t - 4, t + 1), ma))
    return Window(b=b, p=p, q=q, h_p=H[p], l_q=L[q], impulse=H[p] / L[q] - 1, pullback=1 - min(L[B]) / H[p],
                  contraction=np.mean(TR[B[-5:]]) / np.mean(TR[B[:5]]),
                  higher_lows=bool(min(L[second]) > min(L[first])), ma_support_days=days,
                  pivot=max(H[B]), close_t=C[t], adr20=bars['adr20'].iloc[t])


def random_walk(n=120, seed=7, scale=1.0):
    rng = np.random.default_rng(seed)
    c = 50 * scale * np.exp(np.cumsum(rng.normal(0.004, 0.03, n)))
    h = c * (1 + rng.uniform(0.0, 0.04, n))
    l = c * (1 - rng.uniform(0.0, 0.04, n))
    l[0] = c.min() * 0.5  # the very first bar holds the lowest low
    return frame(h, l, c)


class TestMeasurements(TestCase):
    def test_single_bar_q_range(self):
        bars = textbook()
        w = measure_window(bars, 74, 61)  # p = 13, lo = max(74-62, 13-30) = 12 = p-1
        self.assertEqual((w.p, w.q), (13, 12))

    def test_equal_half_minimums_are_not_higher_lows(self):
        bars = textbook()
        lows = bars['low'].to_numpy().copy()
        lows[70] = lows[55]  # second-half low equals the first-half minimum
        w = measure_window(frame(bars['high'], lows, bars['close']), 74, 20)
        self.assertFalse(w.higher_lows)

    def test_window_measurements_match_definitions(self):
        checked = 0
        for seed, scale in ((0, 1.0), (1, 1.0), (2, 0.02), (3, 0.02)):  # 0.02: true ranges below 1.0
            bars = random_walk(seed=seed, scale=scale)
            for t in (14, 20, 40, 75, 119):
                for b in range(10, min(t, 62) + 1):
                    expected, got = oracle(bars, t, b), measure_window(bars, t, b)
                    if isinstance(expected, str):
                        self.assertEqual(got, expected, (seed, t, b))
                        continue
                    checked += 1
                    for field in dataclasses.fields(Window):
                        a, e = getattr(got, field.name), getattr(expected, field.name)
                        self.assertTrue(a == e or np.isclose(a, e, equal_nan=True), (seed, t, b, field.name, a, e))
        self.assertGreater(checked, 50)


class TestGates(TestCase):
    def test_valid_window_passes(self):
        self.assertIsNone(failed_gate(window(), CFG))

    def test_each_gate_rejects_with_reason(self):
        cases = {'impulse': dict(impulse=0.2999), 'impulse_days': dict(p=50, q=48),
                 'pullback': dict(pullback=0.2501), 'contraction': dict(contraction=0.7501),
                 'higher_lows': dict(higher_lows=False), 'ma_support': dict(ma_support_days=2),
                 'pivot': dict(pivot=94.99, close_t=94.0), 'early_break': dict(pivot=102.01, close_t=101.0)}
        for reason, kw in cases.items():
            self.assertEqual(failed_gate(window(**kw), CFG), reason, kw)

    def test_pivot_must_be_within_adr_of_close(self):
        self.assertEqual(failed_gate(window(pivot=100.0, close_t=94.0, adr20=0.05), CFG), 'pivot')
        self.assertEqual(failed_gate(window(pivot=100.0, close_t=100.01), CFG), 'pivot')  # P < C_t

    def test_thresholds_are_inclusive(self):
        for kw in (dict(impulse=0.30), dict(p=50, q=47), dict(pullback=0.25), dict(contraction=0.75),
                   dict(ma_support_days=3), dict(pivot=95.0, close_t=95.0), dict(pivot=102.0, close_t=102.0),
                   dict(pivot=105.0, close_t=100.0, adr20=0.05, h_p=110.0)):
            self.assertIsNone(failed_gate(window(**kw), CFG), kw)


class TestScore(TestCase):
    def test_score_formula_exact(self):
        best = window(impulse=1.0, pullback=0.0, contraction=0.0, pivot=100.0, close_t=100.0)
        self.assertAlmostEqual(score(best, 1.0), 100.0)
        edge = window(impulse=0.3, pullback=0.25, contraction=0.75, pivot=100.0, close_t=100.0)
        self.assertAlmostEqual(score(edge, 0.98), 30 * 0.98 + 0 + 0 + 5 + 10)

    def test_score_terms_are_clipped(self):
        huge = window(impulse=5.0, pullback=0.0, contraction=0.0, pivot=100.0, close_t=100.0)
        self.assertAlmostEqual(score(huge, 1.0), 100.0)
        far = window(impulse=0.3, pullback=0.25, contraction=0.75, pivot=110.0, close_t=100.0, adr20=0.05)
        self.assertAlmostEqual(score(far, 0.0), 5.0)

    def test_pivot_term_uses_adr(self):
        w = window(impulse=0.3, pullback=0.25, contraction=1.0, pivot=101.0, close_t=100.0, adr20=0.04)
        self.assertAlmostEqual(score(w, 0.0), 10 * (1 - 0.01 / 0.04))


def fake_setup(ticker, score_, b=20, p='2024-03-01'):
    return Setup(ticker=ticker, t=pd.Timestamp('2024-04-01'), b=b, p=pd.Timestamp(p), q=pd.Timestamp('2024-02-01'),
                 h_p=10.0, l_q=7.0, impulse=0.4, pullback=0.1, contraction=0.5, pivot=10.0, close_t=9.9,
                 adr20=0.05, rs_max=0.99, score=score_, setup_id=f'id-{ticker}', atr14=0.5, adv20=1e6)


class TestWatchlist(TestCase):
    def test_watchlist_cap_and_rejected_truncated(self):
        setups = [fake_setup(f'T{i:02d}', float(i)) for i in range(60)]
        candidates = pd.DataFrame({'ticker': [s.ticker for s in setups] + ['NOPE']})
        watch, rejected = build_watchlist(candidates, setups, CFG, {'NOPE': ['impulse', 'pullback']})
        self.assertEqual(len(watch), 50)
        self.assertEqual(watch['ticker'].iloc[0], 'T59')
        self.assertEqual(set(rejected.loc[rejected.reason == 'truncated', 'ticker']), {f'T{i:02d}' for i in range(10)})
        self.assertEqual(rejected.set_index('ticker').loc['NOPE', 'reason'], 'impulse,pullback')

    def test_order_score_then_shorter_b_then_recent_p_then_ticker(self):
        setups = [fake_setup('D', 50.0, b=20, p='2024-03-01'), fake_setup('C', 50.0, b=20, p='2024-03-05'),
                  fake_setup('B', 50.0, b=15), fake_setup('A', 60.0), fake_setup('E', 50.0, b=20, p='2024-03-01')]
        watch, rejected = build_watchlist(pd.DataFrame({'ticker': list('ABCDE')}), setups, CFG, {})
        self.assertEqual(list(watch['ticker']), ['A', 'B', 'C', 'D', 'E'])
        self.assertTrue(rejected.empty)

    def test_candidate_without_reasons_is_no_setup(self):
        _, rejected = build_watchlist(pd.DataFrame({'ticker': ['Z']}), [], CFG, {})
        self.assertEqual(rejected.to_dict('records'), [{'ticker': 'Z', 'reason': 'no_setup'}])


class TestSetupId(TestCase):
    def test_setup_id_stable(self):
        a = setup_id('NVDA', pd.Timestamp('2024-03-01'), pd.Timestamp('2024-02-01'), 1)
        self.assertEqual(a, setup_id('NVDA', pd.Timestamp('2024-03-01 00:00'), pd.Timestamp('2024-02-01'), 1))
        self.assertEqual(len(a), 16)
        int(a, 16)
        self.assertNotEqual(a, setup_id('NVDA', pd.Timestamp('2024-03-01'), pd.Timestamp('2024-02-01'), 2))
        self.assertNotEqual(a, setup_id('NVDA', pd.Timestamp('2024-03-01'), pd.Timestamp('2024-02-02'), 1))

    def test_setup_id_matches_spec_formula(self):
        import hashlib
        expected = hashlib.sha256(b'NVDA|2024-03-01|2024-02-01|1').hexdigest()[:16]
        self.assertEqual(setup_id('NVDA', pd.Timestamp('2024-03-01'), pd.Timestamp('2024-02-01'), 1), expected)
