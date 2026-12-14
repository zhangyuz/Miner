"""WP-I: the enrich round (ticker linking, then embedding) and the wired collector rounds."""
import json
import os
import subprocess
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from qdrant_client import QdrantClient

from intel.config import DEFAULTS
from intel.contracts import Item, RoundResult, StageState
from intel.store import find, get, save_items
from intel.store.vectors import VectorStore
from intel.tasks import _resources, ingest, process
from intel.tasks._stage import NotWired

from _intel_testdb import IntelDbTestCase
from _intel_testqdrant import IntelQdrantTestCase, test_qdrant_url
from fake_embedder import FakeEmbedder

T0 = datetime(2026, 12, 13, 15, 0)
DIM = 8
UNIVERSE = Path(__file__).resolve().parent / 'fixtures' / 'wp2.2' / 'universe.json'
SETTINGS = DEFAULTS.model_copy(update={
    'tickers': DEFAULTS.tickers.model_copy(update={'min_universe': 50}),
    'embed': DEFAULTS.embed.model_copy(update={'dim': DIM})})


def result(saved=0, error='', skipped=''):
    r = RoundResult(saved=saved)
    if error:
        r.fail(error)
    if skipped:
        r.skip(skipped)
    return r


class StageListTest(unittest.TestCase):
    def test_default_order_links_before_embedding(self):
        self.assertEqual([name for name, _ in process.ENRICH_STAGES], ['tickers', 'embed', 'stories', 'breaking'])

    def run_with(self, stages):
        with patch.object(process, 'ENRICH_STAGES', stages):
            return process.run_enrich_round('db', DEFAULTS)

    def test_results_merged_in_order(self):
        calls = []

        def stage(name, r):
            def run(db, settings):
                calls.append(name)
                return r
            return name, run

        got = self.run_with([stage('a', result(2, skipped='note')), stage('b', result(3))])
        self.assertEqual(calls, ['a', 'b'])
        self.assertEqual((got.ok, got.saved, got.errors, got.skipped), (True, 5, [], ['a: note']))

    def test_failed_or_raising_stage_does_not_stop_later_stages(self):
        def boom(db, settings):
            raise ConnectionError('qdrant down')

        later = []
        got = self.run_with([('a', lambda db, s: result(1, error='bad item')), ('b', boom),
                             ('c', lambda db, s: later.append(1) or result(4))])
        self.assertFalse(got.ok)
        self.assertEqual(got.saved, 5)
        self.assertEqual(got.errors, ['a: bad item', 'b: ConnectionError: qdrant down'])
        self.assertEqual(later, [1])

    def test_not_wired_stage_is_skipped_not_failed(self):
        def hook(db, settings):
            raise NotWired('WP3.1 stories')

        got = self.run_with([('a', lambda db, s: result(1)), ('stories', hook)])
        self.assertEqual((got.ok, got.saved, got.errors), (True, 1, []))


class EnrichIntegrationTest(IntelDbTestCase, IntelQdrantTestCase):
    def setUp(self):
        super().setUp()
        _resources.reset()
        self.addCleanup(_resources.reset)
        self.db['ticker'].insert_many(json.loads(UNIVERSE.read_text())['rows'])
        self.vectors = VectorStore(self.qdrant, DIM, prefix=self.qprefix)
        self.embedder = FakeEmbedder(DIM)
        self.connects = []

    def connect(self, url, dim, timeout):
        """A store with its own client (a dropped store closes it), on the test collections."""
        self.connects.append((url, dim))
        return VectorStore(QdrantClient(url=test_qdrant_url(), timeout=60,
                                        check_compatibility=False), DIM, prefix=self.qprefix)

    def run_round(self):
        with patch.object(_resources, '_fast_embedder', return_value=self.embedder) as made, \
                patch.object(_resources, '_connect', side_effect=self.connect):
            got = process.run_enrich_round(self.db, SETTINGS)
        self.made = made.call_count
        return got

    def test_items_are_linked_then_embedded(self):
        save_items(self.db, [
            Item(item_id='x:1', kind='tweet', source_key='x:a', published_at=T0, fetched_at=T0,
                 text='$NVDA beats estimates'),
            Item(item_id='rss:1', kind='news', source_key='rss:f', published_at=T0, fetched_at=T0,
                 title='Apple unveils new chips', text='Apple said on Monday ...')])
        got = self.run_round()
        self.assertTrue(got.ok, got.errors)
        self.assertEqual(got.saved, 6)                     # 2 linked + 2 points + 2 clustered
        self.assertEqual(find(self.db, Item, {'$or': [{'linked_at': None}, {'embedded_at': None},
                                                      {'clustered_at': None}]}), [])
        self.assertEqual(self.vectors.count_items(), 2)
        self.assertEqual(get(self.db, Item, item_id='x:1').tickers, ['NVDA'])
        # tickers were linked before the point was written: the payload carries them
        point = self.qdrant.scroll(self.vectors.items, with_payload=True)[0]
        tickers = {p.payload['item_id']: p.payload['tickers'] for p in point}
        self.assertEqual(tickers['x:1'], ['NVDA'])
        self.assertEqual(tickers['rss:1'], ['AAPL'])

    def test_second_round_reuses_process_objects(self):
        self.run_round()
        self.run_round()
        self.assertEqual(len(self.connects), 1)
        self.assertEqual(self.made, 0)                     # built in the first round only

    def test_failed_embed_drops_the_store_so_the_next_round_reconnects(self):
        failed = RoundResult()
        failed.fail('embed batch from x:1: ResponseHandlingException: timed out')
        for outcome_ in (failed, ConnectionError('qdrant restarted')):
            _resources.reset()
            self.connects.clear()
            kwargs = ({'return_value': outcome_} if isinstance(outcome_, RoundResult)
                      else {'side_effect': outcome_})
            with patch('intel.process.embed.embed_pending', **kwargs):
                self.assertFalse(self.run_round().ok)
            self.run_round()
            self.assertEqual(len(self.connects), 2, outcome_)

    def test_enrich_task_records_health(self):
        save_items(self.db, [Item(item_id='x:2', kind='tweet', source_key='x:a', published_at=T0,
                                  fetched_at=T0, text='hello')])
        with patch('intel.tasks._stage.stage_db', return_value=self.db), \
                patch('intel.tasks._stage.load_settings', return_value=SETTINGS), \
                patch.object(_resources, '_fast_embedder', return_value=self.embedder), \
                patch.object(_resources, '_connect', side_effect=self.connect):
            self.assertTrue(process.enrich())
        self.assertIsNotNone(get(self.db, StageState, name='enrich').last_ok_at)


class LightImportTest(unittest.TestCase):
    def test_task_modules_do_not_import_heavy_libraries(self):
        """Beat and the ingest worker import the task modules; only the stage that needs a
        library imports it (the model only ever loads in the intel_process child)."""
        code = ('import sys, intel.runtime, intel.tasks; '
                'print(sorted(m for m in ("fastembed", "onnxruntime", "qdrant_client", "twscrape",'
                ' "feedparser", "yt_dlp", "intel.process.embed") if m in sys.modules))')
        out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                             check=True, env=os.environ)
        self.assertEqual(out.stdout.strip(), '[]', out.stderr[-2000:])


class IngestWiringTest(unittest.TestCase):
    def test_collector_rounds_call_the_lane_functions(self):
        for hook, target in ((ingest.run_x_round, 'intel.ingest.x.run_x_round'),
                             (ingest.run_news_round, 'intel.ingest.news.run_news_round'),
                             (ingest.run_youtube_round, 'intel.ingest.youtube.run_youtube_round')):
            with self.subTest(target=target), patch(target, return_value=result(7)) as lane:
                self.assertEqual(hook('db', DEFAULTS).saved, 7)
                lane.assert_called_once_with('db', DEFAULTS)

    def test_gdelt_round_runs_the_breadth_round_with_a_settings_client(self):
        with patch('intel.ingest.gdelt.GdeltClient', return_value='client') as client, \
                patch('intel.scoring.gdelt_breadth.run_gdelt_breadth_round', return_value=result(3)) as lane:
            self.assertEqual(ingest.run_gdelt_round('db', DEFAULTS).saved, 3)
        client.assert_called_once_with(DEFAULTS)
        lane.assert_called_once_with('db', DEFAULTS, 'client')


if __name__ == '__main__':
    unittest.main()
