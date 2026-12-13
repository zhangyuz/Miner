"""Celery wiring of the miner-intel container (no broker, no production Mongo)."""
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from celery.app.utils import find_app
from minerworkers import app

from intel.config import DEFAULTS
from intel.store.collections import SPECS
from intel.tasks import build_schedules

from _intel_testdb import IntelDbTestCase


class RecordingSender:
    def __init__(self):
        self.names = []

    def add_periodic_task(self, schedule, sig, name, expires):
        self.names.append(name)


BEAT_ARGV = ['celery', '--app=intel', 'beat', '--loglevel', 'INFO']
WORKER_ARGV = ['celery', '--app=intel', 'worker', '-Q', 'intel_ingest', '--concurrency=2']


class RuntimeTest(unittest.TestCase):
    def test_worker_configure_does_not_touch_mongo(self):
        """Only beat needs schedules; workers must not read Mongo while configuring (before fork)."""
        from intel import runtime
        sender = RecordingSender()
        with patch.dict(os.environ, {'RUNTIME_ENV': 'PROD'}), patch.object(sys, 'argv', WORKER_ARGV), \
                patch.object(runtime, 'stage_db', side_effect=AssertionError('Mongo touched')) as db:
            runtime.setup_periodic_tasks(sender)
        db.assert_not_called()
        self.assertEqual(sender.names, [])

    def test_worker_process_configures_without_schedules_or_mongo(self):
        code = ('import sys; sys.argv = ["celery", "--app=intel", "worker", "-Q", "intel_process"]; '
                'import intel.runtime as r; '
                'r.stage_db = lambda: (_ for _ in ()).throw(AssertionError("Mongo touched")); '
                'from celery.app.utils import find_app; print(len(find_app("intel").conf.beat_schedule))')
        env = {**os.environ, 'RUNTIME_ENV': 'PROD'}
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                             env=env, check=True).stdout
        self.assertEqual(out.strip().splitlines()[-1], '0')

    def test_celery_finds_app_from_package(self):
        """`celery --app=intel worker|beat` resolves to the shared minerworkers app."""
        self.assertIs(find_app('intel'), app)
        self.assertIn('intel.tasks.ingest.collect_x', app.tasks)

    def test_importing_intel_does_not_load_runtime(self):
        """Other services may import intel.contracts without registering intel schedules."""
        code = ('import sys, intel, intel.contracts, intel.store, intel.config, intel.health; '
                'print(sorted(m for m in sys.modules if m in ("intel.runtime", "intel.tasks")))')
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                             env=os.environ, check=True).stdout
        self.assertEqual(out.strip().splitlines()[-1], '[]')

    def test_beat_gets_intel_schedules_when_the_app_configures(self):
        """The signal is connected before the shared app is configured, as `celery --app=intel` does."""
        code = ('import sys; sys.argv = ["celery", "--app=intel", "beat"]; '
                'from celery.app.utils import find_app; import intel.runtime as r; '
                'from intel.config import DEFAULTS; r.beat_settings = lambda: DEFAULTS; '
                'a = find_app("intel"); print(sorted(a.conf.beat_schedule))')
        env = {**os.environ, 'RUNTIME_ENV': 'PROD'}
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                             env=env, check=True).stdout
        last_line = out.strip().splitlines()[-1]     # logs also go to stdout
        self.assertEqual(last_line, str(sorted(e.name for e in build_schedules(DEFAULTS))))

    def test_setup_periodic_tasks_only_in_prod(self):
        from intel import runtime
        sender = RecordingSender()
        with patch.dict(os.environ, {'RUNTIME_ENV': 'DEV'}):
            runtime.setup_periodic_tasks(sender)
        self.assertEqual(sender.names, [])
        with patch.dict(os.environ, {'RUNTIME_ENV': 'PROD'}), patch.object(sys, 'argv', BEAT_ARGV), \
                patch.object(runtime, 'beat_settings', return_value=DEFAULTS):
            runtime.setup_periodic_tasks(sender)
        self.assertEqual(sender.names, [e.name for e in build_schedules(DEFAULTS)])

    def test_unschedulable_settings_fall_back_to_default_schedules(self):
        """A valid-looking but unschedulable override must not leave beat with no intel schedules."""
        from intel import runtime
        bad = DEFAULTS.model_copy(update={'cadence': DEFAULTS.cadence.model_copy(
            update={'x_peak_start_hour': 20, 'x_peak_end_hour': 4})})   # bypasses validation
        sender = RecordingSender()
        with patch.dict(os.environ, {'RUNTIME_ENV': 'PROD'}), patch.object(sys, 'argv', BEAT_ARGV), \
                patch.object(runtime, 'beat_settings', return_value=bad), \
                self.assertLogs('Intel.runtime', level='ERROR'):
            runtime.setup_periodic_tasks(sender)
        self.assertEqual(sender.names, [e.name for e in build_schedules(DEFAULTS)])

    def test_beat_settings_fall_back_to_defaults(self):
        from intel import runtime
        with patch.object(runtime, 'stage_db', side_effect=ConnectionError('mongo down')):
            self.assertIs(runtime.beat_settings(), DEFAULTS)


class WorkerReadyTest(IntelDbTestCase):
    def test_worker_ready_ensures_indexes(self):
        from intel import runtime
        self._client.drop_database(self._name)
        with patch.object(runtime, 'make_db_connection') as connect, \
                patch.object(runtime, 'intel_db', return_value=self.db):
            runtime.on_worker_ready()
        connect.assert_called_once_with()
        for spec in SPECS.values():
            self.assertIn(spec.key_index_name, self.db[spec.name].index_information())


if __name__ == '__main__':
    unittest.main()
