"""LlmRuntime: per-purpose effort/max_tokens and the LLM layer's intervals, validated."""
import unittest

from intel.config import DEFAULTS, PURPOSES, load_settings, save_overrides

from _intel_testdb import IntelDbTestCase


class LlmRuntimeDefaultsTest(unittest.TestCase):
    def test_defaults(self):
        rt = DEFAULTS.llm_runtime
        self.assertEqual(rt.effort['annotate'], 'low')
        self.assertEqual(rt.max_tokens['annotate'], 2048)
        self.assertEqual(set(rt.effort), set(PURPOSES))
        self.assertEqual(set(rt.max_tokens), set(PURPOSES))
        self.assertEqual(set(rt.timeout_s), set(PURPOSES))
        self.assertEqual(rt.ledger_tz, 'America/New_York')
        self.assertEqual(rt.batch_results_give_up_hours, 72)
        self.assertEqual(rt.cache_read_multiplier['claude-opus-5-5'], 0.05)
        self.assertEqual(rt.cache_read_multiplier['claude-haiku-5-5'], 0.1)

    def test_theme_assignment_has_its_own_purpose_within_the_same_total_cap(self):
        # WP4.1 band judgments are frequent; WP5's stage/direction judge is daily. Separate caps
        # stop one starving the other; the total daily cap is unchanged (user plan B budget).
        self.assertIn('theme_assign', PURPOSES)
        caps = DEFAULTS.llm.daily_usd_caps
        self.assertEqual(DEFAULTS.llm.model_for('theme_assign'), 'claude-opus-5-5')
        self.assertAlmostEqual(sum(getattr(caps, p) for p in PURPOSES), 8.5)
        self.assertEqual(DEFAULTS.llm_runtime.effort['theme_assign'], 'medium')

    def test_runtime_is_a_settings_field(self):
        # Field order is an integration detail (each lane appended its own section).
        self.assertIn('llm_runtime', type(DEFAULTS).model_fields)


class LlmRuntimeOverrideTest(IntelDbTestCase):
    def test_override_one_purpose(self):
        save_overrides(self.db, {'llm_runtime': {'effort': {'brief': 'high'}}})
        rt = load_settings(self.db).llm_runtime
        self.assertEqual(rt.effort['brief'], 'high')
        self.assertEqual(rt.effort['annotate'], 'low')

    def test_keys_must_equal_purposes(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'effort': {'nope': 'low'}}})
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'max_tokens': {'nope': 100}}})
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'timeout_s': {'nope': 100}}})

    def test_bad_effort_rejected(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'effort': {'brief': 'extreme'}}})

    def test_max_tokens_bounds(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'max_tokens': {'brief': 25000}}})
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'max_tokens': {'brief': 0}}})

    def test_bad_tz_rejected(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'ledger_tz': 'Mars/Olympus'}})

    def test_cache_multiplier_for_unknown_model_rejected(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'cache_read_multiplier': {'gpt-x': 0.1}}})


if __name__ == '__main__':
    unittest.main()
