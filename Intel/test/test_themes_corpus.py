"""WP4.1 on the WP8.1 corpus with the real embedding model (optional: needs the cached model, loaded offline).

Stories are the answer key's groups (a planted story, or the noise post a retweet/reply belongs to); the GLP-1
theme is seeded as the key describes (Mongo + Qdrant, centroid = seed = mean of its ``seed_texts``). Round 1
assigns the stories that start before day 2, round 2 the rest. Every GLP-1 story must get the GLP-1 theme and
no other story may get it, with and without the LLM judge."""
import hashlib
import os
import unittest
from collections import defaultdict

from intel.config import DEFAULTS
from intel.contracts import Story, Theme, utcnow
from intel.llm.fake import FakeLLM
from intel.process.stories import member, story_stats
from intel.store import find, insert_new, save_items
from intel.store.vectors import ItemPoint, VectorStore
from intel.themes.assign import mean_vector, run_assign_round

from _intel_testdb import UNHURRIED, IntelDbTestCase
from _intel_testqdrant import IntelQdrantTestCase
from test_corpus import MODELS, all_items, key


def _story_id(group: str) -> str:
    return 'st_' + hashlib.sha1(group.encode()).hexdigest()[:12]


@unittest.skipUnless(any(MODELS.glob('models--*')), f'no embedding model in {MODELS}')
class CorpusAssignTest(IntelDbTestCase, IntelQdrantTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        os.environ.setdefault('HF_HUB_OFFLINE', '1')
        from intel.process.embed import FastEmbedder, item_text  # pylint: disable=import-outside-toplevel
        k = key()
        cls.glp1 = Theme.model_validate(k['seed_themes']['glp1']['theme'])
        cls.groups: dict[str, list] = defaultdict(list)
        cls.theme_of: dict[str, str | None] = {}
        for item_id, item in all_items().items():
            info = k['items'].get(item_id)
            if info is None:
                continue
            group = info['story'] or info['group']
            sid = _story_id(group)
            cls.groups[sid].append(item.model_copy(update={'story_id': sid}))
            cls.theme_of[sid] = info['theme']
        embedder = FastEmbedder(DEFAULTS.embed)
        texts = {i.item_id: item_text(i, DEFAULTS.embed) for g in cls.groups.values() for i in g}
        ids = [i for i, t in texts.items() if t]
        cls.vecs = dict(zip(ids, embedder.embed([texts[i] for i in ids]), strict=True))
        cls.seed = mean_vector(embedder.embed(k['seed_themes']['glp1']['seed_texts']))
        cls.day2 = k['days']['day2']

    def setUp(self):
        super().setUp()
        self.vectors = VectorStore(self.qdrant, DEFAULTS.embed.dim, prefix=self.qprefix)
        self.vectors.ensure_collections()
        insert_new(self.db, [self.glp1])
        self.vectors.upsert_theme(self.glp1.theme_id, centroid=self.seed, seed=self.seed,
                                  status='active', last_active=self.glp1.last_active)

    def add(self, sids):
        now = utcnow()
        for sid in sids:
            items = [i.model_copy(update={'clustered_at': now, 'embedded_at': now, 'linked_at': now})
                     for i in self.groups[sid]]
            save_items(self.db, items)
            self.vectors.upsert_items([ItemPoint(i.item_id, self.vecs[i.item_id], i.published_at,
                                                 i.kind, i.source_key, i.tickers, story_id=sid)
                                       for i in items if i.item_id in self.vecs])
            insert_new(self.db, [Story(story_id=sid, **story_stats(member(i) for i in items))])

    def run_days(self, client):
        first = {sid: min(i.published_at for i in g) for sid, g in self.groups.items()}
        day1 = [sid for sid, t in first.items() if t.date().isoformat() < self.day2]
        results = []
        for batch in (day1, [sid for sid in first if sid not in day1]):
            self.add(batch)
            results.append(run_assign_round(self.db, UNHURRIED, self.vectors, client))
            self.assertTrue(results[-1].ok, results[-1].errors)
        return results

    def check(self):
        glp1 = self.glp1.theme_id
        stories = {s.story_id: s for s in find(self.db, Story, {})}
        self.assertEqual(len(stories), len(self.groups))
        self.assertTrue(all(s.assigned_at for s in stories.values()))
        want = sorted(sid for sid, theme in self.theme_of.items() if theme == 'glp1')
        self.assertEqual(len(want), 6)
        got = sorted(sid for sid, s in stories.items()
                     if s.primary_theme_id == glp1 or glp1 in s.secondary_theme_ids)
        self.assertEqual(got, want)
        self.assertTrue(all(stories[sid].primary_theme_id == glp1 for sid in want))

    def test_glp1_seed_attracts_glp1_stories_only_without_llm(self):
        self.run_days(None)
        self.check()

    def test_glp1_seed_with_a_judge_that_declines(self):
        llm = FakeLLM({'generate': {'theme_assign': [{'match': '', 'output': {'verdicts': []}}]}})
        results = self.run_days(llm)
        self.check()
        self.assertGreater(sum(r.judged for r in results), 0)          # noise near the seed was asked
        self.assertEqual([r.deferred for r in results], [[], []])
        self.assertLessEqual(llm.calls, 2 * DEFAULTS.theme_assign.judge_calls_per_round)


if __name__ == '__main__':
    unittest.main()
