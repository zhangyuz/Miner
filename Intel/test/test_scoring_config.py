"""Scoring Epic config: sections exist, weights are well formed, every section says it is uncalibrated."""
import unittest

from pydantic import ValidationError

from intel.config import DEFAULTS
from intel.config.defaults import (AttentionCfg, CallCfg, IntelSettings, LifecycleCfg, ScoreCfg,
                                   RISE_TERMS, FADE_TERMS)


class ScoringConfigTest(unittest.TestCase):
    def test_sections_are_the_last_settings_fields(self):
        self.assertEqual(list(IntelSettings.model_fields)[-6:],
                         ['attention', 'lifecycle', 'scores', 'calls', 'after_close', 'replay'])

    def test_every_section_documents_that_it_is_uncalibrated(self):
        for section in (AttentionCfg, LifecycleCfg, ScoreCfg, CallCfg):
            self.assertIn('uncalibrated', section.__doc__, section.__name__)

    def test_default_weights_cover_every_term_and_sum_to_one(self):
        self.assertEqual(set(DEFAULTS.scores.rise_weights), set(RISE_TERMS))
        self.assertEqual(set(DEFAULTS.scores.fade_weights), set(FADE_TERMS))
        self.assertAlmostEqual(sum(DEFAULTS.scores.rise_weights.values()), 1.0)
        self.assertAlmostEqual(sum(DEFAULTS.scores.fade_weights.values()), 1.0)

    def test_weights_with_a_missing_or_unknown_term_are_rejected(self):
        rise = dict(DEFAULTS.scores.rise_weights)
        rise.pop('novelty')
        with self.assertRaises(ValidationError):
            ScoreCfg(rise_weights=rise)
        with self.assertRaises(ValidationError):
            ScoreCfg(fade_weights={**DEFAULTS.scores.fade_weights, 'mood': 0.0})

    def test_weights_must_sum_to_one(self):
        with self.assertRaises(ValidationError):
            ScoreCfg(rise_weights={**DEFAULTS.scores.rise_weights, 'novelty': 0.5})

    def test_negative_weight_rejected(self):
        weights = {term: 0.0 for term in FADE_TERMS}
        weights['rs_weakening'], weights['old_high'] = 1.5, -0.5
        with self.assertRaises(ValidationError):
            ScoreCfg(fade_weights=weights)

    def test_warm_up_fits_in_the_baseline(self):
        with self.assertRaises(ValidationError):
            AttentionCfg(min_history_days=31, baseline_days=30)
        self.assertEqual(AttentionCfg(min_history_days=30, baseline_days=30).min_history_days, 30)

    def test_short_half_life_must_be_below_long(self):
        with self.assertRaises(ValidationError):
            AttentionCfg(short_half_life_hours=200, long_half_life_hours=168)

    def test_alerting_stages_are_stage_names(self):
        self.assertEqual(DEFAULTS.calls.rise_stages, ('emerging',))
        self.assertEqual(DEFAULTS.calls.fade_stages, ('crowded', 'fading'))
        with self.assertRaises(ValidationError):
            CallCfg(rise_stages=('booming',))


if __name__ == '__main__':
    unittest.main()
