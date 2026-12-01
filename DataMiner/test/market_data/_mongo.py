"""Disposable MongoDB for market-data integration tests.

Never touches the production database: the URI must not use port 27017 and every
test gets a freshly generated database name that is dropped afterwards.

Start the test server once:
    docker run -d --name miner-mcp-test-mongo -p 127.0.0.1:27028:27017 mongo:8.0.5
"""

from __future__ import annotations

import os
import re
import uuid
from urllib.parse import urlparse

from pymongo import MongoClient

DEFAULT_URI = "mongodb://127.0.0.1:27028"
_PREFIX = "miner_market_data_test_"
_GENERATED = re.compile(rf"{_PREFIX}[0-9a-f]{{32}}\Z")


def test_mongo_uri() -> str:
    uri = os.environ.get("DATAMINER_TEST_MONGO_URI", DEFAULT_URI)
    if (urlparse(uri).port or 27017) == 27017:
        raise RuntimeError("refusing to run tests against port 27017 (production MongoDB)")
    return uri


def available() -> bool:
    try:
        client = MongoClient(test_mongo_uri(), serverSelectionTimeoutMS=1500)
        client.admin.command("ping")
        client.close()
        return True
    except Exception:  # pylint: disable=broad-exception-caught
        return False


class TestDatabase:
    """Context manager yielding a fresh pymongo Database."""

    def __enter__(self):
        self.client = MongoClient(test_mongo_uri(), serverSelectionTimeoutMS=3000)
        self.name = f"{_PREFIX}{uuid.uuid4().hex}"
        self.db = self.client[self.name]
        return self.db

    def __exit__(self, *exc):
        if _GENERATED.fullmatch(self.name):
            self.client.drop_database(self.name)
        self.client.close()
        return False
