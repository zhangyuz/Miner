import unittest
from unittest.mock import Mock, patch

from celery.schedules import crontab
from minerworkers import PeriodicJob, add_periodic_jobs

HOURLY = PeriodicJob('hourly', crontab(minute=5), Mock(), expires=600)


class PeriodicJobsTest(unittest.TestCase):
    def added(self, in_production: bool) -> list:
        beat = Mock()
        with patch('minerworkers.is_prod', return_value=in_production):
            add_periodic_jobs(beat, HOURLY)
        return beat.add_periodic_task.call_args_list

    def test_every_job_is_added_with_its_name_and_expiry(self):
        (args, options), = self.added(in_production=True)
        self.assertEqual(args, (HOURLY.schedule, HOURLY.task.s.return_value))
        self.assertEqual(options, {'name': 'hourly', 'expires': 600})

    def test_nothing_runs_by_itself_outside_production(self):
        self.assertEqual(self.added(in_production=False), [])


if __name__ == '__main__':
    unittest.main()
