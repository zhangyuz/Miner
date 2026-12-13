"""Disposable Qdrant collections for intel tests. Never the production server.

The test server (started by the integrator):
    docker run -d --name miner-intel-test-qdrant -p 127.0.0.1:6343:6333 qdrant/qdrant:<tag>

Each test gets ``self.qdrant`` (a client) and ``self.qprefix`` (``test_<32 hex>_``); build stores with
``VectorStore(self.qdrant, dim, prefix=self.qprefix)``. Every collection with the prefix is deleted
afterwards. A missing server skips the tests unless INTEL_TEST_REQUIRE_QDRANT=1 (then it fails).
"""
from __future__ import annotations

import os
import re
import unittest
import uuid
from urllib.parse import urlparse

from qdrant_client import QdrantClient

DEFAULT_URL = 'http://127.0.0.1:6343'
_ALLOWED = ('127.0.0.1', 6343)
_PREFIX = re.compile(r'test_[0-9a-f]{32}_\Z')
# A loaded host (several suites at once) can take seconds to answer; a short timeout turned
# every Qdrant test into a silent skip while the run still printed OK.
PING_TIMEOUT_S = 10


def test_qdrant_url() -> str:
    """The test server URL; anything other than 127.0.0.1:6343 is refused."""
    url = os.environ.get('INTEL_TEST_QDRANT_URL', DEFAULT_URL)
    parsed = urlparse(url)
    if (parsed.hostname, parsed.port) != _ALLOWED:
        raise RuntimeError(f'refusing to run tests against Qdrant {url!r}; only '
                           f'{_ALLOWED[0]}:{_ALLOWED[1]} is allowed')
    return url


def _available(url: str) -> bool:
    try:
        client = QdrantClient(url=url, timeout=PING_TIMEOUT_S, check_compatibility=False)
        try:
            client.get_collections()
            return True
        finally:
            client.close()
    except Exception:  # pylint: disable=broad-exception-caught
        return False


class IntelQdrantTestCase(unittest.TestCase):
    """Per-test collection prefix on the test Qdrant; collections dropped in tearDown."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        url = test_qdrant_url()
        if not _available(url):
            message = 'test Qdrant not reachable on ' + url
            # Integration runs set INTEL_TEST_REQUIRE_QDRANT=1: a missing server is a failure.
            if os.environ.get('INTEL_TEST_REQUIRE_QDRANT') == '1':
                raise RuntimeError(message)
            raise unittest.SkipTest(message)

    def setUp(self):
        super().setUp()
        self.qdrant = QdrantClient(url=test_qdrant_url(), timeout=60, check_compatibility=False)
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
