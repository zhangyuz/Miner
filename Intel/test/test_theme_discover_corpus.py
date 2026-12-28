"""WP4.2 on the WP8.1 corpus (optional: needs the cached embedding model, loaded offline, like
``test_corpus.TestEmbeddingHygiene``).

Every corpus item goes through the real ``embed_pending`` and ``cluster_pending`` into test Mongo + test
Qdrant (tickers from the answer key, as the linker would set them); every story is then marked as seen
by assignment with no theme, so the whole corpus is the unassigned pool — glp1 stories included, which
WP4.1 would normally assign to the seeded theme. The FakeLLM answers with the recorded
``llm_slots.json`` ``theme_name`` entries (rising theme, glp1 duplicate, default "not market
relevant").

What this proves: the rising theme is created once and early, its members and keywords, no second glp1
theme, and the seeded glp1 theme offered in the naming prompt. It does *not* prove the duplicate path:
the corpus' glp1 stories never form a gated candidate cluster, so no glp1 answer is asked (the attach
check in ``check_no_new_glp1_theme`` only runs if one is). Attaching a duplicate — through merges to the
survivor — is covered by ``test_theme_discover`` (``test_duplicate_attaches_to_survivor``,
``test_attach_crash_never_leaves_stale_payload``, ``test_nearest_follows_merges_to_survivor``)."""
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
ASSIGN_MIN = 0.6           # assignment stand-in only (WP4.1 owns the real threshold)


GENERIC = {'behind', 'first', 'firm', 'plan', 'signed', 'said', 'says', 'report', 'year'}


class _CachedEmbedder:
    """The real model's vectors, computed once per class for every corpus text."""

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
        # The slot's own match ("HALEU") names one story that a young cluster may not hold yet, and a
        # real model names the theme from any of its stories: the same answer is also given for a
        # prompt saying "nuclear" (lower case; the theme's own name in <existing_themes> is
        # capitalised, so later prompts about other clusters do not match).
        nuclear = {**self.slots['ai_nuclear'], 'match': 'nuclear'}
        entries = [self.slots['ai_nuclear'], nuclear, self.slots['glp1'], self.slots['default']]
        self.client = FakeLLM({'generate': {'theme_name': entries}})

    def build_pool(self, until: datetime, *, assign: bool = False) -> None:
        """Items published before ``until`` → embedded → stories; stories not seen by assignment
        yet are marked seen (``assign``: by the stand-in below, else all left unassigned)."""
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
        """A crude stand-in for WP4.1: the nearest theme whose centroid is within ASSIGN_MIN of the
        story's mean item vector (non-retweets)."""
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
        """Stories of ``story_ids`` holding an item of the planted theme ``theme_ref``."""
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
        # Members as created. The earliest cluster the 2-hourly replay sees (day 1, 12:00) holds 4
        # ai_nuclear stories and 2 generic stock posts (aerospace engines) at cohesion 0.69 — the
        # model gets no say over membership (plan: known gap), so require a clear majority only.
        members = [s.story_id for s in find(self.db, Story, {'primary_theme_id': theme.theme_id})]
        nuclear = self.planted(members, 'ai_nuclear')
        self.assertGreaterEqual(len(nuclear), 4)
        self.assertGreater(len(nuclear), 0.6 * len(members))
        on_key = sum(m.weight for m in theme.basket
                     if m.symbol in corpus.key()['themes']['ai_nuclear']['basket'])
        self.assertGreater(on_key, 0.5 * sum(m.weight for m in theme.basket), theme.basket)
        # keywords name the narrative, not newswire filler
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
        if attached:          # proposed: attached to the seeded theme, and only glp1 stories
            self.assertEqual(self.planted(attached, 'glp1'), set(attached))

    def test_rolling_replay_discovers_it_once(self):
        """Every 2 h over both days, as scheduled, with a stand-in assignment between rounds: the
        rising theme is created once, on day 1, and every live ai_nuclear story ends up in it
        (WP3.1 folds the theme's stories into fewer, bigger ones on day 2)."""
        created: dict[datetime, Theme] = {}
        t = START
        while t <= END:
            self.build_pool(t, assign=True)
            res = self.discover(t)
            if res.created:
                created[t] = self.check_rising_theme(res)     # members as created
            self.check_no_new_glp1_theme(res)
            t += timedelta(hours=2)
        self.assertEqual(len(created), 1, created)
        (when, theme), = created.items()
        self.assertLessEqual(when, END_DAY1)
        self.assertEqual(len(find(self.db, Theme, {})), 2)          # glp1 + the rising theme
        live = [s.story_id for s in find(self.db, Story, {'merged_into': None})]
        nuclear = self.planted(live, 'ai_nuclear')
        self.assertTrue(nuclear)
        self.assertEqual({get(self.db, Story, story_id=s).primary_theme_id for s in nuclear},
                         {theme.theme_id})
        prompt = next(p for _, p in self.client.requests if 'nuclear' in p)
        self.assertIn(GLP1, prompt)                                 # offered for the duplicate check
        print(f'\ncorpus: {theme.name_en} created {when:%m-%d %H:%M}: keywords {theme.keywords}, '
              f'basket {[(m.symbol, round(m.weight, 3)) for m in theme.basket]}, '
              f'LLM calls {self.client.calls}')

    def test_end_of_day_one(self):
        """One round over everything of day 1 left unassigned (glp1 included): created once, the
        rerun creates nothing."""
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
