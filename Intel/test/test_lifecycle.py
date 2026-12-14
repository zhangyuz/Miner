"""WP5.3 lifecycle stage rules: one synthetic profile per stage, boundaries on every threshold."""
import unittest
from dataclasses import replace

from intel.config import DEFAULTS
from intel.scoring.lifecycle import StageInputs, peak_share, stage_for

C = DEFAULTS.lifecycle
EPS = 1e-6

QUIET = StageInputs(status='active', age_days=1.0, mentions_w=3.0, authors=2.0, diffusion=0.1,
                    sentiment_extreme=0.0, attn_ratio=1.0, peak_mentions=3.0, previous=None)
PROFILES = {
    'dormant': replace(QUIET, status='dormant', attn_ratio=5.0, authors=50.0, diffusion=0.9),
    'fading': replace(QUIET, age_days=60.0, mentions_w=10.0, authors=30.0, diffusion=0.9, attn_ratio=0.6,
                      peak_mentions=80.0, sentiment_extreme=0.9),
    'crowded': replace(QUIET, age_days=60.0, mentions_w=80.0, authors=30.0, diffusion=0.8,
                       sentiment_extreme=0.8, attn_ratio=1.1, peak_mentions=80.0),
    'emerging': replace(QUIET, age_days=2.0, mentions_w=15.0, authors=8.0, diffusion=0.4, attn_ratio=2.5,
                        peak_mentions=15.0),
    'mainstream': replace(QUIET, age_days=20.0, mentions_w=60.0, authors=25.0, diffusion=0.7,
                          sentiment_extreme=0.2, attn_ratio=1.1, peak_mentions=70.0),
    'nascent': QUIET,
}


class StageTableTest(unittest.TestCase):
    def test_one_profile_per_stage(self):
        for stage, inputs in PROFILES.items():
            with self.subTest(stage=stage):
                self.assertEqual(stage_for(inputs, C), stage)


class FadingBoundaryTest(unittest.TestCase):
    base = PROFILES['fading']

    def test_peak_must_be_high(self):
        self.assertEqual(stage_for(replace(self.base, peak_mentions=C.fading_min_peak_mentions), C), 'fading')
        self.assertNotEqual(stage_for(replace(self.base, peak_mentions=C.fading_min_peak_mentions - EPS,
                                              mentions_w=1.0), C), 'fading')

    def test_ratio_threshold(self):
        flat = replace(self.base, mentions_w=self.base.peak_mentions)
        self.assertEqual(stage_for(replace(flat, attn_ratio=C.fading_max_ratio), C), 'fading')
        self.assertNotEqual(stage_for(replace(flat, attn_ratio=C.fading_max_ratio + EPS), C), 'fading')

    def test_drop_from_peak_alone_is_enough(self):
        steady = replace(self.base, attn_ratio=1.2)
        at = C.fading_max_peak_share * steady.peak_mentions
        self.assertEqual(stage_for(replace(steady, mentions_w=at), C), 'fading')
        self.assertNotEqual(stage_for(replace(steady, mentions_w=at + EPS), C), 'fading')

    def test_missing_ratio_and_level_never_fade(self):
        self.assertNotEqual(stage_for(replace(self.base, attn_ratio=None, mentions_w=None), C), 'fading')
        self.assertNotEqual(stage_for(replace(self.base, peak_mentions=None), C), 'fading')


class CrowdedBoundaryTest(unittest.TestCase):
    base = PROFILES['crowded']

    def test_age(self):
        self.assertEqual(stage_for(replace(self.base, age_days=C.crowded_min_age_days), C), 'crowded')
        self.assertNotEqual(stage_for(replace(self.base, age_days=C.crowded_min_age_days - EPS), C), 'crowded')

    def test_extremeness(self):
        self.assertEqual(stage_for(replace(self.base, sentiment_extreme=C.crowded_min_extreme), C), 'crowded')
        self.assertEqual(stage_for(replace(self.base, sentiment_extreme=C.crowded_min_extreme - EPS), C),
                         'mainstream')
        self.assertEqual(stage_for(replace(self.base, sentiment_extreme=None), C), 'mainstream')

    def test_needs_mainstream_breadth(self):
        self.assertNotEqual(stage_for(replace(self.base, diffusion=C.mainstream_min_diffusion - EPS), C),
                            'crowded')
        self.assertNotEqual(stage_for(replace(self.base, authors=C.mainstream_min_authors - EPS), C),
                            'crowded')


class EmergingBoundaryTest(unittest.TestCase):
    base = PROFILES['emerging']

    def test_each_threshold(self):
        for field, value in (('attn_ratio', C.emerging_min_ratio), ('authors', C.emerging_min_authors),
                             ('diffusion', C.emerging_min_diffusion)):
            with self.subTest(field=field):
                self.assertEqual(stage_for(replace(self.base, **{field: value}), C), 'emerging')
                self.assertEqual(stage_for(replace(self.base, **{field: value - EPS}), C), 'nascent')
                self.assertEqual(stage_for(replace(self.base, **{field: None}), C), 'nascent')

    def test_accelerating_mainstream_theme_is_still_emerging(self):
        self.assertEqual(stage_for(replace(PROFILES['mainstream'], attn_ratio=C.emerging_min_ratio), C),
                         'emerging')


class MainstreamBoundaryTest(unittest.TestCase):
    base = PROFILES['mainstream']

    def test_each_threshold(self):
        for field, value in (('diffusion', C.mainstream_min_diffusion),
                             ('authors', C.mainstream_min_authors)):
            with self.subTest(field=field):
                self.assertEqual(stage_for(replace(self.base, **{field: value}), C), 'mainstream')
                self.assertEqual(stage_for(replace(self.base, **{field: value - EPS}), C), 'nascent')


class FallbackTest(unittest.TestCase):
    def test_no_rule_keeps_the_previous_stage(self):
        for previous in ('emerging', 'mainstream', 'crowded', 'fading', 'nascent'):
            self.assertEqual(stage_for(replace(QUIET, previous=previous), C), previous)

    def test_dormant_or_no_previous_falls_back_to_nascent(self):
        self.assertEqual(stage_for(replace(QUIET, previous='dormant'), C), 'nascent')
        self.assertEqual(stage_for(QUIET, C), 'nascent')


class PeakShareTest(unittest.TestCase):
    def test_share_and_none(self):
        self.assertEqual(peak_share(5.0, 20.0), 0.25)
        self.assertEqual(peak_share(0.25, 0.5), 0.5)
        self.assertIsNone(peak_share(None, 20.0))
        self.assertIsNone(peak_share(5.0, None))
        self.assertIsNone(peak_share(5.0, 0.0))


if __name__ == '__main__':
    unittest.main()
