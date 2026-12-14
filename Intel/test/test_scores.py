"""WP5.3 rise/fade scores: contributions sum to the score, None contributes 0, zh reasons."""
import random
import unittest
from dataclasses import fields, replace
from datetime import datetime

from intel.config import DEFAULTS
from intel.config.defaults import FADE_TERMS, RISE_TERMS, ScoreCfg
from intel.contracts import ThemeMetric
from intel.scoring.scores import (ScoreInputs, direction_contributions, metric_contributions,
                                  new_author_share, reasons, score_both)

C = DEFAULTS.scores
EMPTY = ScoreInputs(**{f.name: None for f in fields(ScoreInputs)})
RISING = replace(EMPTY, mentions_w=20.0, authors=10.0, new_authors=6.0, diffusion=0.5, diffusion_before=0.2,
                 disagreement=0.8, sentiment=0.6, sentiment_extreme=0.2, attn_ratio=2.1, attn_accel=0.6,
                 rs_spy_5d=0.02, rs_spy_20d=0.01, rs_change=0.03, age_days=3.0, reactivated=False,
                 peak_mentions=20.0)
FADING = replace(EMPTY, mentions_w=90.0, authors=40.0, new_authors=2.0, diffusion=0.9, diffusion_before=0.9,
                 disagreement=0.1, sentiment=0.95, sentiment_extreme=0.9, attn_ratio=0.55, attn_accel=-0.4,
                 rs_spy_5d=-0.03, rs_spy_20d=-0.01, rs_change=-0.04, age_days=75.0, reactivated=False,
                 peak_mentions=200.0)


def row(inputs: ScoreInputs, rise, fade) -> ThemeMetric:
    values = {f: getattr(inputs, f) for f in ('mentions_w', 'authors', 'new_authors', 'diffusion',
                                              'disagreement', 'sentiment', 'sentiment_extreme', 'attn_ratio',
                                              'attn_accel', 'rs_spy_5d', 'rs_spy_20d', 'rs_change', 'age_days',
                                              'reactivated')}
    return ThemeMetric(theme_id='th_000000000001', period='day', ts=datetime(2026, 12, 10), **values,
                       rise_score=rise.value, fade_score=fade.value, contributions=metric_contributions(rise, fade))


class ScoreSumTest(unittest.TestCase):
    def test_contributions_sum_to_the_score(self):
        rng = random.Random(5)
        for _ in range(200):
            x = replace(RISING, **{f.name: rng.uniform(-1, 3) for f in fields(ScoreInputs)
                                   if f.name != 'reactivated'})
            rise, fade = score_both(x, C)
            self.assertEqual(sum(rise.contributions.values()), rise.value)
            self.assertEqual(sum(fade.contributions.values()), fade.value)
            self.assertEqual(set(rise.contributions), set(RISE_TERMS))
            self.assertEqual(set(fade.contributions), set(FADE_TERMS))
            self.assertTrue(0.0 <= rise.value <= 1.0 + 1e-12)
            self.assertTrue(0.0 <= fade.value <= 1.0 + 1e-12)

    def test_all_none_scores_zero(self):
        rise, fade = score_both(EMPTY, C)
        self.assertEqual((rise.value, fade.value), (0.0, 0.0))

    def test_rising_profile_rises_and_fading_profile_fades(self):
        rise, fade = score_both(RISING, C)
        self.assertGreater(rise.value, 0.5)
        self.assertLess(fade.value, 0.2)
        rise, fade = score_both(FADING, C)
        self.assertGreater(fade.value, 0.6)
        self.assertLess(rise.value, 0.2)

    def test_weights_come_from_config(self):
        only_novelty = ScoreCfg(rise_weights={t: (1.0 if t == 'novelty' else 0.0) for t in RISE_TERMS})
        rise, _ = score_both(RISING, only_novelty)
        self.assertAlmostEqual(rise.value, 1 - 3 / C.novelty_days)

    def test_metric_and_direction_contributions_round_trip(self):
        rise, fade = score_both(RISING, C)
        merged = metric_contributions(rise, fade)
        self.assertEqual(set(merged), {f'rise:{t}' for t in RISE_TERMS} | {f'fade:{t}' for t in FADE_TERMS})
        self.assertEqual(direction_contributions(merged, 'rise'), rise.contributions)
        self.assertEqual(direction_contributions(merged, 'fade'), fade.contributions)


class RiseTermTest(unittest.TestCase):
    def terms(self, x):
        return score_both(x, C)[0].contributions

    def test_acceleration_counts_more_from_a_low_base(self):
        low = self.terms(RISING)['attn_ratio']
        high = self.terms(replace(RISING, mentions_w=C.high_level_mentions))['attn_ratio']
        self.assertGreater(low, 0)
        self.assertEqual(high, 0.0)

    def test_no_acceleration_no_term(self):
        self.assertEqual(self.terms(replace(RISING, attn_ratio=1.0))['attn_ratio'], 0.0)
        self.assertEqual(self.terms(replace(RISING, attn_ratio=C.ratio_full, mentions_w=0.0))['attn_ratio'],
                         C.rise_weights['attn_ratio'])

    def test_rs_turn_needs_positive_short_rs_and_shrinks_when_overextended(self):
        self.assertGreater(self.terms(RISING)['rs_turn'], 0)
        self.assertEqual(self.terms(replace(RISING, rs_spy_5d=0.0))['rs_turn'], 0.0)
        self.assertEqual(self.terms(replace(RISING, rs_spy_20d=C.rs_overextended_full))['rs_turn'], 0.0)
        self.assertEqual(self.terms(replace(RISING, rs_change=-0.01))['rs_turn'], 0.0)

    def test_reactivated_is_fully_novel(self):
        self.assertEqual(self.terms(replace(RISING, age_days=400.0, reactivated=True))['novelty'],
                         C.rise_weights['novelty'])
        self.assertEqual(self.terms(replace(RISING, age_days=400.0))['novelty'], 0.0)

    def test_missing_input_contributes_zero(self):
        for name, term in (('attn_ratio', 'attn_ratio'), ('mentions_w', 'attn_ratio'),
                           ('attn_accel', 'attn_accel'), ('diffusion_before', 'diffusion_gain'),
                           ('authors', 'new_authors'), ('disagreement', 'disagreement'),
                           ('rs_change', 'rs_turn'), ('rs_spy_20d', 'rs_turn'), ('age_days', 'novelty')):
            with self.subTest(name=name):
                self.assertEqual(self.terms(replace(RISING, **{name: None}))[term], 0.0)

    def test_zero_authors_is_no_new_author_share(self):
        self.assertEqual(self.terms(replace(RISING, authors=0.0, new_authors=0.0))['new_authors'], 0.0)
        self.assertEqual(new_author_share(1.0, 1.0), 1.0)

    def test_diffusion_gain_is_the_rise_over_the_lag(self):
        got = self.terms(replace(RISING, diffusion=0.3, diffusion_before=0.2))['diffusion_gain']
        self.assertAlmostEqual(got, C.rise_weights['diffusion_gain'] * 0.1 / C.diffusion_gain_full)


class FadeTermTest(unittest.TestCase):
    def terms(self, x):
        return score_both(x, C)[1].contributions

    def test_deceleration_needs_a_high_peak(self):
        self.assertGreater(self.terms(FADING)['decel_from_high'], 0)
        self.assertEqual(self.terms(replace(FADING, peak_mentions=0.0))['decel_from_high'], 0.0)

    def test_drop_from_peak_counts_without_a_ratio(self):
        self.assertGreater(self.terms(replace(FADING, attn_ratio=None))['decel_from_high'], 0)
        self.assertEqual(self.terms(replace(FADING, attn_ratio=None, mentions_w=None))['decel_from_high'], 0.0)

    def test_missing_input_contributes_zero(self):
        for name, term in (('diffusion', 'saturation'), ('new_authors', 'saturation'),
                           ('sentiment_extreme', 'bullish_crowding'), ('rs_change', 'rs_weakening'),
                           ('age_days', 'old_high'), ('mentions_w', 'old_high')):
            with self.subTest(name=name):
                self.assertEqual(self.terms(replace(FADING, **{name: None}))[term], 0.0)

    def test_deceleration_from_the_ratio(self):
        x = replace(FADING, mentions_w=100.0, peak_mentions=100.0, attn_ratio=0.75)
        self.assertAlmostEqual(self.terms(x)['decel_from_high'], C.fade_weights['decel_from_high'] * 0.5)

    def test_deceleration_from_the_peak(self):
        x = replace(FADING, mentions_w=65.0, peak_mentions=100.0, attn_ratio=None)
        self.assertAlmostEqual(self.terms(x)['decel_from_high'], C.fade_weights['decel_from_high'] * 0.5)

    def test_crowding_starts_above_extreme_from(self):
        self.assertEqual(self.terms(replace(FADING, sentiment_extreme=C.extreme_from))['bullish_crowding'], 0.0)


class ReasonTest(unittest.TestCase):
    def test_top_terms_in_zh_in_contribution_order(self):
        rise, fade = score_both(RISING, C)
        got = reasons(row(RISING, rise, fade), 'rise', C)
        self.assertEqual(len(got), C.max_reasons)
        self.assertEqual([r.contribution for r in got],
                         sorted((r.contribution for r in got), reverse=True))
        texts = [r.text for r in got]
        self.assertIn('关注度加速 2.1 倍', texts)
        self.assertIn('相对 SPY 强弱刚转正', texts)

    def test_rs_improving_without_crossing_zero(self):
        x = replace(RISING, rs_spy_20d=0.05, rs_change=0.03)
        rise, fade = score_both(x, C)
        texts = [r.text for r in reasons(row(x, rise, fade), 'rise', ScoreCfg(max_reasons=7))]
        self.assertIn('相对 SPY 强弱改善（+3.0%）', texts)

    def test_rs_turn_text_at_the_zero_crossing(self):
        all_terms = ScoreCfg(max_reasons=7, min_reason_contribution=0.0)
        for rs_20d, rs_change, text in ((0.03, 0.03, '相对 SPY 强弱刚转正'),
                                        (0.0, 0.01, '相对 SPY 强弱改善（+1.0%）')):
            with self.subTest(rs_20d=rs_20d):
                x = replace(RISING, rs_spy_20d=rs_20d, rs_change=rs_change)
                rise, fade = score_both(x, C)
                texts = {r.term: r.text for r in reasons(row(x, rise, fade), 'rise', all_terms)}
                self.assertEqual(texts['rs_turn'], text)

    def test_ties_by_term_name_and_threshold_inclusive(self):
        rise, fade = score_both(EMPTY, C)
        tied = row(EMPTY, rise, fade).model_copy(update={'contributions': {
            'rise:attn_ratio': 0.1, 'rise:attn_accel': 0.1, 'rise:novelty': 0.02, 'rise:disagreement': 0.0}})
        got = reasons(tied, 'rise', ScoreCfg(max_reasons=7, min_reason_contribution=0.02))
        self.assertEqual([r.term for r in got], ['attn_accel', 'attn_ratio', 'novelty'])
        got = reasons(tied, 'rise', ScoreCfg(max_reasons=7, min_reason_contribution=0.0))
        self.assertNotIn('disagreement', [r.term for r in got])

    def test_terms_with_missing_input_are_never_named(self):
        x = replace(RISING, attn_ratio=None, rs_change=None)
        rise, fade = score_both(x, C)
        named = {r.term for r in reasons(row(x, rise, fade), 'rise', ScoreCfg(max_reasons=7))}
        self.assertNotIn('attn_ratio', named)
        self.assertNotIn('rs_turn', named)
        self.assertTrue(named)

    def test_small_contributions_are_not_reasons(self):
        rise, fade = score_both(RISING, C)
        cfg = ScoreCfg(max_reasons=7, min_reason_contribution=0.2)
        self.assertEqual(reasons(row(RISING, rise, fade), 'rise', cfg), [])

    def test_fade_reasons(self):
        rise, fade = score_both(FADING, C)
        texts = [r.text for r in reasons(row(FADING, rise, fade), 'fade', ScoreCfg(max_reasons=5))]
        self.assertIn('关注度从高位回落（短/长 0.55）', texts)
        self.assertIn('观点一边倒看多（看多 95%）', texts)
        self.assertIn('相对 SPY 强弱转弱（-4.0%）', texts)
        self.assertIn('已全面主流化（主流声音 90%），新作者少（占 5%）', texts)
        self.assertIn('老主题长期高位（75 天）', texts)

    def test_every_term_has_a_text(self):
        x = replace(RISING, reactivated=True)
        rise, fade = score_both(x, C)
        everything = ScoreCfg(max_reasons=12, min_reason_contribution=0.0)
        named = {r.term for r in reasons(row(x, rise, fade), 'rise', everything)}
        self.assertEqual(named, set(RISE_TERMS))
        texts = {r.term: r.text for r in reasons(row(x, rise, fade), 'rise', everything)}
        self.assertEqual(texts['novelty'], '沉寂后重新激活')
        self.assertEqual(texts['new_authors'], '新作者 6 位（占 60%）')
        self.assertEqual(texts['disagreement'], '多空分歧大（看多 60%）')
        self.assertEqual(texts['diffusion_gain'], '向主流扩散（主流声音 50%）')
        self.assertEqual(texts['attn_accel'], '加速度仍在上升（+0.60）')


if __name__ == '__main__':
    unittest.main()
