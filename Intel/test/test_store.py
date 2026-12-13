"""Store: every contract round-trips through its collection; writes are idempotent."""
import inspect
import os
import unittest
from datetime import datetime
from unittest import mock

from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError

import intel.contracts as contracts
from intel.contracts import (Alert, BasketMember, Call, Item, LlmUsage, Source, StageState, Story,
                             Theme, ThemeMetric, YoutubeVideo, new_story_id, new_theme_id)
from intel.store import SPECS, find, get, insert_new, save_items, upsert

from _intel_testdb import IntelDbTestCase, test_mongo_uri

T0 = datetime(2026, 12, 13, 15, 0)
TH = new_theme_id()

SAMPLES = {
    Source: Source(key='rss:cnbc_top', kind='rss', name='CNBC', url='https://x', added_at=T0),
    Item: Item(item_id='x:1', kind='tweet', source_key='xlist:L1', published_at=T0, fetched_at=T0,
               text='$NVDA up', tickers=['NVDA'], list_ids=['L1']),
    YoutubeVideo: YoutubeVideo(video_id='abc', channel_id='UC1', title='t', url='https://y',
                               published_at=T0),
    Story: Story(story_id=new_story_id(), first_seen=T0, last_seen=T0, item_count=2,
                 author_count=2, source_kinds=['x_list', 'rss'], primary_theme_id=TH),
    Theme: Theme(theme_id=TH, name_zh='核电', name_en='Nuclear', first_seen=T0, last_active=T0,
                 basket=[BasketMember(symbol='OKLO', weight=0.25)], keywords=['smr']),
    ThemeMetric: ThemeMetric(theme_id=TH, period='day', ts=T0, attn_ratio=1.4,
                             contributions={'attn': 0.3}),
    Call: Call(theme_id=TH, trade_date='20261211', direction='rise', score=0.7, stage='emerging',
               reasons=['r'], contributions={'attn': 0.3},
               basket=[BasketMember(symbol='OKLO', weight=0.25)]),
    Alert: Alert(alert_id='breaking:st_1', kind='breaking', ref_id='st_1', sent_at=T0,
                 channels=['email']),
    StageState: StageState(name='x', last_ok_at=T0),
    LlmUsage: LlmUsage(date='20261213', model='claude-haiku-5-5', purpose='annotate', calls=3,
                       usd=0.01),
}


def key_of(obj: BaseModel) -> dict:
    return {f: getattr(obj, f) for f in SPECS[type(obj)].key}


class StoreTest(IntelDbTestCase):
    def test_every_contract_round_trips(self):
        for model, sample in SAMPLES.items():
            with self.subTest(model=model.__name__):
                self.assertTrue(upsert(self.db, sample))
                self.assertEqual(get(self.db, model, **key_of(sample)), sample)
                raw = self.db[SPECS[model].name].find_one()
                self.assertNotIn('tzinfo', repr(raw))

    def test_every_contract_is_registered(self):
        stored = {Source, Item, YoutubeVideo, Story, Theme, ThemeMetric, Call, Alert, StageState,
                  LlmUsage}
        self.assertEqual(set(SPECS), stored)
        self.assertEqual(set(SAMPLES), stored)
        nested = {'Contract', 'Annotation', 'TickerMention', 'BasketMember', 'LineageEvent'}
        declared = {name for name, obj in inspect.getmembers(contracts, inspect.isclass)
                    if issubclass(obj, BaseModel) and obj.__module__ == contracts.__name__}
        self.assertEqual(declared - nested, {m.__name__ for m in stored})

    def test_upsert_is_idempotent(self):
        sample = SAMPLES[Theme]
        self.assertTrue(upsert(self.db, sample))
        self.assertFalse(upsert(self.db, sample.model_copy(update={'name_en': 'SMR'})))
        self.assertEqual(self.db.intel_theme.count_documents({}), 1)
        self.assertEqual(get(self.db, Theme, theme_id=TH).name_en, 'SMR')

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

    def test_save_items_empty_is_noop(self):
        self.assertEqual(save_items(self.db, []), 0)
        self.assertEqual(insert_new(self.db, []), 0)


class HarnessTest(unittest.TestCase):
    def test_refuses_production_port(self):
        with mock.patch.dict(os.environ, {'INTEL_TEST_MONGO_URI': 'mongodb://127.0.0.1:27017'}):
            with self.assertRaises(RuntimeError):
                test_mongo_uri()


if __name__ == '__main__':
    unittest.main()
