import unittest
from dataclasses import replace

from intel.config import DEFAULTS
from intel.scoring.lifecycle import StageInputs, stage_for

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

    def test_a_slowdown_or_a_drop_from_the_peak_is_enough(self):
        for steady in ({'attn_ratio': 1.0}, {'mentions_w': 80.0}):
            with self.subTest(**steady):
                self.assertEqual(stage_for(replace(self.base, **steady), C), 'fading')

    def test_missing_ratio_and_level_never_fade(self):
        self.assertNotEqual(stage_for(replace(self.base, attn_ratio=None, mentions_w=None), C), 'fading')
        self.assertNotEqual(stage_for(replace(self.base, peak_mentions=None), C), 'fading')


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


if __name__ == '__main__':
    unittest.main()
