from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timedelta

import numpy as np

import test_corpus as corpus
from intel.config import DEFAULTS
from intel.contracts import Item, Story, Theme
from intel.llm.fake import FakeLLM
from intel.process.embed import embed_pending, item_text
from intel.process.stories import cluster_pending
from intel.store import find, get, insert_new, save_items, set_fields
from intel.store.vectors import VectorStore
from intel.themes.discover import run_discover_round

from _intel_testdb import UNHURRIED, IntelDbTestCase
from _intel_testqdrant import IntelQdrantTestCase

END = datetime(2026, 12, 10, 0, 0)
END_DAY1 = datetime(2026, 12, 9, 0, 0)
GLP1 = 'th_b151cb1bfcb7'
START = datetime(2026, 12, 8, 0, 0)
ASSIGN_MIN = 0.6


GENERIC = {'behind', 'first', 'firm', 'plan', 'signed', 'said', 'says', 'report', 'year'}


class _CachedEmbedder:
    def __init__(self, table: dict[str, list[float]], dim: int):
        self.table, self.dim = table, dim

    def embed(self, texts):
        return [self.table[t] for t in texts]


@unittest.skipUnless(any(corpus.MODELS.glob('models--*')), f'no embedding model in {corpus.MODELS}')
class CorpusDiscoveryTest(IntelDbTestCase, IntelQdrantTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        os.environ.setdefault('HF_HUB_OFFLINE', '1')
        from intel.process.embed import FastEmbedder  # pylint: disable=import-outside-toplevel
        key = corpus.key()
        cls.items = [it.model_copy(update={'tickers': key['items'][i]['tickers']})
                     for i, it in corpus.all_items().items()]
        seeds = key['seed_themes']['glp1']['seed_texts']
        texts = sorted({item_text(i, DEFAULTS.embed) for i in cls.items} - {''} | set(seeds))
        vecs = FastEmbedder(DEFAULTS.embed).embed(texts)
        cls.embedder = _CachedEmbedder(dict(zip(texts, vecs)), DEFAULTS.embed.dim)
        seed = np.mean([v / np.linalg.norm(v) for v in cls.embedder.embed(seeds)], axis=0)
        cls.glp1_seed = (seed / np.linalg.norm(seed)).tolist()
        slots = corpus._json('llm_slots.json')['theme_name']   # pylint: disable=protected-access
        cls.slots = {s.get('theme', 'default'): s for s in slots}

    def setUp(self):
        super().setUp()
        self.vectors = VectorStore(self.qdrant, DEFAULTS.embed.dim, prefix=self.qprefix)
        self.vectors.ensure_collections()
        seeded = Theme.model_validate(corpus.key()['seed_themes']['glp1']['theme'])
        insert_new(self.db, [seeded])
        self.vectors.upsert_theme(GLP1, centroid=self.glp1_seed, seed=self.glp1_seed,
                                  status=seeded.status, last_active=seeded.last_active)
        nuclear = {**self.slots['ai_nuclear'], 'match': 'nuclear'}
        entries = [self.slots['ai_nuclear'], nuclear, self.slots['glp1'], self.slots['default']]
        self.client = FakeLLM({'generate': {'theme_name': entries}})

    def build_pool(self, until: datetime, *, assign: bool = False) -> None:
        items = [i.model_copy(update={'linked_at': i.fetched_at}) for i in self.items
                 if i.published_at < until]
        save_items(self.db, items)
        while embed_pending(self.db, DEFAULTS, self.embedder, self.vectors).saved:
            pass
        while (res := cluster_pending(self.db, DEFAULTS, self.vectors)).saved:
            self.assertTrue(res.ok, res.errors)
        for story in find(self.db, Story, {'merged_into': None, 'assigned_at': None}):
            theme_id = self.assign_stand_in(story) if assign else None
            set_fields(self.db, Story, {'story_id': story.story_id}, assigned_at=until,
                       primary_theme_id=theme_id)

    def assign_stand_in(self, story: Story) -> str | None:
        own = [i.item_id for i in find(self.db, Item, {'story_id': story.story_id})
               if not i.retweeted_id]
        vecs = list(self.vectors.item_vectors(own).values())
        if not vecs:
            return None
        mean = np.mean(vecs, axis=0)
        hits = self.vectors.search_themes((mean / np.linalg.norm(mean)).tolist(), limit=1,
                                          score_threshold=ASSIGN_MIN)
        return hits[0].key if hits else None

    def planted(self, story_ids, theme_ref):
        key = corpus.key()
        out = set()
        for sid in story_ids:
            refs = {key['items'][i.item_id]['theme'] for i in find(self.db, Item, {'story_id': sid})}
            if theme_ref in refs:
                out.add(sid)
        return out

    def discover(self, now: datetime):
        res = run_discover_round(self.db, UNHURRIED, self.vectors, self.client, now=now)
        self.assertTrue(res.ok, res.errors)
        return res

    def check_rising_theme(self, res) -> Theme:
        expected = self.slots['ai_nuclear']['output']
        self.assertEqual(len(res.created), 1, res)
        theme = get(self.db, Theme, theme_id=res.created[0])
        self.assertEqual((theme.name_zh, theme.name_en, theme.description),
                         (expected['name_zh'], expected['name_en'], expected['description']))
        self.assertEqual((theme.stage, theme.status), ('nascent', 'active'))
        members = [s.story_id for s in find(self.db, Story, {'primary_theme_id': theme.theme_id})]
        nuclear = self.planted(members, 'ai_nuclear')
        self.assertGreaterEqual(len(nuclear), 4)
        self.assertGreater(len(nuclear), 0.6 * len(members))
        on_key = sum(m.weight for m in theme.basket
                     if m.symbol in corpus.key()['themes']['ai_nuclear']['basket'])
        self.assertGreater(on_key, 0.5 * sum(m.weight for m in theme.basket), theme.basket)
        self.assertTrue({'nuclear', 'OKLO', 'SMR', 'reactor', 'reactors'} & set(theme.keywords[:5]),
                        theme.keywords)
        self.assertEqual(GENERIC & {k.lower() for k in theme.keywords}, set(), theme.keywords)
        return theme

    def check_no_new_glp1_theme(self, res) -> None:
        for theme in find(self.db, Theme, {'theme_id': {'$ne': GLP1}}):
            self.assertNotIn('GLP', theme.name_en)
            members = [s.story_id for s in find(self.db, Story, {'primary_theme_id': theme.theme_id})]
            self.assertEqual(self.planted(members, 'glp1'), set(), theme.name_en)
        attached = res.attached.get(GLP1, [])
        self.assertEqual(set(res.attached) - {GLP1}, set())
        if attached:
            self.assertEqual(self.planted(attached, 'glp1'), set(attached))

    def test_rolling_replay_discovers_it_once(self):
        created: dict[datetime, Theme] = {}
        t = START
        while t <= END:
            self.build_pool(t, assign=True)
            res = self.discover(t)
            if res.created:
                created[t] = self.check_rising_theme(res)
            self.check_no_new_glp1_theme(res)
            t += timedelta(hours=2)
        self.assertEqual(len(created), 1, created)
        (when, theme), = created.items()
        self.assertLessEqual(when, END_DAY1)
        self.assertEqual(len(find(self.db, Theme, {})), 2)
        live = [s.story_id for s in find(self.db, Story, {'merged_into': None})]
        nuclear = self.planted(live, 'ai_nuclear')
        self.assertTrue(nuclear)
        self.assertEqual({get(self.db, Story, story_id=s).primary_theme_id for s in nuclear},
                         {theme.theme_id})
        prompt = next(p for _, p in self.client.requests if 'nuclear' in p)
        self.assertIn(GLP1, prompt)
        print(f'\ncorpus: {theme.name_en} created {when:%m-%d %H:%M}: keywords {theme.keywords}, '
              f'basket {[(m.symbol, round(m.weight, 3)) for m in theme.basket]}, '
              f'LLM calls {self.client.calls}')

    def test_end_of_day_one(self):
        self.build_pool(END_DAY1)
        res = self.discover(END_DAY1)
        self.check_rising_theme(res)
        self.check_no_new_glp1_theme(res)
        again = self.discover(END_DAY1)
        self.assertEqual((again.saved, again.created), (0, []))
        print(f'\nday 1: candidates {res.candidates}, rejected {res.rejected}, '
              f'attached {json.dumps(res.attached)}')


if __name__ == '__main__':
    unittest.main()
