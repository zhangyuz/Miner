import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.tasks import _resources as res

NOW = datetime(2026, 12, 13, 15, 0)


class FakeStore:
    def __init__(self, fail_ensure=0):
        self.ensured = 0
        self.closed = False
        self.fail_ensure = fail_ensure
        self.client = self

    def ensure_collections(self):
        if self.fail_ensure:
            self.fail_ensure -= 1
            raise ConnectionError('qdrant down')
        self.ensured += 1

    def close(self):
        self.closed = True


class FullLinker:
    symbols = set(range(DEFAULTS.tickers.min_universe))


class ResourcesTest(unittest.TestCase):
    def setUp(self):
        res.reset()
        self.addCleanup(res.reset)

    def test_embedder_rebuilt_in_a_forked_child_and_on_config_change(self):
        made = []

        def factory(cfg):
            made.append(cfg)
            return object()

        first = res.embedder(DEFAULTS.embed, factory=factory)
        with patch.object(res.os, 'getpid', return_value=-1):
            self.assertIsNot(res.embedder(DEFAULTS.embed, factory=factory), first)
        other = DEFAULTS.embed.model_copy(update={'cache_dir': '/elsewhere'})
        res.embedder(other, factory=factory)
        self.assertEqual(len(made), 3)

    def test_embedder_kept_when_only_non_model_fields_change(self):
        first = res.embedder(DEFAULTS.embed)
        for field, value in (('same_story_threshold', 0.7), ('batch_size', 16),
                             ('max_per_round', 50), ('qdrant_url', 'http://other:6333')):
            cfg = DEFAULTS.embed.model_copy(update={field: value})
            self.assertIs(res.embedder(cfg), first, field)
            self.assertEqual(first.cfg, cfg)
        for field, value in (('model', 'other/model'), ('cache_dir', '/x'), ('threads', 2),
                             ('max_tokens', 256), ('dim', 384)):
            res.reset()
            first = res.embedder(DEFAULTS.embed)
            cfg = DEFAULTS.embed.model_copy(update={field: value})
            self.assertIsNot(res.embedder(cfg), first, field)

    def test_vector_store_retried_after_ensure_failure(self):
        stores = [FakeStore(fail_ensure=1), FakeStore()]
        with self.assertRaises(ConnectionError):
            res.vector_store(DEFAULTS.embed, connect=lambda *a: stores[0])
        self.assertTrue(stores[0].closed)
        got = res.vector_store(DEFAULTS.embed, connect=lambda *a: stores[1])
        self.assertIs(got, stores[1])
        self.assertEqual(got.ensured, 1)

    def test_linker_rebuilt_after_max_age(self):
        built = []

        def build(db, cfg):
            built.append(cfg)
            return FullLinker()

        age = timedelta(hours=DEFAULTS.runtime.linker_max_age_hours)
        first = res.linker('db', DEFAULTS, now=NOW, build=build)
        self.assertIs(res.linker('db', DEFAULTS, now=NOW + age, build=build), first)
        second = res.linker('db', DEFAULTS, now=NOW + age + timedelta(seconds=1), build=build)
        self.assertIsNot(second, first)
        self.assertEqual(built, [DEFAULTS.tickers, DEFAULTS.tickers])

    def test_too_small_universe_not_kept(self):
        sizes = [3, DEFAULTS.tickers.min_universe]
        built = []

        class Linker:
            def __init__(self, n):
                self.symbols = set(range(n))

        def build(db, cfg):
            built.append(1)
            return Linker(sizes[len(built) - 1])

        small = res.linker('db', DEFAULTS, now=NOW, build=build)
        full = res.linker('db', DEFAULTS, now=NOW, build=build)
        self.assertIsNot(full, small)
        self.assertIs(res.linker('db', DEFAULTS, now=NOW, build=build), full)
        self.assertEqual(len(built), 2)


if __name__ == '__main__':
    unittest.main()
