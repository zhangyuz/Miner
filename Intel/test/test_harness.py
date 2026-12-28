import os
import unittest
from unittest import mock

import _intel_testdb
import _intel_testqdrant


class HarnessTest(unittest.TestCase):
    def test_a_required_test_server_that_is_missing_is_a_failure_not_a_skip(self):
        for module, case, switch in ((_intel_testdb, _intel_testdb.IntelDbTestCase, 'INTEL_TEST_REQUIRE_MONGO'),
                                     (_intel_testqdrant, _intel_testqdrant.IntelQdrantTestCase,
                                      'INTEL_TEST_REQUIRE_QDRANT')):
            with self.subTest(switch), mock.patch.object(module, '_available', return_value=False), \
                    mock.patch.dict(os.environ, {switch: '1'}), self.assertRaisesRegex(RuntimeError, 'not reachable'):
                case.setUpClass()


if __name__ == '__main__':
    unittest.main()
