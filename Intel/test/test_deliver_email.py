"""WP7.1: email delivery (breaking alerts, pre-market brief, close report). Never sends mail: the
sender is a recording fake; the LLM is FakeLLM."""
from __future__ import annotations

import unittest

from intel.config import DEFAULTS, IntelSettings


class ConfigTest(unittest.TestCase):
    def test_email_section_present(self):
        cfg = DEFAULTS.email
        self.assertGreater(cfg.max_html_bytes, 10_000)
        self.assertLessEqual(cfg.max_html_bytes, 102_000)        # Gmail clips larger messages
        self.assertGreaterEqual(cfg.pending_resend_minutes, 1)
        self.assertEqual(cfg.tz, 'America/New_York')

    def test_unknown_tz_rejected(self):
        with self.assertRaises(ValueError):
            IntelSettings.model_validate({'email': {'tz': 'Mars/Olympus'}})


if __name__ == '__main__':
    unittest.main()
