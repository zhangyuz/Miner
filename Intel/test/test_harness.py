"""The shared test-Mongo harness must not let a busy or missing server pass silently."""
import os
import unittest
from unittest import mock

import _intel_testdb
from _intel_testdb import IntelDbTestCase

UNREACHABLE = 'mongodb://127.0.0.1:1'


class _Probe(IntelDbTestCase):
    def test_noop(self):
        pass


class HarnessTest(unittest.TestCase):
    def setUp(self):
        # The unreachable server answers nothing; don't wait the full production timeout.
        patcher = mock.patch.object(_intel_testdb, 'PING_TIMEOUT_MS', 300)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_unreachable_mongo_skips_by_default(self):
        with mock.patch.dict(os.environ, {'INTEL_TEST_MONGO_URI': UNREACHABLE}):
            os.environ.pop('INTEL_TEST_REQUIRE_MONGO', None)
            with self.assertRaises(unittest.SkipTest):
                _Probe.setUpClass()

    def test_unreachable_mongo_fails_when_required(self):
        env = {'INTEL_TEST_MONGO_URI': UNREACHABLE, 'INTEL_TEST_REQUIRE_MONGO': '1'}
        with mock.patch.dict(os.environ, env):
            with self.assertRaisesRegex(RuntimeError, 'not reachable'):
                _Probe.setUpClass()


class PingTimeoutTest(unittest.TestCase):
    def test_ping_waits_long_enough_for_a_loaded_server(self):
        self.assertGreaterEqual(_intel_testdb.PING_TIMEOUT_MS, 10_000)


if __name__ == '__main__':
    unittest.main()
