"""Shared helpers of the WP7.3/7.4 tests: the synthetic seed and a safe import of the services' modules.

dataminer opens a Mongo connection at import time (``make_db_connection()`` in several modules). The
imports below run with ``RUNTIME_ENV=TEST`` pointed at the test server, so that connection never goes
to port 27017; the previous environment is restored afterwards.
"""
from __future__ import annotations

import contextlib
import importlib
import importlib.util
import os
from pathlib import Path

from intel.store import insert_new, save_items

from _intel_testdb import DEFAULT_URI

FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'wp7.3' / 'intel_seed.py'
REPO = Path(__file__).resolve().parents[2]
TEST_ENV = {'RUNTIME_ENV': 'TEST', 'MONGO_HOST': '127.0.0.1', 'MONGO_PORT': DEFAULT_URI.rsplit(':', 1)[1],
            'MONGO_DB': 'intel_test_import_only'}


def load_seed():
    spec = importlib.util.spec_from_file_location('intel_seed_wp73', FIXTURE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def test_mongo_env():
    saved = {k: os.environ.get(k) for k in TEST_ENV}
    os.environ.update(TEST_ENV)
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def import_safely(name: str):
    with test_mongo_env():
        return importlib.import_module(name)


def seed_through_store(db, seed) -> None:
    """Every seed document validated by its contract and written through ``intel.store``."""
    from intel.contracts import Call, Item, Story, Theme, ThemeMetric
    models = {'intel_item': Item, 'intel_story': Story, 'intel_theme': Theme,
              'intel_theme_metric': ThemeMetric, 'intel_call': Call}
    for name, docs in seed.documents().items():
        objs = [models[name].model_validate(doc) for doc in docs]
        if name == 'intel_item':
            save_items(db, objs)
        else:
            insert_new(db, objs)
