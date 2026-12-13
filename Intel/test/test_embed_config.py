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
        self.assertEqual(cfg.max_chars, 500)

    def test_embed_is_last_settings_field(self):
        self.assertEqual(list(IntelSettings.model_fields)[-1], 'embed')

    def test_rejects_bad_values(self):
        for bad in ({'same_story_threshold': 0}, {'same_story_threshold': 1.5}, {'dim': 0},
                    {'threads': -1}, {'max_chars': 0}, {'modle': 'x'}):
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
