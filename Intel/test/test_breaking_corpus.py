"""WP3.2 on the WP8.1 corpus: the planted burst (brk_fed_cut) alerts exactly once, at the first round that
sees it (J1); routine flash-wire posts are rejected; a full re-run adds nothing.

Stories come from the answer key's groups (the clustering itself is WP3.1's, tested there), written with
``write_story`` as each round fetches its items. LLM answers are the ``breaking_confirm`` slots of
``llm_slots.json`` adapted to ``BreakingVerdict`` (``title_zh``/``duplicate_of`` added)."""
from __future__ import annotations

import hashlib
import unittest
from collections import defaultdict
from datetime import datetime, timedelta

from intel.config import DEFAULTS
from intel.contracts import Alert, Item, Story, alert_id
from intel.llm.fake import FakeLLM
from intel.process.breaking import BreakingMemory, BreakingVerdict, run_breaking_round
from intel.process.stories import ClusterResult, member, write_story
from intel.store import find, get, insert_new, save_items

from _intel_testdb import IntelDbTestCase
from test_breaking import FakeSender
from test_corpus import _json, all_items, key, manifest, sources

FED_TITLE = '美联储非例行会议紧急降息50基点'


def slot_fixture() -> dict:
    """The corpus slots as FakeLLM fixtures of the real schema (fields the slots lack are added)."""
    entries = []
    for slot in _json('llm_slots.json')['breaking_confirm']:
        out = dict(slot['output'])
        out.setdefault('title_zh', FED_TITLE if slot.get('story') == 'brk_fed_cut' else '例行公告')
        out.setdefault('duplicate_of', None)
        BreakingVerdict.model_validate(out)
        entries.append({'match': slot['match'], 'output': out})
    return {'generate': {'breaking_confirm': entries}}


def group_story(group: str) -> str:
    return 'st_' + hashlib.sha1(('corpus:' + group).encode()).hexdigest()[:12]


class TestBreakingCorpus(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        insert_new(self.db, list(sources().values()))
        self.items = all_items()
        self.group = {i: key()['items'][i]['group'] for i in self.items}
        self.client = FakeLLM(slot_fixture())
        self.sender = FakeSender()

    def replay(self, memory: BreakingMemory) -> dict[str, list]:
        """Every manifest round: store the items fetched by then, write their stories, run a round."""
        stored: set[str] = set()
        by_round: dict[str, list] = defaultdict(list)
        for rnd in manifest()['rounds']:
            now = datetime.fromisoformat(rnd['at'])
            new = [it for i, it in self.items.items() if it.fetched_at <= now and i not in stored]
            touched = sorted({group_story(self.group[it.item_id]) for it in new})
            save_items(self.db, [it.model_copy(update={'story_id': group_story(self.group[it.item_id])})
                                 for it in new])
            stored.update(it.item_id for it in new)
            for sid in touched:
                write_story(self.db, sid, [member(i) for i in find(self.db, Item, {'story_id': sid})])
            res = run_breaking_round(self.db, DEFAULTS, self.client, [self.sender],
                                     ClusterResult(touched=touched), now=now, memory=memory)
            self.assertTrue(res.ok, (rnd['at'], res.errors))
            by_round[rnd['at']] = [res.alerted, res.unconfirmed, res.updated]
        return by_round

    def test_planted_burst_alerts_once(self):
        by_round = self.replay(BreakingMemory())
        fed = group_story(key()['breaking']['story'])
        [alert] = find(self.db, Alert, {})
        self.assertEqual((alert.alert_id, alert.ref_id, alert.status), (alert_id('breaking', fed), fed, 'sent'))
        first_burst = min(datetime.fromisoformat(b['published_at']) for b in key()['breaking']['burst'])
        self.assertEqual(alert.created_at, datetime(2026, 12, 9, 13, 35))       # the first round that sees it
        self.assertLessEqual(alert.created_at - first_burst, timedelta(minutes=5))   # J1
        alerted = [at for at, (a, x, _u) in by_round.items() if a or x]
        self.assertEqual(alerted, ['2026-12-09T13:35:00'])
        self.assertEqual([s.story_id for s in find(self.db, Story, {'breaking': True})], [fed])
        story = get(self.db, Story, story_id=fed)
        self.assertEqual(story.title_zh, FED_TITLE)
        self.assertIsNotNone(story.breaking_confirmed_at)
        self.assertEqual([p.kind for p in self.sender.sent][0], 'alert')
        self.assertEqual(sum(p.kind == 'alert' for p in self.sender.sent), 1)
        self.assertTrue(all(p.story_id == fed for p in self.sender.sent))
        self.assertLessEqual(len(alert.updates), DEFAULTS.breaking.max_updates_per_alert)
        self.assertTrue(any(u.text.startswith('[authors>=6]') for u in alert.updates))  # it grew to 11

        # every routine flash post young enough to be new reached the LLM and was rejected
        slots = {s['item']: s['match'] for s in _json('llm_slots.json')['breaking_confirm'] if 'item' in s}
        prompts = [p for purpose, p in self.client.requests if purpose == 'breaking_confirm']
        age = timedelta(minutes=DEFAULTS.breaking.max_story_age_minutes)
        asked = 0
        for item_id in key()['flash_candidates_to_reject']:
            it = self.items[item_id]
            if it.fetched_at - it.published_at <= age:
                self.assertTrue(any(slots[item_id] in p for p in prompts), item_id)
                asked += 1
        self.assertGreaterEqual(asked, 3)

        # a full re-run (replayed from the first round, so process memory has been pruned: rejected
        # routine posts are asked again, which costs calls but has no side effect) adds no alert, no update
        # and sends nothing
        sent = len(self.sender.sent)
        by_round = self.replay(BreakingMemory())
        self.assertEqual(len(find(self.db, Alert, {})), 1)
        self.assertEqual(len(get(self.db, Alert, alert_id=alert.alert_id).updates), len(alert.updates))
        self.assertTrue(all(not a and not x and not u for a, x, u in by_round.values()))
        self.assertEqual(len(self.sender.sent), sent)

if __name__ == '__main__':
    unittest.main()
