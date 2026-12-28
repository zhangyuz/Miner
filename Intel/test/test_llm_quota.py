import unittest
from datetime import datetime, timedelta

from intel.llm import quota
from intel.llm.base import TokenUsage

from _intel_testdb import IntelDbTestCase

NOW = datetime(2026, 12, 13, 15, 0)
HAIKU, OPUS = 'claude-haiku-5-5', 'claude-opus-5-5'
MILLION = 1_000_000


class PricingTest(unittest.TestCase):
    def test_cost_formula(self):
        usage = TokenUsage(input_tokens=MILLION, output_tokens=MILLION, cache_read_tokens=MILLION,
                           cache_write_tokens=MILLION)
        self.assertAlmostEqual(quota.cost_usd(OPUS, usage, batch=False), 29.2)
        self.assertAlmostEqual(quota.cost_usd(OPUS, usage, batch=True), 14.6)
        self.assertAlmostEqual(quota.cost_usd(HAIKU, usage, batch=False), 0.735)

    def test_unpriced_model_priced_at_most_expensive(self):
        usage = TokenUsage(input_tokens=MILLION, output_tokens=MILLION, cache_read_tokens=MILLION)
        self.assertAlmostEqual(quota.cost_usd('claude-opus-4-8', usage, batch=False), 24.4)


class LedgerTest(IntelDbTestCase):
    def test_spending_is_summed_per_purpose_and_eastern_day(self):
        quota.record(self.db, 'brief', OPUS, TokenUsage(input_tokens=200_000), calls=1, batch=False, now=NOW)
        quota.record(self.db, 'brief', HAIKU, TokenUsage(output_tokens=MILLION), calls=1, batch=False,
                     now=datetime(2026, 12, 14, 3, 0))
        self.assertAlmostEqual(quota.spent_today(self.db, 'brief', NOW), 1.3)
        self.assertEqual(quota.spent_today(self.db, 'theme_name', NOW), 0)
        self.assertEqual(quota.spent_today(self.db, 'brief', NOW + timedelta(days=1)), 0)


class BackoffTest(unittest.TestCase):
    def test_backoff_window(self):
        backoff = quota.Backoff()
        self.assertIsNone(backoff.blocked_until(OPUS, NOW))
        backoff.hit(OPUS, NOW, retry_after_s=None)
        self.assertEqual(backoff.blocked_until(OPUS, NOW + timedelta(seconds=59)), NOW + timedelta(seconds=60))
        self.assertIsNone(backoff.blocked_until(HAIKU, NOW))
        self.assertIsNone(backoff.blocked_until(OPUS, NOW + timedelta(seconds=60)))


if __name__ == '__main__':
    unittest.main()
