import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from intel.contracts import RoundResult
from intel.process.alike import Headlines
from intel.process.tickers import MIN_UNIVERSE
from intel.tasks import _resources as res
from intel.tasks import process

NOW = datetime(2026, 12, 13, 15, 0)


class Store:
    closed = False

    def __init__(self, broken=False):
        self.broken = broken

    def ensure_collections(self):
        if self.broken:
            raise ConnectionError('qdrant down')

    def close(self):
        self.closed = True


class Linker:
    def __init__(self, size=MIN_UNIVERSE):
        self.symbols = set(range(size))


class ResourcesTest(unittest.TestCase):
    def setUp(self):
        res.reset()
        self.addCleanup(res.reset)

    def test_a_forked_child_builds_its_own(self):
        first = res.embedder(object)
        self.assertIs(res.embedder(object), first)
        with patch.object(res.os, 'getpid', return_value=-1):
            self.assertIsNot(res.embedder(object), first)

    def test_the_told_headlines_stay_known_between_rounds(self):
        with patch.object(res, 'embedder', return_value='model'):
            first = res.headlines()
            self.assertIsInstance(first, Headlines)
            self.assertIs(res.headlines(), first)

    def test_a_store_that_does_not_answer_is_closed_and_not_kept(self):
        broken, good = Store(broken=True), Store()
        with self.assertRaises(ConnectionError):
            res.vector_store(lambda: broken)
        self.assertTrue(broken.closed)
        self.assertIs(res.vector_store(lambda: good), good)

    def test_a_failed_embedding_round_reconnects_next_time(self):
        for outcome in ({'return_value': RoundResult(ok=False)}, {'side_effect': ConnectionError('restarted')}):
            store = res.vector_store(Store)
            with patch('intel.process.embed.embed_pending', **outcome), patch.object(res, 'embedder'):
                try:
                    process.embed('db', None)
                except ConnectionError:
                    pass
            self.assertTrue(store.closed)
            self.assertIsNot(res.vector_store(Store), store)

    def test_the_linker_is_rebuilt_daily_and_a_small_universe_is_not_kept(self):
        def linker(at, size=MIN_UNIVERSE):
            with patch.object(res, 'utcnow', return_value=at):
                return res.linker('db', lambda db: Linker(size))
        small = linker(NOW, size=3)
        first = linker(NOW)
        self.assertIsNot(first, small)
        self.assertIs(linker(NOW + res.LINKER_MAX_AGE), first)
        self.assertIsNot(linker(NOW + res.LINKER_MAX_AGE + timedelta(seconds=1)), first)


if __name__ == '__main__':
    unittest.main()
