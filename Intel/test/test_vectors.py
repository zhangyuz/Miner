import socket
import struct
import threading
import unittest
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from qdrant_client.http.exceptions import ResponseHandlingException

from intel.store.vectors import ItemPoint, VectorStore, prune_items

from _index_kit import DIM, T0, IndexTestCase, at_cos, e, sid, tid
from _intel_testqdrant import test_qdrant_url


class HarnessTest(unittest.TestCase):
    def test_refuses_other_hosts(self):
        for url in ('http://127.0.0.1:6333', 'http://qdrant:6343', 'http://10.0.0.5:6343'):
            with self.subTest(url), mock.patch.dict('os.environ', {'INTEL_TEST_QDRANT_URL': url}), \
                    self.assertRaises(RuntimeError):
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

    def test_a_request_lost_without_an_answer_is_sent_once_more(self):
        store = VectorStore.connect(f'http://127.0.0.1:{self.server.server_port}')
        self.addCleanup(store.close)
        for loss in ('closed', 'reset'):
            with self.subTest(loss), self.assertLogs('intel.store.vectors', level='WARNING'):
                store.client.get_collections()
                self.server.losses.append(loss)
                self.assertEqual(store.client.get_collections().collections, [])
                self.server.losses.extend([loss, loss])
                with self.assertRaises(ResponseHandlingException):
                    store.client.get_collections()


class VectorStoreTest(IndexTestCase):
    def fill(self, **vectors):
        self.vectors.upsert_items([ItemPoint(f'x:{name}', vector, T0, sid(1)) for name, vector in vectors.items()])

    def search(self, vector, *, since=T0, until=T0 + timedelta(hours=1), score_threshold=0.0, **kw):
        hits = self.vectors.search_items(vector, limit=9, since=since, until=until, score_threshold=score_threshold,
                                         **kw)
        return [hit.key for hit in hits]

    def test_an_existing_index_is_kept_and_one_with_other_vectors_refused(self):
        self.fill(a=e(0))
        self.vectors.ensure_collections()
        self.assertEqual(self.vectors.count_items(), 1)
        with self.assertRaisesRegex(RuntimeError, 'rebuild_vectors'):
            VectorStore(self.qdrant, DIM + 1, prefix=self.qprefix).ensure_collections()
        with self.assertRaises(ValueError):
            self.fill(b=[1.0, 0.0])

    def test_vectors_and_payload_are_kept_on_disk(self):
        for name in (self.vectors.items, self.vectors.themes):
            params = self.qdrant.get_collection(name).config.params
            vectors = params.vectors.values() if isinstance(params.vectors, dict) else [params.vectors]
            self.assertTrue(params.on_disk_payload and all(v.on_disk for v in vectors), name)

    def test_the_nearest_items_of_the_window_that_have_a_story_are_found(self):
        self.fill(near=at_cos(0, 1, 0.9), nearer=e(0), far=at_cos(0, 1, 0.3), excluded=e(0))
        for name, at, story in (('early', T0 - timedelta(seconds=1), sid(1)), ('late', T0 + timedelta(hours=1), sid(1)),
                                ('loose', T0, None)):
            self.vectors.upsert_items([ItemPoint(f'x:{name}', e(0), at, story)])
        self.assertEqual(self.search(e(0), score_threshold=0.5, exclude_ids=['x:excluded']), ['x:nearer', 'x:near'])
        self.vectors.set_story(['x:loose'], sid(2))
        self.assertIn('x:loose', self.search(e(0)))

    def test_writing_a_point_again_replaces_it(self):
        self.fill(a=e(0))
        self.fill(a=e(1))
        self.assertEqual(self.vectors.count_items(), 1)
        self.assertEqual(self.search(e(1), score_threshold=0.9), ['x:a'])

    def test_theme_points(self):
        self.vectors.upsert_theme(tid(1), centroid=e(0), seed=e(1), status='active')
        self.vectors.upsert_theme(tid(2), centroid=e(0), seed=e(1), status='merged')
        self.assert_vector(self.vectors.theme_vector(tid(1)), e(0))
        self.assert_vector(self.vectors.theme_vector(tid(1), 'seed'), e(1))
        self.assertEqual([h.key for h in self.vectors.search_themes(e(0), limit=9, statuses=['active'])], [tid(1)])
        self.vectors.delete_themes([tid(1)])
        self.assertIsNone(self.vectors.theme_vector(tid(1)))

    def test_only_items_older_than_the_retention_are_pruned(self):
        for name, days in (('old', 61), ('kept', 59)):
            self.vectors.upsert_items([ItemPoint(f'x:{name}', e(0), T0 - timedelta(days=days))])
        self.assertEqual([prune_items(self.vectors, 60, T0) for _ in range(2)], [1, 0])
        self.assertEqual(set(self.vectors.item_vectors(['x:old', 'x:kept'])), {'x:kept'})


if __name__ == '__main__':
    unittest.main()
