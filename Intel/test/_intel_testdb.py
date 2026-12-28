"""Disposable Mongo database for intel tests. Never the production server.

Start the test server once:
    docker run -d --name miner-mcp-test-mongo -p 127.0.0.1:27028:27017 mongo:8.0.5
The whole suite in parallel creates and drops thousands of databases; give it a server of its own that lets go of
them (``INTEL_TEST_MONGO_URI=mongodb://127.0.0.1:27029``), or it grows until the kernel kills it:
    docker run -d --name miner-intel-test-mongo --memory 2560m --memory-swap 2560m --tmpfs /data/db:size=1500m \\
        -p 127.0.0.1:27029:27017 mongo:8.0.5 mongod --bind_ip_all --syncdelay 2 \\
        --wiredTigerCacheSizeGB 0.5 \\
        --wiredTigerEngineConfigString "file_manager=(close_idle_time=5,close_scan_interval=2,close_handle_minimum=50)"
"""
from __future__ import annotations

import os
import re
import unittest
import uuid
from urllib.parse import urlparse

from pymongo import MongoClient

from intel.config import IntelSettings
from intel.store import ensure_indexes

# Outside Docker the Celery settings point at the production RabbitMQ: a task a test forgot to patch would go there.
os.environ['CELERY_BROKER_URL'] = 'amqp://a-test-must-not-publish.invalid//'

UNHURRIED_OVERRIDES = {'theme_assign': {'round_budget_s': 1e6, 'maintain_budget_s': 1e6},
                       'discover': {'round_budget_s': 1e6}, 'breaking': {'round_budget_s': 1e6}}
UNHURRIED = IntelSettings.model_validate(UNHURRIED_OVERRIDES)
"""The defaults without the rounds' wall-clock budgets: on a loaded machine a round would stop half way."""

DEFAULT_URI = 'mongodb://127.0.0.1:27028'
_PREFIX = 'intel_test_'
_GENERATED = re.compile(rf'{_PREFIX}[0-9a-f]{{32}}\Z')
# A loaded server (several suites at once) can take seconds to answer a ping; a short
# timeout turned every DB test into a silent skip while the run still printed OK.
PING_TIMEOUT_MS = 10_000


def test_mongo_uri() -> str:
    uri = os.environ.get('INTEL_TEST_MONGO_URI', DEFAULT_URI)
    if (urlparse(uri).port or 27017) == 27017:
        raise RuntimeError('refusing to run tests against port 27017 (production MongoDB)')
    return uri


def _available() -> bool:
    try:
        client = MongoClient(test_mongo_uri(), serverSelectionTimeoutMS=PING_TIMEOUT_MS)
        try:
            client.admin.command('ping')
            return True
        finally:
            client.close()
    except Exception:  # pylint: disable=broad-exception-caught
        return False


class IntelDbTestCase(unittest.TestCase):
    """Each test gets ``self.db``: a fresh, indexed database dropped afterwards."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not _available():
            message = 'test Mongo not reachable on ' + test_mongo_uri()
            # Integration runs set INTEL_TEST_REQUIRE_MONGO=1: a missing server is a failure.
            if os.environ.get('INTEL_TEST_REQUIRE_MONGO') == '1':
                raise RuntimeError(message)
            raise unittest.SkipTest(message)

    def setUp(self):
        super().setUp()
        self._client = MongoClient(test_mongo_uri(), serverSelectionTimeoutMS=3000, tz_aware=False)
        self._name = f'{_PREFIX}{uuid.uuid4().hex}'
        self.db = self._client[self._name]
        ensure_indexes(self.db)

    def tearDown(self):
        if _GENERATED.fullmatch(self._name):
            self._client.drop_database(self._name)
        self._client.close()
        super().tearDown()
