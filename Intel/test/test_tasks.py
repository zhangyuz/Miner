import os
import re
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from celery.app.utils import find_app
from celery.exceptions import SoftTimeLimitExceeded
from minerworkers import app

from intel.config import DEFAULTS
from intel.contracts import RoundResult, StageState
from intel.llm.base import Answer, Outcome
from intel.llm.patient import PATIENCE_S
from intel.store import get
from intel.tasks import UtcCrontab, build_schedules, ingest, media, process, register_schedules
from intel.tasks._lease import LocalLeases, RedisLeases
from intel.tasks._stage import TIME_LIMIT_MINUTES, late, run_stage
from intel.timetable import evening_runs, hours_of_report, report_tries

from _clock import Clock
from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase

ENTRY = Path(__file__).resolve().parents[2] / 'Deploy' / 'intel' / 'docker_entry.sh'
WEEKDAYS = {1, 2, 3, 4, 5}
EVENING = ['17:15', '17:45', '18:15', '18:45', '19:15', '19:45', '20:15', '20:45', '21:15', '21:45', '22:15']


def with_cadence(**changes):
    return DEFAULTS.model_copy(update={'cadence': DEFAULTS.cadence.model_copy(update=changes)})


def intel_tasks():
    return [task for name, task in app.tasks.items() if name.startswith('intel.')]


def queue_of(task):
    return app.amqp.router.route({}, task.name)['queue'].name


class ScheduleTest(unittest.TestCase):
    def times(self, prefix, task, days=WEEKDAYS):
        entries = [e for e in build_schedules(DEFAULTS) if e.name.startswith(prefix)]
        self.assertTrue(all(e.task is task and e.schedule.day_of_week == days for e in entries))
        return [f'{h}:{m:02}' for e in entries for h in e.schedule.hour for m in e.schedule.minute]

    def test_every_hour_of_the_week_has_exactly_one_x_schedule(self):
        for hours in ((4, 20), (6, 18), (0, 24)):
            settings = with_cadence(x_peak_start_hour=hours[0], x_peak_end_hour=hours[1])
            x = [e for e in build_schedules(settings) if e.task is ingest.collect_x]
            covered = [(day, hour) for e in x for day in e.schedule.day_of_week for hour in e.schedule.hour]
            self.assertEqual(sorted(covered), [(day, hour) for day in range(7) for hour in range(24)])

    def test_an_interval_becomes_a_clock_schedule_where_it_divides_the_hour_or_the_day(self):
        by_name = {e.name: e for e in build_schedules(with_cadence(enrich_minutes=7))}
        self.assertEqual(by_name['intel-news'].schedule.minute, set(range(0, 60, 5)))
        self.assertEqual(by_name['intel-news'].expires_s, 240)
        self.assertGreater(by_name['intel-backup'].expires_s, 2 * media.listen_to_videos.time_limit)
        self.assertEqual(by_name['intel-discover-themes'].schedule.hour, set(range(0, 24, 2)))
        self.assertEqual(by_name['intel-enrich'].schedule, timedelta(minutes=7))

    def test_the_times_of_the_reports(self):
        for kind, trading, tries, hours in (
                ('premarket', True, ['08:30', '09:00', '09:30'], {8, 9}), ('premarket', False, [], set()),
                ('close', True, [*EVENING, '22:45', '23:15'], {20, 22, 23}),
                ('close', False, ['22:00', '22:30', '23:00'], {22, 23})):
            with self.subTest(kind=kind, trading=trading):
                self.assertEqual(report_tries(kind, DEFAULTS.cadence, trading), tries)
                self.assertEqual(hours_of_report(kind, DEFAULTS.cadence, trading), hours)

    def test_the_last_evening_run_does_not_move_with_the_first(self):
        for first, expected in (('21:20', ['21:20', '21:50', '22:15']), ('21:45', ['21:45', '22:15']), ('23:00', ['22:15'])):
            self.assertEqual(evening_runs(with_cadence(after_close_time=first).cadence), expected)

    def test_the_evening_runs_and_the_mail_retries(self):
        self.assertEqual(self.times('intel-after-close', process.after_close), EVENING)
        self.assertEqual(self.times('intel-grade-calls', process.grade_calls), EVENING)
        self.assertEqual(self.times('intel-premarket-brief', process.premarket_brief), ['8:30', '9:00', '9:30'])
        self.assertEqual(self.times('intel-close-report', process.close_report), ['22:45', '23:15'])
        self.assertEqual(self.times('intel-day-summary', process.close_report, set(range(7))), ['22:00', '22:30', '23:00'])

    def test_a_utc_schedule_is_due_at_its_utc_hour_in_summer_and_winter(self):
        for month in (7, 12):
            at = datetime(2026, month, 14, 6, 0, 30, tzinfo=timezone.utc).astimezone(ZoneInfo('America/Toronto'))
            schedule = UtcCrontab(minute=0, hour=6, app=app, nowfun=lambda at=at: at)
            self.assertTrue(schedule.is_due(at - timedelta(days=1))[0])
            self.assertFalse(schedule.is_due(at - timedelta(seconds=30))[0])

    def test_every_entry_is_registered(self):
        class Sender(list):
            def add_periodic_task(self, schedule, sig, name, expires):
                self.append((name, sig.task, expires))
        sender = Sender()
        self.assertEqual(register_schedules(sender, DEFAULTS), len(build_schedules(DEFAULTS)))
        self.assertIn(('intel-news', 'intel.tasks.ingest.collect_news', 240), sender)


class WorkerTest(unittest.TestCase):
    def worker(self, queue):
        return re.search(rf'^.*celery --app=intel worker -Q {queue}[^&]*', ENTRY.read_text(), re.M).group(0)

    def test_every_task_has_a_queue_and_limits(self):
        self.assertEqual(len(intel_tasks()), len(TIME_LIMIT_MINUTES))
        for task in intel_tasks():
            self.assertTrue(queue_of(task).startswith('intel_'), task.name)
            self.assertLess(task.soft_time_limit, task.time_limit, task.name)

    def test_long_work_and_the_health_check_stay_out_of_the_process_queue(self):
        self.assertEqual([queue_of(t) for t in (media.listen_to_videos, media.back_up, process.check_health)],
                         ['intel_media', 'intel_media', 'intel_ingest'])
        self.assertIn('--concurrency=1 --prefetch-multiplier=1', self.worker('intel_media'))
        self.assertIn('--prefetch-multiplier=1', self.worker('intel_process'))
        broker_waits_ms = app.amqp.queues['intel_media'].queue_arguments['x-consumer-timeout']
        self.assertGreater(broker_waits_ms, media.listen_to_videos.time_limit * 1000)

    def test_a_worker_starts_without_heavy_libraries_and_only_beat_gets_schedules(self):
        code = ('import sys; sys.argv = ["celery", "--app=intel", "{}"]; from celery.app.utils import find_app; '
                'print(len(find_app("intel").conf.beat_schedule), sorted({{"fastembed", "onnxruntime", '
                '"qdrant_client", "twscrape", "feedparser", "yt_dlp", "faster_whisper", "trafilatura"}} '
                '& set(sys.modules)))')
        for role, schedules in (('worker', 0), ('beat', len(build_schedules(DEFAULTS)))):
            ran = subprocess.run([sys.executable, '-c', code.format(role)], capture_output=True, text=True, check=True,
                                 env={**os.environ, 'RUNTIME_ENV': 'PROD'})
            self.assertEqual(ran.stdout.strip().splitlines()[-1], f'{schedules} []')
        self.assertIs(find_app('intel'), app)

    def test_every_late_function_exists(self):
        source = ''.join(path.read_text() for path in Path(process.__file__).parent.glob('*.py'))
        paths = re.findall(r"late\('([\w.]+:\w+)'\)", source)
        self.assertGreater(len(paths), 15)
        for path in paths:
            module, name = path.split(':')
            self.assertTrue(callable(getattr(__import__(module, fromlist=[name]), name)), path)


class StageTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.leases = LocalLeases()

    def run_stage(self, name, fn, **kwargs):
        return run_stage(name, fn, db=self.db, **{'leases': self.leases, **kwargs})

    def test_a_round_is_recorded(self):
        failed = RoundResult()
        failed.fail('feed A down')
        failed.fail('feed B malformed')
        self.assertTrue(self.run_stage('news', lambda db, s: RoundResult(saved=3)).ok)
        self.assertFalse(self.run_stage('youtube', lambda db, s: failed).ok)
        self.assertIsNotNone(get(self.db, StageState, name='news').last_ok_at)
        state = get(self.db, StageState, name='youtube')
        self.assertEqual((state.last_ok_at, state.last_error), (None, 'feed A down; feed B malformed'))

    def test_a_round_that_raises_is_recorded_and_gives_its_lease_back(self):
        def slow(db, s):
            raise SoftTimeLimitExceeded()
        self.assertFalse(self.run_stage('enrich', slow).ok)
        self.assertIn('SoftTimeLimitExceeded', get(self.db, StageState, name='enrich').last_error)
        self.assertTrue(self.run_stage('enrich', lambda db, s: RoundResult()).ok)

    def test_an_overlapping_run_is_skipped(self):
        def outer(db, s):
            self.assertIsNone(self.run_stage('x', lambda *_: self.fail('ran twice')))
            return RoundResult()
        self.assertTrue(self.run_stage('x', outer).ok)

    def test_a_round_runs_without_a_lease_store(self):
        class Down:
            def acquire(self, name, ttl_s):
                raise ConnectionError('redis down')
        self.assertTrue(self.run_stage('x', lambda db, s: RoundResult(), leases=Down()).ok)

    def round(self, task, target, result):
        with patch('intel.tasks._stage.connect_db', return_value=self.db), patch(target, return_value=result):
            task()

    def test_new_items_are_enriched_at_once(self):
        for task, target, also in (
                (ingest.collect_news, 'intel.ingest.news.run_news_round', ingest.collect_pages),
                (ingest.collect_x, 'intel.ingest.x.run_x_round', ingest.collect_pages),
                (ingest.collect_pages, 'intel.ingest.pages.run_pages_round', None),
                (media.listen_to_videos, 'intel.ingest.listening.run_listening_round', media.summarize_videos)):
            for saved in (0, 1):
                with patch('intel.tasks._stage.Task.apply_async', autospec=True) as sent:
                    self.round(task, target, RoundResult(saved=saved))
                self.assertEqual([call.args[0].name for call in sent.call_args_list],
                                 [t.name for t in (process.enrich, also) if t and saved])

    def test_every_after_close_round_is_followed_by_the_close_report(self):
        for done in (RoundResult(saved=2), RoundResult(ok=False, errors=['a theme failed'])):
            with patch.object(process.close_report, 'apply_async') as report:
                self.round(process.after_close, 'intel.scoring.daily.run_after_close_round', done)
            report.assert_called_once()

    def test_new_items_are_annotated_in_time_for_the_hourly_mail(self):
        self.assertEqual([stage.__name__ for stage in process.ENRICH],
                         ['link_tickers', 'embed', 'cluster_stories', 'annotate', 'digest'])


class MailsTest(unittest.TestCase):
    def test_every_mail_waits_for_a_busy_model(self):
        for run, target in ((process.digest, 'intel.deliver.digest.run_digest_round'),
                            (process.run_premarket_brief, 'intel.deliver.brief_mail.run_brief'),
                            (process.run_close_report, 'intel.deliver.brief_mail.run_brief')):
            model = FakeLLM({'generate': {'brief': [{'output': {}}]}}, busy_first=2)
            with patch('intel.tasks._resources.llm_client', return_value=model), patch('intel.llm.patient.time', Clock()), \
                    patch('intel.tasks._resources.headlines'), patch(target) as told:
                run('db', DEFAULTS)
                client, = (arg for arg in told.call_args.args if hasattr(arg, 'generate') and not isinstance(arg, Mock))
                self.assertTrue(client.generate('brief', Answer, 'p', system='s').ok, target)

    def test_a_task_has_time_to_write_its_mail_after_the_wait(self):
        for stage in ('enrich', 'premarket_brief', 'close_report'):
            self.assertLess(PATIENCE_S, 60 * TIME_LIMIT_MINUTES[stage] / 2, stage)

    def test_the_annotation_leaves_the_worker_free_while_the_model_is_busy(self):
        model, clock = FakeLLM({'generate': {'annotate': [{'output': {}}]}}, busy_first=1), Clock()
        with patch('intel.tasks.process.llm_client', return_value=model), patch('intel.tasks.process.linker'), \
                patch('intel.llm.patient.time', clock), patch('intel.process.annotate.run_annotate_round') as told:
            process.annotate('db', DEFAULTS)
            got = told.call_args.args[1].generate('annotate', Answer, 'p', system='s')
        self.assertEqual((got.outcome, clock.passed), (Outcome.RATE_LIMITED, 0))


class StagesInOneTaskTest(unittest.TestCase):
    def run_with(self, *stages):
        with patch.object(process, 'ENRICH', stages):
            return process.run_enrich_round('db', DEFAULTS)

    def test_a_failing_stage_does_not_stop_the_later_ones(self):
        def noted(db, s):
            return RoundResult(saved=2, skipped=['note'])

        def boom(db, s):
            raise ConnectionError('qdrant down')
        got = self.run_with(boom, noted)
        self.assertEqual((got.ok, got.saved, got.errors, got.skipped),
                         (False, 2, ['boom: ConnectionError: qdrant down'], ['noted: note']))

    def test_the_time_limit_stops_the_task(self):
        def slow(db, s):
            raise SoftTimeLimitExceeded()
        with self.assertRaises(SoftTimeLimitExceeded):
            self.run_with(slow, lambda *_: self.fail('ran after the time limit'))

    def test_a_late_function_is_called_with_its_arguments(self):
        self.assertEqual(late('os.path:join')('a', 'b'), 'a/b')


class LeaseTest(unittest.TestCase):
    def test_a_local_lease_excludes_until_released_or_expired(self):
        now = [100.0]
        leases = LocalLeases(clock=lambda: now[0])
        self.assertIsNotNone(leases.acquire('x', 60))
        self.assertIsNotNone(leases.acquire('news', 60))
        leases.release('x', 'not-my-token')
        self.assertIsNone(leases.acquire('x', 60))
        now[0] += 61
        self.assertIsNotNone(leases.acquire('x', 60))

    def test_a_redis_lease_expires_and_is_released_only_by_its_owner(self):
        class Redis(dict):
            def set(self, key, value, nx, ex):
                if key in self:
                    return None
                self[key] = (value, ex)
                return True

            def eval(self, script, numkeys, key, token):
                if self[key][0] == token:
                    del self[key]
        redis = Redis()
        leases = RedisLeases('redis://unused', client=redis)
        token = leases.acquire('x', 900)
        self.assertEqual(redis, {'intel:lease:x': (token, 900)})
        self.assertIsNone(leases.acquire('x', 900))
        leases.release('x', 'stale-token')
        self.assertIsNone(leases.acquire('x', 900))
        leases.release('x', token)
        self.assertIsNotNone(leases.acquire('x', 900))


if __name__ == '__main__':
    unittest.main()
