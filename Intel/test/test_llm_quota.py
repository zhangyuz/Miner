"""Usage ledger, USD pricing, per-purpose daily caps and 429 back-off."""
import unittest
from datetime import datetime, timedelta

from intel.config import DEFAULTS, save_overrides
from intel.contracts import LlmUsage
from intel.llm import quota
from intel.llm.base import TokenUsage
from intel.store import find

from _intel_testdb import IntelDbTestCase

NOW = datetime(2026, 12, 13, 15, 0)          # 10:00 ET
HAIKU, OPUS = 'claude-haiku-5-5', 'claude-opus-5-5'


class PricingTest(unittest.TestCase):
    def test_ledger_date_is_eastern(self):
        self.assertEqual(quota.ledger_date(NOW, DEFAULTS), '20261213')
        self.assertEqual(quota.ledger_date(datetime(2026, 12, 14, 3, 0), DEFAULTS), '20261213')
        self.assertEqual(quota.ledger_date(datetime(2026, 12, 14, 5, 0), DEFAULTS), '20261214')
        self.assertEqual(quota.ledger_date(datetime(2026, 7, 2, 3, 30), DEFAULTS), '20260701')  # EDT

    def test_cost_formula(self):
        usage = TokenUsage(input_tokens=1_000_000, output_tokens=1_000_000,
                           cache_read_tokens=1_000_000, cache_write_tokens=1_000_000)
        # opus 5.5: 4 in + 20 out + 4*0.05 read + 4*1.25 write
        self.assertAlmostEqual(quota.cost_usd(DEFAULTS, OPUS, usage, batch=False), 29.2)
        self.assertAlmostEqual(quota.cost_usd(DEFAULTS, OPUS, usage, batch=True), 14.6)
        # haiku 5.5: 0.1 + 0.5 + 0.1*0.1 + 0.1*1.25
        self.assertAlmostEqual(quota.cost_usd(DEFAULTS, HAIKU, usage, batch=False), 0.735)

    def test_unpriced_model_priced_at_most_expensive(self):
        usage = TokenUsage(input_tokens=1_000_000, output_tokens=1_000_000,
                           cache_read_tokens=1_000_000)
        # max input 4, max output 20, max read multiplier 0.1
        self.assertAlmostEqual(quota.cost_usd(DEFAULTS, 'claude-opus-4-8', usage, batch=False),
                               24.4)


class LedgerTest(IntelDbTestCase):
    def test_record_increments(self):
        u = TokenUsage(input_tokens=1000, output_tokens=500, cache_read_tokens=200,
                       cache_write_tokens=100)
        usd1 = quota.record(self.db, DEFAULTS, 'brief', OPUS, u, calls=1, batch=False, now=NOW)
        usd2 = quota.record(self.db, DEFAULTS, 'brief', OPUS, u, calls=2, batch=False, now=NOW)
        docs = find(self.db, LlmUsage, {})
        self.assertEqual(len(docs), 1)
        doc = docs[0]
        self.assertEqual((doc.date, doc.model, doc.purpose), ('20261213', OPUS, 'brief'))
        self.assertEqual((doc.calls, doc.input_tokens, doc.output_tokens, doc.cache_read_tokens,
                          doc.cache_write_tokens), (3, 2000, 1000, 400, 200))
        self.assertAlmostEqual(doc.usd, usd1 + usd2)
        self.assertGreater(usd1, 0)

    def test_over_cap_sums_models_of_purpose_today(self):
        cap = DEFAULTS.llm.cap_for('brief')                       # 1.5
        big = TokenUsage(input_tokens=200_000)                    # 0.8 USD on opus
        quota.record(self.db, DEFAULTS, 'brief', OPUS, big, calls=1, batch=False, now=NOW)
        self.assertFalse(quota.over_cap(self.db, DEFAULTS, 'brief', NOW))
        quota.record(self.db, DEFAULTS, 'brief', HAIKU, TokenUsage(output_tokens=1_000_000),
                     calls=1, batch=False, now=NOW)               # +0.5
        self.assertFalse(quota.over_cap(self.db, DEFAULTS, 'brief', NOW))
        quota.record(self.db, DEFAULTS, 'brief', OPUS, TokenUsage(input_tokens=60_000), calls=1,
                     batch=False, now=NOW)                        # +0.24 -> 1.54
        self.assertGreaterEqual(quota.spent_today(self.db, DEFAULTS, 'brief', NOW), cap)
        self.assertTrue(quota.over_cap(self.db, DEFAULTS, 'brief', NOW))
        self.assertFalse(quota.over_cap(self.db, DEFAULTS, 'theme_name', NOW))
        self.assertFalse(quota.over_cap(self.db, DEFAULTS, 'brief', NOW + timedelta(days=1)))

    def test_zero_cap_disables_purpose(self):
        settings = save_overrides(self.db, {'llm': {'daily_usd_caps': {'brief': 0}}})
        self.assertTrue(quota.over_cap(self.db, settings, 'brief', NOW))


class BackoffTest(unittest.TestCase):
    def test_backoff_window(self):
        b = quota.Backoff(DEFAULTS)
        self.assertIsNone(b.blocked_until(OPUS, NOW))
        b.hit(OPUS, NOW, retry_after_s=None)
        self.assertEqual(b.blocked_until(OPUS, NOW + timedelta(seconds=59)),
                         NOW + timedelta(seconds=60))
        self.assertIsNone(b.blocked_until(HAIKU, NOW))
        self.assertIsNone(b.blocked_until(OPUS, NOW + timedelta(seconds=60)))

    def test_retry_after_wins_when_larger(self):
        b = quota.Backoff(DEFAULTS)
        b.hit(OPUS, NOW, retry_after_s=300)
        self.assertIsNotNone(b.blocked_until(OPUS, NOW + timedelta(seconds=299)))
        b2 = quota.Backoff(DEFAULTS)
        b2.hit(OPUS, NOW, retry_after_s=5)
        self.assertIsNotNone(b2.blocked_until(OPUS, NOW + timedelta(seconds=30)))


if __name__ == '__main__':
    unittest.main()
