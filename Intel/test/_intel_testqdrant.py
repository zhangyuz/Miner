from __future__ import annotations

import os
import re
import unittest
import uuid
from urllib.parse import urlparse

from qdrant_client import QdrantClient

from intel.store.vectors import QdrantTransport

DEFAULT_URL = 'http://127.0.0.1:6343'
_ALLOWED = ('127.0.0.1', 6343)
_PREFIX = re.compile(r'test_[0-9a-f]{32}_\Z')
PING_TIMEOUT_S = 10


def test_qdrant_url() -> str:
    url = os.environ.get('INTEL_TEST_QDRANT_URL', DEFAULT_URL)
    parsed = urlparse(url)
    if (parsed.hostname, parsed.port) != _ALLOWED:
        raise RuntimeError(f'refusing to run tests against Qdrant {url!r}; only '
                           f'{_ALLOWED[0]}:{_ALLOWED[1]} is allowed')
    return url


def qdrant_test_client(timeout: int = 60) -> QdrantClient:
    return QdrantClient(url=test_qdrant_url(), timeout=timeout, check_compatibility=False,
                        transport=QdrantTransport())


def _available() -> bool:
    try:
        client = qdrant_test_client(PING_TIMEOUT_S)
        try:
            client.get_collections()
            return True
        finally:
            client.close()
    except Exception:  # pylint: disable=broad-exception-caught
        return False


class IntelQdrantTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not _available():
            message = 'test Qdrant not reachable on ' + test_qdrant_url()
            if os.environ.get('INTEL_TEST_REQUIRE_QDRANT') == '1':
                raise RuntimeError(message)
            raise unittest.SkipTest(message)

    def setUp(self):
        super().setUp()
        self.qdrant = qdrant_test_client()
        self.qprefix = f'test_{uuid.uuid4().hex}_'
        self.addCleanup(self._drop_prefixed)

    def _drop_prefixed(self):
        try:
            if _PREFIX.fullmatch(self.qprefix):
                for col in self.qdrant.get_collections().collections:
                    if col.name.startswith(self.qprefix):
                        self.qdrant.delete_collection(col.name)
        finally:
            self.qdrant.close()
