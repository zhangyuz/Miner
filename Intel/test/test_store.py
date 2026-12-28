import os
import threading
import unittest
import uuid
from datetime import datetime
from unittest import mock

from pymongo.errors import DuplicateKeyError

from intel.contracts import (Alert, Annotation, BasketMember, Brief, Call, Item, LlmBatch, LlmUsage, Source,
                             StageState, Story, Theme, ThemeMetric, XAuthor, YoutubeVideo, new_theme_id)
from intel.store import (find, get, increment, insert_new, save_items,
                         set_fields, upsert)

from _intel_testdb import IntelDbTestCase, test_mongo_uri

T0 = datetime(2026, 12, 13, 15, 0)
TH = new_theme_id()

SAMPLES = {
    Source: Source(key='rss:cnbc_top', kind='rss', name='CNBC', url='https://x', added_at=T0),
    Item: Item(item_id='x:1', kind='tweet', source_key='xlist:L1', published_at=T0, fetched_at=T0,
               text='$NVDA up', tickers=['NVDA'], list_ids=['L1']),
    YoutubeVideo: YoutubeVideo(video_id='abc', channel_id='UC1', title='t', url='https://y',
                               published_at=T0),
    Story: Story(story_id='st_000000000001', first_seen=T0, last_seen=T0, item_count=2,
                 author_count=2, source_kinds=['x_list', 'rss'], primary_theme_id=TH),
    Theme: Theme(theme_id=TH, name_zh='核电', name_en='Nuclear', first_seen=T0, last_active=T0,
                 basket=[BasketMember(symbol='OKLO', weight=0.25)], keywords=['smr']),
    ThemeMetric: ThemeMetric(theme_id=TH, period='day', ts=datetime(2026, 12, 11), attn_ratio=1.4,
                             contributions={'attn': 0.3}),
    Call: Call(theme_id=TH, trade_date='20261211', as_of=T0, created_at=T0, direction='rise', score=0.7,
               stage='emerging',
               reasons=['r'], contributions={'attn': 0.3},
               basket=[BasketMember(symbol='OKLO', weight=0.25)]),
    Brief: Brief(kind='close', day='2026-12-09', created_at=T0, subject='s', text='t'),
    Alert: Alert(alert_id='breaking:st_1', kind='breaking', ref_id='st_1', created_at=T0,
                 status='sent', sent_at=T0, channels=['email']),
    LlmBatch: LlmBatch(batch_id='msgbatch_01', purpose='annotate', model='claude-haiku-5-5',
                       custom_ids=['x:1', 'x:2'], submitted_at=T0),
    XAuthor: XAuthor(username='reuters', display_name='Reuters', followers=25_000_000,
                     updated_at=T0),
    StageState: StageState(name='x', last_ok_at=T0),
    LlmUsage: LlmUsage(date='20261213', model='claude-haiku-5-5', purpose='annotate', calls=3,
                       usd=0.01),
}


class StoreTest(IntelDbTestCase):
    def test_unique_index_blocks_duplicates(self):
        self.db.intel_theme.insert_one({'theme_id': TH})
        with self.assertRaises(DuplicateKeyError):
            self.db.intel_theme.insert_one({'theme_id': TH})

    def test_insert_new_never_overwrites(self):
        first = SAMPLES[Theme].model_copy(update={'name_en': 'A'})
        upsert(self.db, first)
        other = SAMPLES[Theme].model_copy(update={'theme_id': new_theme_id()})
        n = insert_new(self.db, [first.model_copy(update={'name_en': 'B'}), other])
        self.assertEqual(n, 1)
        self.assertEqual(get(self.db, Theme, theme_id=TH).name_en, 'A')
        self.assertEqual(len(find(self.db, Theme, {})), 2)

    def test_save_items_merges_list_ids_keeps_text(self):
        a = SAMPLES[Item].model_copy(update={'list_ids': ['L1'], 'text': 'a'})
        b = SAMPLES[Item].model_copy(update={'list_ids': ['L2'], 'text': 'b'})
        self.assertEqual(save_items(self.db, [a]), 1)
        self.assertEqual(save_items(self.db, [b]), 0)
        stored = get(self.db, Item, item_id='x:1')
        self.assertEqual(stored.list_ids, ['L1', 'L2'])
        self.assertEqual(stored.text, 'a')
        self.assertEqual(self.db.intel_item.count_documents({}), 1)

    def test_upsert_refuses_append_only_items(self):
        with self.assertRaises(ValueError):
            upsert(self.db, SAMPLES[Item])

    def test_set_fields_validates_and_keeps_other_fields(self):
        save_items(self.db, [SAMPLES[Item]])
        ann = Annotation(lang='en', market_relevant=True, event_type='earnings', stance='bullish',
                         is_fact=True, breaking_candidate=False, summary_zh='英伟达上涨',
                         model='claude-haiku-5-5', annotated_at=T0)
        self.assertTrue(set_fields(self.db, Item, {'item_id': 'x:1'}, ann=ann,
                                   story_id=SAMPLES[Story].story_id))
        stored = get(self.db, Item, item_id='x:1')
        self.assertEqual(stored.ann, ann)
        self.assertEqual(stored.text, '$NVDA up')
        self.assertEqual(stored.list_ids, ['L1'])
        self.assertFalse(set_fields(self.db, Item, {'item_id': 'x:404'}, ann_attempts=1))

    def test_half_a_character_is_stored_as_a_replacement_and_two_halves_as_one(self):
        half, two_halves = 'cut \ud83d', '\ud83d\ude00'
        save_items(self.db, [SAMPLES[Item].model_copy(update={'text': half, 'links': [two_halves]})])
        item = get(self.db, Item, item_id='x:1')
        self.assertEqual((item.text, item.links), ('cut \ufffd', ['\U0001f600']))
        upsert(self.db, SAMPLES[YoutubeVideo])
        set_fields(self.db, YoutubeVideo, {'video_id': 'abc'}, transcript=half + two_halves)
        self.assertEqual(get(self.db, YoutubeVideo, video_id='abc').transcript, 'cut \ufffd\U0001f600')

    def test_set_fields_rejects_immutable_unknown_and_invalid(self):
        save_items(self.db, [SAMPLES[Item]])
        key = {'item_id': 'x:1'}
        for fields in ({'text': 'edited'}, {'bogus': 1}, {'story_id': 'not-a-story'}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                set_fields(self.db, Item, key, **fields)
        self.assertEqual(get(self.db, Item, item_id='x:1').text, '$NVDA up')

    def test_increment_is_atomic_and_creates(self):
        key = {'date': '20261213', 'model': 'claude-haiku-5-5', 'purpose': 'annotate'}

        def spend():
            for _ in range(50):
                increment(self.db, LlmUsage, key, calls=1, usd=0.5)

        threads = [threading.Thread(target=spend) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        usage = get(self.db, LlmUsage, **key)
        self.assertEqual(usage.calls, 200)
        self.assertEqual(usage.usd, 100.0)
        with self.assertRaises(ValueError):
            increment(self.db, LlmUsage, key, model=1)

    def test_concurrent_save_items_leaves_one_document(self):
        def save(n):
            item = SAMPLES[Item].model_copy(update={'list_ids': [f'L{n}']})
            for _ in range(20):
                save_items(self.db, [item])

        threads = [threading.Thread(target=save, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.db.intel_item.count_documents({}), 1)
        self.assertEqual(sorted(get(self.db, Item, item_id='x:1').list_ids),
                         ['L0', 'L1', 'L2', 'L3'])

    def test_writes_refuse_unindexed_collection(self):
        bare = self._client[f'intel_test_{uuid.uuid4().hex}']
        try:
            with self.assertRaises(RuntimeError):
                upsert(bare, SAMPLES[Theme])
            with self.assertRaises(RuntimeError):
                save_items(bare, [SAMPLES[Item]])
        finally:
            self._client.drop_database(bare.name)


class HarnessTest(unittest.TestCase):
    def test_refuses_production_port(self):
        with mock.patch.dict(os.environ, {'INTEL_TEST_MONGO_URI': 'mongodb://127.0.0.1:27017'}):
            with self.assertRaises(RuntimeError):
                test_mongo_uri()


if __name__ == '__main__':
    unittest.main()
