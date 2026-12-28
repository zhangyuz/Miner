from intel.config import save_overrides

from _intel_testdb import IntelDbTestCase


class RuntimeConfigTest(IntelDbTestCase):
    def test_unschedulable_cadence_rejected(self):
        for bad in ({'x_peak_start_hour': 20, 'x_peak_end_hour': 20},
                    {'x_peak_start_hour': 21, 'x_peak_end_hour': 5},
                    {'x_peak_minutes': 61}, {'x_offpeak_minutes': 90},
                    {'news_minutes': 1441}, {'discover_minutes': 100000}):
            with self.assertRaises(ValueError, msg=bad):
                save_overrides(self.db, {'cadence': bad})
        save_overrides(self.db, {'cadence': {'x_peak_minutes': 60, 'discover_minutes': 1440}})
