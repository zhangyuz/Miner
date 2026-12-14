"""EmbedCfg: defaults from the WP2.1 spike, overridable from Mongo, validated."""
import unittest

from pydantic import ValidationError

from intel.config import DEFAULTS, IntelSettings, load_settings, save_overrides
from intel.config.defaults import EmbedCfg

from _intel_testdb import IntelDbTestCase


class EmbedCfgDefaultsTest(unittest.TestCase):

    def test_defaults_match_spike_pick(self):
        # docs/superpowers/specs/2026-12-13-intel-embedding-spike.md
        cfg = DEFAULTS.embed
        self.assertEqual(cfg.model, 'sentence-transformers/paraphrase-multilingual-mpnet-base-v2')
        self.assertEqual(cfg.dim, 768)
        self.assertEqual(cfg.text_prefix, '')
        self.assertEqual(cfg.same_story_threshold, 0.62)
        self.assertEqual(cfg.qdrant_url, 'http://qdrant:6333')
        self.assertEqual(cfg.batch_size, 32)
        self.assertEqual(cfg.max_chars, 1000)          # coarse pre-cut; the token cap decides
        self.assertEqual(cfg.max_tokens, 128)
        self.assertEqual(cfg.max_per_round, 300)

    def test_item_vectors_are_kept_longer_than_any_window_reading_them(self):
        self.assertEqual(DEFAULTS.embed.item_retention_days, 60)
        short_windows = {'embed': {'centroid_days': 1}, 'theme': {'discover_window_days': 1,
                                                                  'basket_window_days': 1}}
        IntelSettings.model_validate({**short_windows, 'embed': {'centroid_days': 1,
                                                                 'item_retention_days': 3}})
        for longer in ({'embed': {'centroid_days': 3}}, {'theme': {'discover_window_days': 3}},
                       {'theme': {'basket_window_days': 3}}, {'story': {'window_hours': 72}}):
            merged = {k: {**short_windows.get(k, {}), **longer.get(k, {})}
                      for k in {*short_windows, *longer}}
            merged['embed'] = {**merged.get('embed', {}), 'item_retention_days': 3}
            with self.subTest(longer=longer), self.assertRaises(ValidationError):
                IntelSettings.model_validate(merged)

    def test_embed_is_a_settings_section(self):
        self.assertIs(IntelSettings.model_fields['embed'].annotation, EmbedCfg)

    def test_rejects_bad_values(self):
        for bad in ({'same_story_threshold': 0}, {'same_story_threshold': 1.5}, {'dim': 0},
                    {'threads': -1}, {'max_chars': 0}, {'max_tokens': 0}, {'max_tokens': 513},
                    {'modle': 'x'}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                EmbedCfg(**bad)


class EmbedCfgOverrideTest(IntelDbTestCase):

    def test_override_from_mongo(self):
        save_overrides(self.db, {'embed': {'batch_size': 8, 'same_story_threshold': 0.7}})
        cfg = load_settings(self.db).embed
        self.assertEqual((cfg.batch_size, cfg.same_story_threshold), (8, 0.7))
        self.assertEqual(cfg.model, DEFAULTS.embed.model)


if __name__ == '__main__':
    unittest.main()
