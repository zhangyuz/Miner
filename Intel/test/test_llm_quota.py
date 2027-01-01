import unittest
from datetime import datetime, timedelta

from intel.llm import quota
from intel.llm.base import TokenUsage

from _intel_testdb import IntelDbTestCase

NOW = datetime(2026, 12, 13, 15, 0)
HAIKU, OPUS = 'claude-haiku-5-5', 'claude-opus-5-6'
MILLION = 1_000_000


class PricingTest(unittest.TestCase):
    def test_cost_formula(self):
        usage = TokenUsage(input_tokens=MILLION, output_tokens=MILLION, cache_read_tokens=MILLION,
                           cache_write_tokens=MILLION)
        self.assertAlmostEqual(quota.cost_usd(OPUS, usage), 29.2)
        self.assertAlmostEqual(quota.cost_usd('claude-opus-5-5', usage), 29.2)
        self.assertAlmostEqual(quota.cost_usd(HAIKU, usage), 0.735)

    def test_a_model_without_a_price_costs_as_much_as_the_dearest(self):
        usage = TokenUsage(input_tokens=MILLION, output_tokens=MILLION, cache_read_tokens=MILLION)
        for model in ('claude-opus-5', 'claude-opus-4-8', 'without a price'):
            self.assertAlmostEqual(quota.cost_usd(model, usage), 30.5)


class LedgerTest(IntelDbTestCase):
    def test_spending_is_summed_per_purpose_and_eastern_day(self):
        quota.record(self.db, 'brief', OPUS, TokenUsage(input_tokens=200_000), calls=1, now=NOW)
        quota.record(self.db, 'brief', HAIKU, TokenUsage(output_tokens=MILLION), calls=1,
                     now=datetime(2026, 12, 14, 3, 0))
        self.assertAlmostEqual(quota.spent_today(self.db, 'brief', NOW), 1.3)
        self.assertEqual(quota.spent_today(self.db, 'theme_name', NOW), 0)
        self.assertEqual(quota.spent_today(self.db, 'brief', NOW + timedelta(days=1)), 0)

    def test_spending_is_summed_over_the_eastern_month(self):
        for purpose, model, now in (('brief', OPUS, datetime(2026, 12, 1, 5, 0)), ('digest', HAIKU, NOW),
                                    ('brief', OPUS, datetime(2027, 1, 1, 4, 59)),
                                    ('brief', OPUS, datetime(2026, 12, 1, 4, 59)),
                                    ('brief', OPUS, datetime(2027, 1, 1, 5, 0))):
            quota.record(self.db, purpose, model, TokenUsage(input_tokens=MILLION), calls=1, now=now)
        self.assertAlmostEqual(quota.spent_this_month(self.db, NOW), 8.1)


class BackoffTest(unittest.TestCase):
    def test_backoff_window(self):
        backoff = quota.Backoff()
        self.assertEqual(backoff.problem(OPUS, NOW), '')
        backoff.hit(OPUS, NOW, None, '529 overloaded_error')
        self.assertEqual(backoff.problem(OPUS, NOW + timedelta(seconds=59)),
                         f'529 overloaded_error; asked again after {NOW + timedelta(seconds=60):%H:%M:%S} UTC')
        self.assertEqual(backoff.problem(HAIKU, NOW), '')
        self.assertEqual(backoff.problem(OPUS, NOW + timedelta(seconds=60)), '')


if __name__ == '__main__':
    unittest.main()
