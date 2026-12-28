import unittest

from intel.config import save_overrides

from _intel_testdb import IntelDbTestCase


class LlmRuntimeOverrideTest(IntelDbTestCase):
    def test_keys_must_equal_purposes(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'effort': {'nope': 'low'}}})
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'max_tokens': {'nope': 100}}})
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'timeout_s': {'nope': 100}}})

    def test_bad_tz_rejected(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'ledger_tz': 'Mars/Olympus'}})

    def test_cache_multiplier_for_unknown_model_rejected(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'llm_runtime': {'cache_read_multiplier': {'gpt-x': 0.1}}})


if __name__ == '__main__':
    unittest.main()
