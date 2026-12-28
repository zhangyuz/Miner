"""Schedule table, queue routing and the stage runner behind every intel task."""
import os
import re
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import call, patch

from celery.schedules import crontab
from minerworkers import app

from intel.config import DEFAULTS
from intel.config.defaults import STAGE_TIME_LIMIT_MINUTES, IntelSettings
from intel.contracts import Alert, RoundResult, StageState
from intel.store import find, get
from intel.tasks import UtcCrontab, build_schedules, ingest, media, process, register_schedules
from intel.tasks._stage import NotWired, run_stage

from _intel_testdb import IntelDbTestCase


def with_cadence(**changes):
    return DEFAULTS.model_copy(update={'cadence': DEFAULTS.cadence.model_copy(update=changes)})


def queue_of(task_name):
    return app.amqp.router.route({}, task_name)['queue'].name


class ScheduleTest(unittest.TestCase):
    def x_entries(self, settings=DEFAULTS):
        return [e for e in build_schedules(settings) if e.name.startswith('intel-x-')]

    def assert_one_x_schedule_per_hour(self, settings):
        entries = self.x_entries(settings)
        for e in entries:
            self.assertIsInstance(e.schedule, crontab, e.name)
            self.assertIs(e.task, ingest.collect_x)
        for dow in range(7):                      # celery crontab: 0 = Sunday
            for hour in range(24):
                hits = [e.name for e in entries
                        if dow in e.schedule.day_of_week and hour in e.schedule.hour]
                self.assertEqual(len(hits), 1, f'dow={dow} hour={hour}: {hits}')

    def test_every_et_hour_has_exactly_one_x_schedule(self):
        self.assert_one_x_schedule_per_hour(DEFAULTS)
        self.assert_one_x_schedule_per_hour(with_cadence(x_peak_start_hour=6, x_peak_end_hour=18))
        self.assert_one_x_schedule_per_hour(with_cadence(x_peak_start_hour=0, x_peak_end_hour=24))

    def test_peak_is_every_three_minutes_4_to_19_weekdays(self):
        peak = {e.name: e for e in self.x_entries()}['intel-x-peak']
        self.assertEqual(peak.schedule.minute, set(range(0, 60, 3)))
        self.assertEqual(peak.schedule.hour, set(range(4, 20)))
        self.assertEqual(peak.schedule.day_of_week, {1, 2, 3, 4, 5})
        self.assertEqual(peak.expires_s, 144)
        for e in self.x_entries():
            if e.name != 'intel-x-peak':
                self.assertEqual(e.schedule.minute, set(range(0, 60, 10)), e.name)

    def test_peak_start_not_before_end_rejected(self):
        with self.assertRaises(ValueError):
            build_schedules(with_cadence(x_peak_start_hour=20, x_peak_end_hour=20))
        with self.assertRaises(ValueError):
            build_schedules(with_cadence(x_peak_minutes=61))

    def test_interval_schedule_kinds(self):
        by_name = {e.name: e for e in build_schedules(with_cadence(annotate_minutes=7))}
        self.assertEqual(by_name['intel-news'].schedule.minute, set(range(0, 60, 5)))
        discover = by_name['intel-discover-themes'].schedule
        self.assertEqual((discover.minute, discover.hour), ({0}, set(range(0, 24, 2))))
        self.assertEqual(by_name['intel-annotate'].schedule, timedelta(minutes=7))
        self.assertEqual(by_name['intel-health'].schedule.minute, set(range(0, 60, 10)))

    def test_time_of_day_rows_on_weekdays(self):
        by_name = {e.name: e for e in build_schedules(DEFAULTS)}
        brief = by_name['intel-premarket-brief']
        self.assertEqual((brief.schedule.hour, brief.schedule.minute, brief.schedule.day_of_week),
                         ({8}, {30}, {1, 2, 3, 4, 5}))
        self.assertEqual(brief.expires_s, DEFAULTS.runtime.daily_expires_minutes * 60)

    def test_after_close_and_grading_rerun_through_the_evening(self):
        entries = build_schedules(DEFAULTS)
        expected = [(17 + (15 + 30 * n) // 60, (15 + 30 * n) % 60) for n in range(11)]
        for name, task in (('intel-after-close', process.after_close), ('intel-grade-calls', process.grade_calls)):
            with self.subTest(name=name):
                runs = [e for e in entries if e.name == name or e.name.startswith(f'{name}-retry')]
                self.assertTrue(all(e.task is task for e in runs))
                got = [(h, m) for e in runs for h in e.schedule.hour for m in e.schedule.minute]
                self.assertEqual(got, expected)
                self.assertTrue(all(e.schedule.day_of_week == {1, 2, 3, 4, 5} for e in runs))
                self.assertTrue(all(e.expires_s == int(30 * 60 * DEFAULTS.runtime.expires_fraction) for e in runs))
        for stage in ('after_close', 'grade_calls'):
            self.assertLessEqual(STAGE_TIME_LIMIT_MINUTES[stage], DEFAULTS.after_close.retry_minutes)

    def test_evening_names_and_a_single_run_window(self):
        names = [e.name for e in build_schedules(DEFAULTS) if e.name.startswith('intel-after-close')]
        self.assertEqual(names, ['intel-after-close', *(f'intel-after-close-retry{n}' for n in range(1, 11))])
        settings = IntelSettings.model_validate({'after_close': {'final_time': '17:15', 'last_run_time': '17:15'}})
        runs = [e for e in build_schedules(settings) if e.name.startswith('intel-after-close')]
        self.assertEqual([(e.name, e.schedule.hour, e.schedule.minute) for e in runs],
                         [('intel-after-close', {17}, {15})])

    def test_gdelt_daily_at_six_utc_every_day(self):
        gdelt = {e.name: e for e in build_schedules(DEFAULTS)}['intel-gdelt']
        self.assertIs(gdelt.task, ingest.collect_gdelt)
        s = gdelt.schedule
        self.assertIsInstance(s, UtcCrontab)
        self.assertEqual((s.hour, s.minute, s.day_of_week), ({6}, {0}, set(range(7))))
        self.assertEqual(gdelt.expires_s, DEFAULTS.runtime.daily_expires_minutes * 60)
        # due at 06:00 UTC in winter (01:00 Toronto) and in summer (02:00 Toronto): no DST drift.
        # Beat passes Toronto-aware times; CeleryVersionsTest repeats this under uv.lock's celery.
        et = ZoneInfo('America/Toronto')
        for utc in (datetime(2026, 12, 14, 6, 0, 30, tzinfo=timezone.utc),
                    datetime(2026, 7, 14, 6, 0, 30, tzinfo=timezone.utc)):
            now = utc.astimezone(et)
            sched = UtcCrontab(minute=0, hour=6, app=app, nowfun=lambda now=now: now)
            due, _ = sched.is_due(now - timedelta(days=1))
            self.assertTrue(due, now)
            due, _ = sched.is_due(now - timedelta(seconds=30))     # ran at 06:00 today
            self.assertFalse(due, now)
            self.assertEqual(sched.remaining_estimate(now - timedelta(hours=1)),
                             timedelta(seconds=-30))

    def test_gdelt_time_from_settings(self):
        settings = DEFAULTS.model_copy(update={
            'runtime': DEFAULTS.runtime.model_copy(update={'gdelt_time_utc': '05:45'})})
        s = {e.name: e for e in build_schedules(settings)}['intel-gdelt'].schedule
        self.assertEqual((s.hour, s.minute), ({5}, {45}))

    def test_enrich_backstop_schedule(self):
        enrich = {e.name: e for e in build_schedules(DEFAULTS)}['intel-enrich']
        self.assertIs(enrich.task, process.enrich)
        self.assertEqual(enrich.schedule.minute, set(range(0, 60, 15)))

    def test_schedule_names_unique_and_expiry_positive(self):
        entries = build_schedules(DEFAULTS)
        self.assertEqual(len({e.name for e in entries}), len(entries))
        self.assertTrue(all(e.expires_s > 0 for e in entries))

    def test_register_schedules_adds_every_entry(self):
        calls = []

        class Sender:
            def add_periodic_task(self, schedule, sig, name, expires):
                calls.append((name, sig.task, expires))

        n = register_schedules(Sender(), DEFAULTS)
        self.assertEqual(n, len(build_schedules(DEFAULTS)))
        self.assertIn(('intel-news', 'intel.tasks.ingest.collect_news', 240), calls)


REPO = Path(__file__).resolve().parents[2]


def locked_celery_version() -> str:
    lock = (REPO / 'uv.lock').read_text()
    return re.search(r'name = "celery"\nversion = "([^"]+)"', lock).group(1)


def cached_celery(version: str) -> Path | None:
    """A celery ``version`` unpacked in the local uv cache (production pins it; conda may differ)."""
    for info in sorted(Path.home().glob(f'.cache/uv/archive-v0/*/celery-{version}.dist-info')):
        if (info.parent / 'celery' / 'schedules.py').exists():
            return info.parent
    return None


class CeleryVersionsTest(unittest.TestCase):
    """Due times as beat computes them (Toronto-aware now and last_run_at), under the installed
    celery and under the version uv.lock pins for the container (their crontab code differs)."""

    def run_check(self, celery_dir: Path | None):
        paths = [str(celery_dir)] if celery_dir else []
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(
            paths + [os.environ.get('PYTHONPATH', '')]))
        out = subprocess.run([sys.executable, str(Path(__file__).with_name('_schedule_due_check.py'))],
                             capture_output=True, text=True, env=env, check=False)
        self.assertEqual(out.returncode, 0, out.stderr[-3000:])
        return out.stdout.split()[-1]

    def test_installed_celery(self):
        self.run_check(None)

    def test_locked_celery(self):
        version = locked_celery_version()
        celery_dir = cached_celery(version)
        if celery_dir is None:
            self.skipTest(f'celery {version} (uv.lock) not in the uv cache; run `uv sync` once')
        self.assertEqual(self.run_check(celery_dir), version)


class RoutingTest(unittest.TestCase):
    def test_every_registered_intel_task_routes_to_an_intel_queue(self):
        names = [n for n in app.tasks if n.startswith('intel.')]
        self.assertGreaterEqual(len(names), 14)
        for name in names:
            self.assertTrue(queue_of(name).startswith('intel_'), name)

    def test_intel_tasks_store_no_results(self):
        """Nobody reads intel task results; storing them only fills the Redis backend."""
        names = [n for n in app.tasks if n.startswith('intel.')]
        self.assertTrue(names)
        for name in names:
            self.assertTrue(app.tasks[name].ignore_result, name)

    def test_ingest_tasks_on_ingest_queue_others_on_process(self):
        for task in (ingest.collect_x, ingest.collect_news, ingest.collect_youtube,
                     ingest.collect_gdelt):
            self.assertEqual(queue_of(task.name), 'intel_ingest')
        for task in (process.enrich, process.annotate, process.after_close):
            self.assertEqual(queue_of(task.name), 'intel_process')

    def test_long_video_work_has_a_worker_of_its_own(self):
        """A summary takes minutes: neither the collectors nor breaking news may wait behind it."""
        for task in (media.summarize_videos, media.listen_to_videos):
            self.assertEqual(queue_of(task.name), 'intel_media')
        entry = (REPO / 'Deploy' / 'intel' / 'docker_entry.sh').read_text()
        worker = re.search(r'^.*celery --app=intel worker -Q intel_media[^&]*', entry, re.M).group(0)
        self.assertIn('--concurrency=1 --prefetch-multiplier=1', worker)

    def test_the_speech_models_memory_and_cpu_do_not_stay_in_the_way(self):
        entry = (REPO / 'Deploy' / 'intel' / 'docker_entry.sh').read_text()
        worker = re.search(r'^.*celery --app=intel worker -Q intel_media[^&]*', entry, re.M).group(0)
        self.assertIn('--max-tasks-per-child=1', worker)
        self.assertTrue(worker.startswith('nice -n 10 '), worker)

    def test_summaries_come_before_the_next_long_recognition(self):
        names = [e.name for e in build_schedules(DEFAULTS)]
        self.assertLess(names.index('intel-video-summaries'), names.index('intel-video-speech'))

    def test_health_check_runs_outside_the_queue_it_watches(self):
        """A wedged or backlogged intel_process worker must not hold up the check that reports it."""
        self.assertEqual(queue_of(process.check_health.name), 'intel_ingest')

    def test_process_worker_reserves_one_task_at_a_time(self):
        """Prefetch 1: no run is reserved by the worker behind a long round; each is taken
        from the queue when the single slot frees (and dropped there if it has expired)."""
        entry = (REPO / 'Deploy' / 'intel' / 'docker_entry.sh').read_text()
        worker = re.search(r'celery --app=intel worker -Q intel_process[^&]*', entry).group(0)
        self.assertIn('--prefetch-multiplier=1', worker)

    def test_ingest_worker_consumes_the_health_queue(self):
        entry = (REPO / 'Deploy' / 'intel' / 'docker_entry.sh').read_text()
        self.assertRegex(entry, r'worker -Q intel_ingest\b')


class TimeLimitTest(unittest.TestCase):
    """Every intel task has a soft and a hard Celery time limit: nothing may hang forever."""

    def intel_tasks(self):
        names = [n for n in app.tasks if n.startswith('intel.')]
        self.assertGreaterEqual(len(names), 14)
        return [app.tasks[n] for n in names]

    def test_every_intel_task_has_soft_below_hard_limit(self):
        for task in self.intel_tasks():
            self.assertIsNotNone(task.time_limit, task.name)
            self.assertIsNotNone(task.soft_time_limit, task.name)
            self.assertLess(task.soft_time_limit, task.time_limit, task.name)

    def test_health_is_short_annotate_and_discovery_generous(self):
        self.assertLessEqual(process.check_health.time_limit, 5 * 60)
        for task in (process.annotate, process.discover_themes):
            self.assertGreaterEqual(task.soft_time_limit, 20 * 60, task.name)


class SoftTimeLimitTest(IntelDbTestCase):
    """A soft time limit ends the whole round: recorded as a failure, lease released."""

    def test_soft_limit_in_a_chain_stage_stops_the_chain_and_is_recorded(self):
        from celery.exceptions import SoftTimeLimitExceeded
        from intel.tasks._lease import LocalLeases
        ran = []

        def slow(db, s):
            raise SoftTimeLimitExceeded()

        def later(db, s):
            ran.append('later')
            return RoundResult()

        leases = LocalLeases()
        with patch.object(process, 'ENRICH_STAGES', [('slow', slow), ('later', later)]):
            result = run_stage('enrich', process.run_enrich_round, db=self.db, settings=DEFAULTS,
                               leases=leases)
        self.assertFalse(result.ok)
        self.assertEqual(ran, [])
        self.assertIn('SoftTimeLimitExceeded', get(self.db, StageState, name='enrich').last_error)
        self.assertIsNotNone(leases.acquire('enrich', 60))


class StageRunnerTest(IntelDbTestCase):
    def run_stage(self, name, fn):
        return run_stage(name, fn, db=self.db, settings=DEFAULTS)

    def test_run_stage_records_ok_and_error(self):
        self.run_stage('news', lambda db, s: RoundResult(saved=3))
        self.assertIsNotNone(get(self.db, StageState, name='news').last_ok_at)
        failed = RoundResult()
        failed.fail('feed A down')
        failed.fail('feed B malformed')
        self.run_stage('youtube', lambda db, s: failed)
        state = get(self.db, StageState, name='youtube')
        self.assertIsNone(state.last_ok_at)
        self.assertEqual(state.last_error, 'feed A down; feed B malformed')

    def test_run_stage_exception_records_error(self):
        def boom(db, s):
            raise ConnectionError('network unreachable')
        result = self.run_stage('x', boom)
        self.assertFalse(result.ok)
        self.assertIn('network unreachable', get(self.db, StageState, name='x').last_error)

    def test_gdelt_lease_outlives_a_slow_daily_run(self):
        """GDELT spaces requests 30 s+ apart: its lease must not expire mid-run (WP5.1)."""
        ttls = {}

        class Leases:
            def acquire(self, name, ttl_s):
                ttls[name] = ttl_s
                return 'token'

            def release(self, name, token):
                pass

        for name in ('gdelt', 'news'):
            run_stage(name, lambda db, s: RoundResult(), db=self.db, settings=DEFAULTS,
                      leases=Leases())
        self.assertEqual(ttls, {'gdelt': 90 * 60, 'news': ingest.collect_news.time_limit})

    def test_unwired_stage_is_silent(self):
        def unwired(db, s):
            raise NotWired('WP4.2')
        self.assertIsNone(self.run_stage('discover_themes', unwired))
        self.assertIsNone(get(self.db, StageState, name='discover_themes'))

    def test_health_task_alerts_stale_stage(self):
        from intel.health import record_ok
        from intel.contracts import utcnow
        record_ok(self.db, 'news', now=utcnow() - timedelta(hours=2))
        with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                patch('intel.tasks.process.mail_receivers', return_value=[]):
            process.check_health()
        self.assertEqual(len(find(self.db, Alert, {'ref_id': 'news:down'})), 1)
        self.assertIsNotNone(get(self.db, StageState, name='health').last_ok_at)

    def lose_the_x_query_table(self):
        from intel.contracts import utcnow
        from intel.ingest import x_query
        for days_ago in (DEFAULTS.x.query_check_days, 0):
            x_query.record_check(self.db, None, utcnow() - timedelta(days=days_ago))

    def test_health_task_mails_a_lost_x_query_table(self):
        self.lose_the_x_query_table()
        with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                patch('intel.tasks.process.mail_receivers', return_value=[]):
            process.check_health()
        self.assertEqual(len(find(self.db, Alert, {'ref_id': 'x:query'})), 1)

    def test_the_whole_health_round_tries_a_dead_mail_server_once(self):
        from intel.contracts import utcnow
        from intel.health import note_skipped, record_ok
        long_ago = utcnow() - timedelta(hours=2)
        record_ok(self.db, 'news', now=long_ago)
        self.lose_the_x_query_table()
        self.store_bad_override()
        note_skipped(self.db, DEFAULTS, 'x', ['told once'], long_ago, send=lambda *_: False, receivers=['me@x.com'])

        def health(answer):
            with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                    patch('intel.tasks.process.mail_receivers', return_value=['me@x.com']), \
                    patch('intel.tasks.process.send_plain_email', return_value=answer) as mail:
                self.assertTrue(process.check_health())
            return [call.args[0] for call in mail.call_args_list]
        self.assertEqual(health(False), ['Intel: news down'])
        self.assertEqual(health(True), ['Intel: news down', 'Intel: invalid intel settings override',
                                        'Intel: the X query id table cannot be read', 'Intel: x skipped'])

    def store_bad_override(self, overrides=None):
        self.db['intel_setting'].replace_one(
            {'_id': 'global'},
            {'_id': 'global', 'overrides': overrides or {'cadence': {'renamed_field': 1}}},
            upsert=True)

    def test_invalid_stored_override_runs_every_stage_on_defaults(self):
        """A field a later release renamed must not stop every stage silently (probe_health)."""
        self.store_bad_override()
        seen = []
        with self.assertLogs('Intel.tasks', level='ERROR'):
            result = run_stage('news', lambda db, s: seen.append(s) or RoundResult(saved=1),
                               db=self.db)
        self.assertTrue(result.ok)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].cadence, DEFAULTS.cadence)
        self.assertIsNotNone(get(self.db, StageState, name='news').last_ok_at)

    def test_health_mails_an_invalid_override_once_per_override(self):
        from intel.contracts import Alert
        from intel.store import find
        self.store_bad_override()

        def check():
            with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                    patch('intel.tasks.process.mail_receivers', return_value=[]), \
                    self.assertLogs('Intel', level='WARNING') as logs:
                self.assertTrue(process.check_health())
            return '\n'.join(logs.output)

        def announced():
            return find(self.db, Alert, {'ref_id': 'settings:invalid'})

        first = check()
        self.assertIn('Intel: invalid intel settings override', first)
        self.assertIn('renamed_field', first)
        self.assertNotIn('Intel: invalid intel settings override', check())
        self.assertEqual([a.status for a in announced()], ['sent'])
        self.assertIsNotNone(get(self.db, StageState, name='health').last_ok_at)
        self.store_bad_override({'news': {'no_such_field': 2}})
        check()
        self.assertEqual(len(announced()), 2)
        self.store_bad_override({'news': {'no_such_field': 2, 'nor_this': 3}})
        check()
        self.store_bad_override({'news': {'nor_this': 3, 'no_such_field': 2}})
        check()
        self.assertEqual(len(announced()), 3)

    def test_ingest_saved_items_chain_enrich(self):
        with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                patch.object(ingest, 'run_news_round', return_value=RoundResult(saved=2)), \
                patch.object(process.enrich, 'apply_async') as enrich:
            self.assertTrue(ingest.collect_news())
        enrich.assert_called_once_with(expires=DEFAULTS.runtime.chain_expires_minutes * 60)

    def test_new_videos_are_summarized_right_away(self):
        for saved, chained in ((1, 1), (0, 0)):
            with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                    patch.object(ingest, 'run_youtube_round', return_value=RoundResult(saved=saved)), \
                    patch.object(process.enrich, 'apply_async') as enrich, \
                    patch.object(media.summarize_videos, 'apply_async') as summarize:
                ingest.collect_youtube()
            self.assertEqual(enrich.call_args_list, summarize.call_args_list)
            self.assertEqual(summarize.call_args_list, [call(expires=600)] * chained)

    def test_a_video_that_was_listened_to_is_enriched_and_summarized_right_away(self):
        with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                patch.object(media, 'run_video_speech', return_value=RoundResult(saved=1)), \
                patch.object(process.enrich, 'apply_async') as enrich, \
                patch.object(media.summarize_videos, 'apply_async') as summarize:
            self.assertTrue(media.listen_to_videos())
        enrich.assert_called_once_with(expires=600)
        summarize.assert_called_once_with(expires=600)

    def test_the_speech_task_runs_its_stage(self):
        with patch('intel.tasks._stage.stage_db', return_value=self.db):
            self.assertTrue(media.listen_to_videos())
        self.assertIsNotNone(get(self.db, StageState, name='video_speech').last_ok_at)

    def test_the_summary_task_runs_its_stage(self):
        with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                patch.dict(os.environ, {'ANTHROPIC_API_KEY': ''}):
            self.assertTrue(media.summarize_videos())
        self.assertIsNotNone(get(self.db, StageState, name='video_summaries').last_ok_at)

    def test_every_after_close_round_is_followed_by_the_close_report(self):
        for done in (RoundResult(saved=2), RoundResult(ok=False, errors=['a theme failed'])):
            with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                    patch.object(process, 'run_after_close_round', return_value=done), \
                    patch.object(process.close_report, 'apply_async') as close_report:
                process.after_close()
            close_report.assert_called_once_with(expires=DEFAULTS.runtime.chain_expires_minutes * 60)

    def test_ingest_without_new_items_does_not_chain(self):
        with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                patch.object(ingest, 'run_x_round', return_value=RoundResult(saved=0)), \
                patch.object(process.enrich, 'apply_async') as enrich:
            ingest.collect_x()
        enrich.assert_not_called()

    def test_enrich_backlog_triggers_annotate(self):
        backlog = DEFAULTS.cadence.annotate_backlog
        for count, expected in ((backlog - 1, 0), (backlog, 1)):
            with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                    patch.object(process, 'run_enrich_round', return_value=RoundResult(saved=1)), \
                    patch.object(process, 'count_annotation_backlog', return_value=count), \
                    patch.object(process.annotate, 'apply_async') as annotate:
                process.enrich()
            self.assertEqual(annotate.call_count, expected, count)

    def test_unwired_backlog_count_does_not_break_enrich(self):
        with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                patch.object(process, 'run_enrich_round', return_value=RoundResult(saved=1)), \
                patch.object(process.annotate, 'apply_async') as annotate:
            self.assertTrue(process.enrich())
        annotate.assert_not_called()
        self.assertIsNotNone(get(self.db, StageState, name='enrich').last_ok_at)


if __name__ == '__main__':
    unittest.main()
