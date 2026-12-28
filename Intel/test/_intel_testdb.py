from __future__ import annotations

import os
import unittest
import uuid
from urllib.parse import urlparse

from pymongo import MongoClient

from intel.store import SPECS, ensure_indexes

# Outside Docker the Celery settings point at the production RabbitMQ: a task a test forgot to patch would go there.
os.environ['CELERY_BROKER_URL'] = 'amqp://a-test-must-not-publish.invalid//'

DEFAULT_URI = 'mongodb://127.0.0.1:27028'
_PREFIX = 'intel_test_'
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
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not _available():
            message = 'test Mongo not reachable on ' + test_mongo_uri()
            if os.environ.get('INTEL_TEST_REQUIRE_MONGO') == '1':
                raise RuntimeError(message)
            raise unittest.SkipTest(message)

        cls._client = MongoClient(test_mongo_uri(), serverSelectionTimeoutMS=PING_TIMEOUT_MS, tz_aware=False)
        cls.addClassCleanup(cls._client.close)
        cls.db = cls._client[f'{_PREFIX}{uuid.uuid4().hex}']
        cls.addClassCleanup(cls._client.drop_database, cls.db.name)

    def setUp(self):
        super().setUp()
        names = {spec.name for spec in SPECS.values()}
        for name in self.db.list_collection_names():
            if name in names:
                self.db[name].delete_many({})
                names.remove(name)
            else:
                self.db[name].drop()
        if names:
            ensure_indexes(self.db)
