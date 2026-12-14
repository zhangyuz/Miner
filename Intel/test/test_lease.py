"""A stage never overlaps itself: the second run is skipped and records nothing."""
from unittest import TestCase
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.contracts import RoundResult, StageState
from intel.store import get
from intel.tasks import ingest, process
from intel.tasks._lease import LocalLeases, RedisLeases
from intel.tasks._stage import run_stage

from _intel_testdb import IntelDbTestCase


class FakeRedis:
    """SET NX EX and the compare-and-delete script, as Redis does them."""
    def __init__(self):
        self.data = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.data:
            return None
        self.data[key] = (value, ex)
        return True

    def eval(self, script, numkeys, key, token):
        if self.data.get(key, (None,))[0] == token:
            del self.data[key]
            return 1
        return 0


class LeaseTest(TestCase):
    def test_local_lease_excludes_until_released_or_expired(self):
        now = [100.0]
        leases = LocalLeases(clock=lambda: now[0])
        token = leases.acquire('x', 60)
        self.assertIsNotNone(token)
        self.assertIsNone(leases.acquire('x', 60))
        self.assertIsNotNone(leases.acquire('news', 60))     # other stages unaffected
        leases.release('x', 'not-my-token')
        self.assertIsNone(leases.acquire('x', 60))
        now[0] += 61
        self.assertIsNotNone(leases.acquire('x', 60))       # a killed holder's lease expires

    def test_redis_lease_uses_set_nx_with_ttl_and_owner_release(self):
        fake = FakeRedis()
        leases = RedisLeases('redis://unused', client=fake)
        token = leases.acquire('x', 900)
        self.assertEqual(fake.data['intel:lease:x'], (token, 900))
        self.assertIsNone(leases.acquire('x', 900))
        leases.release('x', 'stale-token')                  # an expired holder cannot free a new lease
        self.assertIn('intel:lease:x', fake.data)
        leases.release('x', token)
        self.assertNotIn('intel:lease:x', fake.data)


class StageLeaseTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.leases = LocalLeases()

    def stage(self, name, fn, leases=None):
        return run_stage(name, fn, db=self.db, settings=DEFAULTS, leases=leases or self.leases)

    def test_overlapping_run_is_skipped_and_records_nothing(self):
        inner_calls = []

        def inner(db, s):
            inner_calls.append(1)
            return RoundResult()

        def outer(db, s):
            self.assertIsNone(self.stage('x', inner))
            self.assertIsNone(get(self.db, StageState, name='x'))
            return RoundResult(saved=1)

        self.assertTrue(self.stage('x', outer).ok)
        self.assertEqual(inner_calls, [])
        self.assertIsNotNone(get(self.db, StageState, name='x').last_ok_at)
        self.assertTrue(self.stage('x', inner).ok)          # released afterwards

    def test_lease_released_after_a_failed_round(self):
        def boom(db, s):
            raise RuntimeError('boom')
        self.assertFalse(self.stage('news', boom).ok)
        self.assertTrue(self.stage('news', lambda db, s: RoundResult()).ok)

    def test_lease_expires_with_the_tasks_hard_time_limit(self):
        """A task killed at its hard limit (or by a restart) leaves a lease that ends no later
        than the task could have run, and never ends while the task can still run."""
        for task, stage in ((ingest.collect_youtube, 'youtube'), (process.discover_themes,
                                                                  'discover_themes'),
                            (process.check_health, 'health')):
            with patch.object(self.leases, 'acquire', wraps=self.leases.acquire) as acquire:
                self.stage(stage, lambda db, s: RoundResult())
            acquire.assert_called_once_with(stage, task.time_limit)

    def test_lease_store_down_runs_anyway(self):
        class Down:
            def acquire(self, name, ttl_s):
                raise ConnectionError('redis down')

            def release(self, name, token):
                raise AssertionError('nothing to release')

        self.assertTrue(self.stage('x', lambda db, s: RoundResult(), leases=Down()).ok)
