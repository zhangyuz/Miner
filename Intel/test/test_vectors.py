import math
import socket
import struct
import threading
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from qdrant_client.http import models as qm
from qdrant_client.http.exceptions import ResponseHandlingException

from intel.store.vectors import (ItemPoint, VectorStore, item_point_id, prune_items,
                                 theme_point_id)

from _intel_testqdrant import IntelQdrantTestCase, test_qdrant_url

DIM = 4
T0 = datetime(2026, 12, 13, 10, 0)


def unit(*xs):
    n = math.sqrt(sum(x * x for x in xs))
    return [x / n for x in xs]


def point(item_id, vec, at=T0, kind='tweet', tickers=(), story_id=None, theme_ids=()):
    return ItemPoint(item_id=item_id, vector=vec, published_at=at, kind=kind, source_key='xlist:L1',
                     tickers=tickers, story_id=story_id, theme_ids=theme_ids)


class HarnessTest(unittest.TestCase):
    def test_refuses_other_hosts(self):
        for url in ('http://127.0.0.1:6333', 'http://qdrant:6343', 'http://localhost:6333',
                    'http://10.0.0.5:6343'):
            with self.subTest(url=url), mock.patch.dict('os.environ', {'INTEL_TEST_QDRANT_URL': url}):
                with self.assertRaises(RuntimeError):
                    test_qdrant_url()


class _Collections(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):  # pylint: disable=invalid-name
        if self.path == '/collections' and self.server.losses:
            if self.server.losses.pop() == 'reset':
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                self.connection.close()
            self.close_connection = True
            return
        body = b'{"result": {"collections": []}, "status": "ok", "time": 0}'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):  # pylint: disable=arguments-differ
        pass


class ConnectionTest(unittest.TestCase):
    def setUp(self):
        server = ThreadingHTTPServer(('127.0.0.1', 0), _Collections)
        server.daemon_threads, server.losses, self.server = True, [], server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f'http://127.0.0.1:{server.server_port}'

    def test_a_request_lost_without_an_answer_is_sent_once_more(self):
        client = VectorStore.connect(self.url, DIM).client
        self.addCleanup(client.close)
        for loss in ('closed', 'reset'):
            with self.subTest(loss):
                client.get_collections()
                self.server.losses.append(loss)
                with self.assertLogs('intel.store.vectors', level='WARNING'):
                    self.assertEqual(client.get_collections().collections, [])
                self.server.losses.extend([loss, loss])
                with self.assertRaises(ResponseHandlingException), \
                        self.assertLogs('intel.store.vectors', level='WARNING'):
                    client.get_collections()


class PointIdTest(unittest.TestCase):
    def test_point_ids_deterministic_and_distinct(self):
        self.assertEqual(item_point_id('x:1'), item_point_id('x:1'))
        self.assertNotEqual(item_point_id('x:1'), item_point_id('x:2'))
        self.assertNotEqual(item_point_id('x:1'), theme_point_id('x:1'))
        uuid.UUID(item_point_id('rss:abc'))
        uuid.UUID(theme_point_id('th_0123456789ab'))


class VectorStoreTest(IntelQdrantTestCase):
    def setUp(self):
        super().setUp()
        self.store = VectorStore(self.qdrant, DIM, prefix=self.qprefix)
        self.store.ensure_collections()

    def test_collections_keep_vectors_and_payload_on_disk(self):
        for name in (self.store.items, self.store.themes):
            params = self.qdrant.get_collection(name).config.params
            vectors = params.vectors
            for vec in vectors.values() if isinstance(vectors, dict) else [vectors]:
                self.assertTrue(vec.on_disk, name)
            self.assertTrue(params.on_disk_payload, name)

    def test_prune_deletes_only_points_older_than_the_retention(self):
        self.store.upsert_items([point('x:old', unit(1, 0, 0, 0), at=T0 - timedelta(days=61)),
                                 point('x:kept', unit(0, 1, 0, 0), at=T0 - timedelta(days=59)),
                                 point('x:new', unit(0, 0, 1, 0), at=T0)])
        self.assertEqual(prune_items(self.store, retention_days=60, now=T0), 1)
        self.assertEqual(set(self.store.item_vectors(['x:old', 'x:kept', 'x:new'])),
                         {'x:kept', 'x:new'})
        self.assertEqual(prune_items(self.store, retention_days=60, now=T0), 0)

    def test_ensure_rejects_dim_mismatch(self):
        other = VectorStore(self.qdrant, DIM + 1, prefix=self.qprefix)
        with self.assertRaisesRegex(RuntimeError, 'rebuild_vectors'):
            other.ensure_collections()

    def test_upsert_rejects_wrong_dimension(self):
        with self.assertRaises(ValueError):
            self.store.upsert_items([point('x:1', [1.0, 0.0])])

    def test_upsert_twice_one_point(self):
        self.store.upsert_items([point('x:1', unit(1, 0, 0, 0))])
        self.store.upsert_items([point('x:1', unit(0, 1, 0, 0), tickers=['NVDA'])])
        self.assertEqual(self.store.count_items(), 1)
        hit, = self.store.search_items(unit(0, 1, 0, 0), limit=5)
        self.assertEqual(hit.key, 'x:1')
        self.assertAlmostEqual(hit.score, 1.0, places=5)
        self.assertEqual(hit.payload['tickers'], ['NVDA'])
        self.assertEqual(hit.payload['published_at'], T0)

    def test_search_orders_by_cosine(self):
        self.store.upsert_items([point('x:near', unit(1, 0.1, 0, 0)),
                                 point('x:mid', unit(1, 1, 0, 0)),
                                 point('x:far', unit(0, 0, 1, 0))])
        hits = self.store.search_items(unit(1, 0, 0, 0), limit=3)
        self.assertEqual([h.key for h in hits], ['x:near', 'x:mid', 'x:far'])
        self.assertGreater(hits[0].score, hits[1].score)

    def test_search_time_window_naive_utc(self):
        v = unit(1, 0, 0, 0)
        self.store.upsert_items([point('x:10', v, at=T0), point('x:12', v, at=T0 + timedelta(hours=2)),
                                 point('x:14', v, at=T0 + timedelta(hours=4))])
        hits = self.store.search_items(v, limit=10, since=T0 + timedelta(hours=1),
                                       until=T0 + timedelta(hours=3))
        self.assertEqual([h.key for h in hits], ['x:12'])
        hits = self.store.search_items(v, limit=10, since=T0 + timedelta(hours=2),
                                       until=T0 + timedelta(hours=4))
        self.assertEqual([h.key for h in hits], ['x:12'])
        aware = (T0 + timedelta(hours=1)).replace(tzinfo=timezone.utc).astimezone(
            timezone(timedelta(hours=-5)))
        hits = self.store.search_items(v, limit=10, since=aware)
        self.assertEqual(sorted(h.key for h in hits), ['x:12', 'x:14'])

    def test_scroll_pages_past_one_page(self):
        n = 300
        self.store.upsert_items([point(f'x:{i}', unit(1, i, 0, 0)) for i in range(n)])
        self.assertEqual(len({k for k, _, _ in self.store.scroll_items()}), n)

    def test_search_ticker_and_kind_filters_match_any(self):
        v = unit(1, 0, 0, 0)
        self.store.upsert_items([point('x:1', v, tickers=['NVDA', 'AMD']),
                                 point('x:2', v, tickers=['AAPL']),
                                 point('rss:3', v, kind='news', tickers=['AMD'])])
        self.assertEqual(sorted(h.key for h in self.store.search_items(v, limit=9, tickers=['AMD'])),
                         ['rss:3', 'x:1'])
        self.assertEqual([h.key for h in self.store.search_items(v, limit=9, tickers=['AMD'],
                                                                 kinds=['tweet'])], ['x:1'])

    def test_search_excludes_ids_threshold_and_story_presence(self):
        self.store.upsert_items([point('x:1', unit(1, 0, 0, 0), story_id='st_0123456789ab'),
                                 point('x:2', unit(1, 0.2, 0, 0)),
                                 point('x:3', unit(0, 1, 0, 0))])
        q = unit(1, 0, 0, 0)
        self.assertEqual([h.key for h in self.store.search_items(q, limit=9, exclude_ids=['x:1'],
                                                                 score_threshold=0.5)], ['x:2'])
        self.assertEqual([h.key for h in self.store.search_items(q, limit=9, with_story=True)],
                         ['x:1'])
        self.assertEqual([h.key for h in self.store.search_items(q, limit=9, with_story=False)],
                         ['x:2', 'x:3'])

    def test_set_item_payload_story_and_themes(self):
        self.store.upsert_items([point('x:1', unit(1, 0, 0, 0)), point('x:2', unit(0, 1, 0, 0))])
        self.store.set_item_payload(['x:1', 'x:2'], story_id='st_0123456789ab',
                                    theme_ids=('th_0123456789ab',))
        hits = self.store.search_items(unit(1, 0, 0, 0), limit=9, with_story=True)
        self.assertEqual(len(hits), 2)
        self.assertEqual(hits[0].payload['theme_ids'], ['th_0123456789ab'])
        self.assertEqual(hits[0].payload['kind'], 'tweet')
        with self.assertRaises(ValueError):
            self.store.set_item_payload(['x:1'], tickers=['AMD'])
        with self.assertRaises(ValueError):
            self.store.set_item_payload(['x:1'])

    def test_scroll_by_theme_with_vectors(self):
        th = 'th_0123456789ab'
        self.store.upsert_items([point(f'x:{i}', unit(1, i, 0, 0), theme_ids=[th] if i % 2 else [])
                                 for i in range(1, 8)])
        got = list(self.store.scroll_items(theme_id=th, with_vectors=True))
        self.assertEqual(sorted(k for k, _, _ in got), ['x:1', 'x:3', 'x:5', 'x:7'])
        self.assertTrue(all(len(v) == DIM for _, _, v in got))
        self.assertEqual(len(list(self.store.scroll_items())), 7)

    def test_update_theme_centroid_keeps_seed_and_payload(self):
        a = 'th_aaaaaaaaaaaa'
        self.store.upsert_theme(a, centroid=unit(1, 0, 0, 0), seed=unit(0, 1, 0, 0), status='active',
                                last_active=T0)
        self.store.update_theme(a, centroid=unit(0, 0, 1, 0), status='dormant',
                                last_active=T0 + timedelta(hours=1))
        self.store.update_theme('th_missing0000', status='dormant')
        self.assertAlmostEqual(self.store.theme_vector(a)[2], 1.0, places=5)
        self.assertAlmostEqual(self.store.theme_vector(a, using='seed')[1], 1.0, places=5)
        hit, = self.store.search_themes(unit(0, 0, 1, 0), limit=1)
        self.assertEqual((hit.payload['status'], hit.payload['last_active']),
                         ('dormant', T0 + timedelta(hours=1)))
        with self.assertRaises(ValueError):
            self.store.search_themes(unit(1, 0, 0, 0), limit=1, using='other')

    def aliases(self):
        return {a.alias_name: a.collection_name for a in self.qdrant.get_aliases().aliases
                if a.alias_name.startswith(self.qprefix)}

    def test_staging_swap_is_atomic_for_readers_and_drops_old(self):
        self.store.upsert_items([point('x:old', unit(1, 0, 0, 0))])
        old_targets = set(self.aliases().values())
        staging = self.store.staging()
        staging.ensure_collections()
        staging.upsert_items([point('x:new', unit(1, 0, 0, 0))])
        staging.upsert_theme('th_aaaaaaaaaaaa', centroid=unit(1, 0, 0, 0), seed=unit(1, 0, 0, 0),
                             status='active', last_active=T0)
        for live, other in ((self.store, self.store), (staging, staging)):
            with self.assertRaises(ValueError):
                live.swap_in(other)
        self.assertEqual([h.key for h in self.store.search_items(unit(1, 0, 0, 0), limit=9)],
                         ['x:old'])
        self.store.swap_in(staging)
        self.assertEqual([h.key for h in self.store.search_items(unit(1, 0, 0, 0), limit=9)],
                         ['x:new'])
        self.assertIsNotNone(self.store.theme_vector('th_aaaaaaaaaaaa'))
        self.assertEqual(set(self.aliases().values()), {staging.items, staging.themes})
        names = {c.name for c in self.qdrant.get_collections().collections}
        self.assertFalse(old_targets & names)

    def test_swap_replaces_a_legacy_plain_collection(self):
        legacy = VectorStore(self.qdrant, DIM, prefix=self.qprefix + 'legacy_')
        self.qdrant.create_collection(legacy.items, vectors_config=qm.VectorParams(
            size=DIM, distance=qm.Distance.COSINE))
        legacy.ensure_collections()
        staging = legacy.staging()
        staging.ensure_collections()
        staging.upsert_items([point('x:new', unit(1, 0, 0, 0))])
        legacy.swap_in(staging)
        self.assertEqual(self.aliases()[legacy.items], staging.items)
        self.assertEqual(legacy.count_items(), 1)


if __name__ == '__main__':
    unittest.main()
