"""Disposable Qdrant collections for intel tests. Never the production server.

The test server (started by the integrator):
    docker run -d --name miner-intel-test-qdrant --tmpfs /qdrant/storage:size=1g -p 127.0.0.1:6343:6333 \\
        qdrant/qdrant:<tag>
In memory, because every new index is flushed to the disk: on a busy one that took over a minute (2026-12-27).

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

from intel.store.vectors import QdrantTransport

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


def qdrant_test_client(timeout: int = 60) -> QdrantClient:
    """A client on the test server that keeps its connection. For 127.0.0.1 qdrant_client opens a connection per
    request, and the whole suite's connections then use up the host's ports until Docker's port forward drops
    them ("Server disconnected without sending a response")."""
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
    """Per-test collection prefix on the test Qdrant; collections dropped in tearDown."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not _available():
            message = 'test Qdrant not reachable on ' + test_qdrant_url()
            # Integration runs set INTEL_TEST_REQUIRE_QDRANT=1: a missing server is a failure.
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
