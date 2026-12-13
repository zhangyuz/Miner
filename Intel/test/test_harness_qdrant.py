"""The shared test-Qdrant harness must not let a busy or missing server pass silently."""
import os
import unittest
from unittest import mock

import _intel_testqdrant
from _intel_testqdrant import IntelQdrantTestCase


class _Probe(IntelQdrantTestCase):
    def test_noop(self):
        pass


class QdrantHarnessTest(unittest.TestCase):

    def setUp(self):
        # nothing listens on 127.0.0.1:6343 in these tests: availability is patched off
        patcher = mock.patch.object(_intel_testqdrant, '_available', return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_unreachable_qdrant_skips_by_default(self):
        with mock.patch.dict(os.environ, {}):
            os.environ.pop('INTEL_TEST_REQUIRE_QDRANT', None)
            with self.assertRaises(unittest.SkipTest):
                _Probe.setUpClass()

    def test_unreachable_qdrant_fails_when_required(self):
        with mock.patch.dict(os.environ, {'INTEL_TEST_REQUIRE_QDRANT': '1'}):
            with self.assertRaisesRegex(RuntimeError, 'not reachable'):
                _Probe.setUpClass()


class PingTimeoutTest(unittest.TestCase):

    def test_ping_waits_long_enough_for_a_loaded_server(self):
        self.assertGreaterEqual(_intel_testqdrant.PING_TIMEOUT_S, 10)

    def test_available_uses_the_timeout(self):
        with mock.patch.object(_intel_testqdrant, 'QdrantClient') as client:
            self.assertTrue(_intel_testqdrant._available('http://127.0.0.1:6343'))
        self.assertEqual(client.call_args.kwargs['timeout'], _intel_testqdrant.PING_TIMEOUT_S)


if __name__ == '__main__':
    unittest.main()
