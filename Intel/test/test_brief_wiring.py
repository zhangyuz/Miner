"""The brief/report hooks call WP7.1 with the configured client and the HTML mail sender, and each
has retry runs: a sent brief makes a re-run a no-op, a failed or lost one is resent. The close report follows each
after-close round of the evening."""
import unittest
from unittest.mock import patch

from detonator import send_html_email

from intel.config import DEFAULTS
from intel.llm.fake import FakeLLM
from intel.tasks import build_schedules, process

DB = object()


class BriefHooksTest(unittest.TestCase):

    def check(self, hook, target):
        client, result = FakeLLM(), object()
        with patch('intel.llm.make_client', return_value=client), \
                patch(target, return_value=result) as ran:
            self.assertIs(hook(DB, DEFAULTS), result)
        ran.assert_called_once_with(DB, DEFAULTS, client, send_html_email)

    def test_premarket_brief(self):
        self.check(process.run_premarket_brief, 'intel.deliver.email.run_premarket_brief')

    def test_close_report(self):
        self.check(process.run_close_report, 'intel.deliver.email.run_close_report')


class BriefRetryScheduleTest(unittest.TestCase):

    def test_the_close_report_has_no_run_of_its_own_before_the_last_after_close_round(self):
        names = {e.name for e in build_schedules(DEFAULTS) if e.task is process.close_report}
        self.assertEqual(names, {'intel-close-report-retry1', 'intel-close-report-retry2'})

    def test_each_brief_is_retried_30_and_60_minutes_later_on_weekdays(self):
        by_name = {e.name: e for e in build_schedules(DEFAULTS)}
        for base, task, times in (
                ('intel-premarket-brief', process.premarket_brief, [(9, 0), (9, 30)]),
                ('intel-close-report', process.close_report, [(22, 45), (23, 15)])):
            for n, (hour, minute) in enumerate(times, 1):
                entry = by_name[f'{base}-retry{n}']
                self.assertIs(entry.task, task)
                s = entry.schedule
                self.assertEqual((s.hour, s.minute, s.day_of_week),
                                 ({hour}, {minute}, {1, 2, 3, 4, 5}))


if __name__ == '__main__':
    unittest.main()
