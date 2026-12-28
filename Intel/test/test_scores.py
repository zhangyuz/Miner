import random
import unittest
from dataclasses import fields, replace
from datetime import datetime

from intel.config import DEFAULTS
from intel.config.defaults import FADE_TERMS, RISE_TERMS, ScoreCfg
from intel.contracts import ThemeMetric
from intel.scoring.scores import (ScoreInputs, direction_contributions, metric_contributions,
                                  reasons, score_both)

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

    def test_metric_and_direction_contributions_round_trip(self):
        rise, fade = score_both(RISING, C)
        merged = metric_contributions(rise, fade)
        self.assertEqual(set(merged), {f'rise:{t}' for t in RISE_TERMS} | {f'fade:{t}' for t in FADE_TERMS})
        self.assertEqual(direction_contributions(merged, 'rise'), rise.contributions)
        self.assertEqual(direction_contributions(merged, 'fade'), fade.contributions)


class ReasonTest(unittest.TestCase):
    def test_top_terms_in_zh_in_contribution_order(self):
        rise, fade = score_both(RISING, C)
        got = reasons(row(RISING, rise, fade), 'rise', C)
        self.assertEqual(len(got), C.max_reasons)
        self.assertEqual([r.contribution for r in got],
                         sorted((r.contribution for r in got), reverse=True))
        texts = [r.text for r in got]
        self.assertIn('关注度加速 2.1 倍', texts)
        self.assertIn('相对 SPY 强弱改善（+3.0%，20 日 +1.0%）', texts)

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
