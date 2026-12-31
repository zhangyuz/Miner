from __future__ import annotations

import unittest

from intel.config import DEFAULTS
from intel.timetable import evening_runs, hours_of_report, report_tries

EVENING = ['17:15', '17:45', '18:15', '18:45', '19:15', '19:45', '20:15', '20:45', '21:15', '21:45', '22:15']


class TimetableTest(unittest.TestCase):
    def test_the_times_of_the_reports(self):
        for kind, trading, tries, hours in (
                ('premarket', True, ['08:30', '09:00', '09:30'], {8, 9}), ('premarket', False, [], set()),
                ('close', True, [*EVENING, '22:45', '23:15'], {20, 22, 23}),
                ('close', False, ['22:00', '22:30', '23:00'], {22, 23})):
            with self.subTest(kind=kind, trading=trading):
                self.assertEqual(report_tries(kind, DEFAULTS.cadence, trading), tries)
                self.assertEqual(hours_of_report(kind, DEFAULTS.cadence, trading), hours)

    def test_the_last_evening_run_does_not_move_with_the_first(self):
        for first, expected in (('17:15', EVENING), ('21:20', ['21:20', '21:50', '22:15']), ('21:45', ['21:45', '22:15']),
                                ('23:00', ['22:15'])):
            with self.subTest(first=first):
                self.assertEqual(evening_runs(DEFAULTS.cadence.model_copy(update={'after_close_time': first})), expected)


if __name__ == '__main__':
    unittest.main()
