"""WP0.3 config section: cadences outside Cadence and run expiry."""
from intel.config import DEFAULTS, load_settings, save_overrides

from _intel_testdb import IntelDbTestCase


class RuntimeConfigTest(IntelDbTestCase):
    def test_defaults(self):
        r = DEFAULTS.runtime
        self.assertEqual((r.health_check_minutes, r.gdelt_minutes, r.theme_metrics_minutes),
                         (10, 60, 60))
        self.assertEqual(r.expires_fraction, 0.8)

    def test_override_round_trips(self):
        save_overrides(self.db, {'runtime': {'health_check_minutes': 5}})
        self.assertEqual(load_settings(self.db).runtime.health_check_minutes, 5)

    def test_zero_expiry_fraction_rejected(self):
        with self.assertRaises(ValueError):
            save_overrides(self.db, {'runtime': {'expires_fraction': 0}})
