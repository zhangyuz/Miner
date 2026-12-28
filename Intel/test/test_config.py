import unittest

from pydantic import ValidationError

from intel.config import DEFAULTS, IntelSettings
from intel.feeds import DEFAULT_FEEDS


class ConfigTest(unittest.TestCase):
    def test_a_setting_that_cannot_work_is_rejected(self):
        for bad in ({'theme': {'min_event': 6}},
                    {'cadence': {'x_peak_start_hour': 20, 'x_peak_end_hour': 20}}, {'cadence': {'x_peak_minutes': 61}},
                    {'cadence': {'brief_time': '8:30'}},
                    {'attention': {'short_half_life_hours': 200}},
                    {'theme': {'ambiguous_low': 0.7}},
                    {'calls': {'rise_stages': ['booming']}},
                    {'scores': {'rise_weights': {**DEFAULTS.scores.rise_weights, 'novelty': 0.5}}},
                    {'scores': {'fade_weights': {'rs_weakening': 1.5, 'old_high': -0.5}}}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                IntelSettings.model_validate(bad)

    def test_each_llm_purpose_has_a_model_and_a_daily_cap(self):
        self.assertEqual(set(type(DEFAULTS.llm.models).model_fields),
                         set(type(DEFAULTS.llm.daily_usd_caps).model_fields))

    def test_the_default_feeds_are_https_and_have_unique_addresses(self):
        urls = [feed['url'] for feed in DEFAULT_FEEDS.values()]
        self.assertTrue(all(url.startswith('https://') for url in urls))
        self.assertEqual(len(set(urls)), len(urls))


if __name__ == '__main__':
    unittest.main()
