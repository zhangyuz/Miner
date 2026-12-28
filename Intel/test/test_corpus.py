from __future__ import annotations

import asyncio
import filecmp
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from types import SimpleNamespace

from youtube_transcript_api import NoTranscriptFound

from intel.config import DEFAULTS
from intel.contracts import Item, Source, YoutubeVideo
from intel.ingest.news import entries_to_items, parse_feed
from intel.ingest.x import collect_list, tweet_authors, tweet_to_items
from intel.ingest.youtube import (parse_channel_feed, video_item)
from intel.process.tickers import build_dictionary


HERE = Path(__file__).resolve().parent
CORPUS = HERE / 'fixtures' / 'wp8.1'
GENERATOR = CORPUS / 'generate.py'
INPUTS = {'generate.py', 'noise_lines.txt'}
MODELS = Path(os.path.expanduser(DEFAULTS.embed.cache_dir))


def _json(rel: str):
    return json.loads((CORPUS / rel).read_text(encoding='utf-8'))


@cache
def key() -> dict:
    return _json('key.json')


@cache
def manifest() -> dict:
    return _json('manifest.json')


@cache
def sources() -> dict[str, Source]:
    return {s['key']: Source.model_validate(s) for s in _json('sources.json')}


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value)


class _FakeTimeline:
    def __init__(self, pages: list[dict]):
        self.pages = pages

    async def list_timeline_raw(self, list_id: int):
        for page in self.pages:
            yield page


@cache
def x_replay() -> dict:
    items: dict[str, Item] = {}
    authors: set[str] = set()
    per_round: dict[str, int] = defaultdict(int)
    cursors: dict[str, str | None] = {}
    layouts = set()
    for rnd in manifest()['rounds']:
        now = _at(rnd['at'])
        for list_id, rel in rnd['x'].items():
            doc = _json(rel)
            layouts.add((doc['layout']['v2'], doc['layout']['overlap']))
            got = asyncio.run(collect_list(_FakeTimeline(doc['pages']), list_id,
                                           cursors.get(list_id), DEFAULTS.x.page_limit))
            assert got.seen > 0, f'{rel}: empty timeline'
            assert not got.overflow, f'{rel}: page limit reached'
            cursors[list_id] = got.newest
            for tweet in got.new:
                for item in tweet_to_items(tweet, list_id, f'xlist:{list_id}', now):
                    if item.item_id not in items:
                        items[item.item_id] = item
                        per_round[rnd['id']] += 1
                authors.update(a.username for a in tweet_authors(tweet, now))
    last = manifest()['rounds'][-1]
    repeat = {lid: asyncio.run(collect_list(_FakeTimeline(_json(rel)['pages']), lid, cursors[lid],
                                            DEFAULTS.x.page_limit)).new
              for lid, rel in last['x'].items()}
    return {'items': items, 'authors': authors, 'repeat': repeat, 'per_round': dict(per_round),
            'cursors': cursors, 'layouts': layouts}


@cache
def news_replay() -> dict[str, Item]:
    items: dict[str, Item] = {}
    for rnd in manifest()['rounds']:
        for slug, rel in rnd['rss'].items():
            source = sources()[f'rss:{slug}']
            parsed = parse_feed((CORPUS / rel).read_bytes(), source.url)
            for item in entries_to_items(parsed, source, DEFAULTS.news, _at(rnd['at'])):
                items.setdefault(item.item_id, item)
    return items


@cache
def youtube_items() -> dict[str, Item]:
    videos: dict[str, YoutubeVideo] = {}
    transcripts = _json(manifest()['transcripts'])
    for rnd in manifest()['rounds']:
        for channel, rel in rnd['youtube'].items():
            for video in parse_channel_feed((CORPUS / rel).read_bytes(), channel, _at(rnd['at'])):
                videos.setdefault(video.video_id, video)
    items = {}
    for vid, video in videos.items():
        tr = transcripts[vid]
        if tr['snippets'] is not None:
            video = video.model_copy(update={
                'transcript': '\n'.join(s['text'] for s in tr['snippets']),
                'transcript_lang': tr['language_code'], 'transcript_generated': tr['is_generated']})
        item = video_item(video, sources()[f'yt:{video.channel_id}'], video.published_at)
        items[item.item_id] = item
    return items


def all_items() -> dict[str, Item]:
    out = dict(x_replay()['items'])
    out.update(news_replay())
    out.update(youtube_items())
    return out


@cache
def linker():
    rows = [{'ticker': t, 'name': n} for t, n in
            json.loads((HERE / 'fixtures/wp2.2/universe_snapshot.json').read_text())['rows']]
    names = {r['ticker']: r['name'] for r in rows}
    names.update({r['ticker']: r['name'] for r in _json(manifest()['tickers'])})
    return build_dictionary([{'ticker': t, 'name': n} for t, n in sorted(names.items())])


class TestGenerator(unittest.TestCase):
    def test_regenerates_identically(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, str(GENERATOR), tmp], check=True)
            fresh = {p.relative_to(tmp) for p in Path(tmp).rglob('*') if p.is_file()}
            committed = {p.relative_to(CORPUS) for p in CORPUS.rglob('*')
                         if p.is_file() and p.name not in INPUTS and '__pycache__' not in p.parts}
            self.assertEqual(fresh, committed)
            _, mismatch, errors = filecmp.cmpfiles(tmp, CORPUS, [str(p) for p in fresh], shallow=False)
            self.assertEqual((mismatch, errors), ([], []))

    def test_nothing_private(self):
        for s in sources().values():
            kind, ident = s.key.split(':', 1)
            if kind == 'xlist':
                self.assertTrue(ident.startswith('70000000000000000'))
            elif kind == 'yt':
                self.assertTrue(ident.startswith('UCsyn'))
            elif kind == 'rss':
                self.assertIn('.example.com', s.url)
        handles = {it['author'] for it in key()['items'].values() if it['kind'] == 'tweet'}
        self.assertTrue(all(h.startswith('syn_') for h in handles), handles)


class _Transcripts:
    def __init__(self, data: dict):
        self.data = data
        self.now = datetime.min

    def list(self, video_id: str):
        tr = self.data[video_id]
        ready = tr['snippets'] is not None and (tr['available_from'] is None
                                                or _at(tr['available_from']) <= self.now)

        def find_transcript(languages):
            if not ready:
                raise NoTranscriptFound(video_id, languages, None)
            fetched = SimpleNamespace(
                snippets=[SimpleNamespace(text=s['text']) for s in tr['snippets']],
                language_code=tr['language_code'], is_generated=tr['is_generated'])
            return SimpleNamespace(fetch=lambda: fetched)
        return SimpleNamespace(find_transcript=find_transcript)


class TestKey(unittest.TestCase):
    def test_linker_matches_key(self):
        lk = linker()
        wrong = {}
        for item_id, item in all_items().items():
            text = f'{item.title}\n{item.text}' if item.title else item.text
            found = sorted({m.symbol for m in lk.link(text)})
            if found != key()['items'][item_id]['tickers']:
                wrong[item_id] = (found, key()['items'][item_id]['tickers'], text[:90])
        self.assertEqual(wrong, {})


@unittest.skipUnless(any(MODELS.glob('models--*')), f'no embedding model in {MODELS}')
class TestEmbeddingHygiene(unittest.TestCase):
    CENTROID_MIN = 0.55

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('HF_HUB_OFFLINE', '1')
        import numpy as np                            # pylint: disable=import-outside-toplevel
        from intel.process.embed import FastEmbedder, item_text  # pylint: disable=import-outside-toplevel
        items = all_items()
        cls.ids = sorted(items, key=lambda i: (items[i].published_at, i))
        vecs = np.array(FastEmbedder(DEFAULTS.embed).embed(
            [item_text(items[i], DEFAULTS.embed) for i in cls.ids]))
        cls.vecs = vecs / np.linalg.norm(vecs, axis=1, keepdims=True)
        cls.items, cls.np = items, np
        cls.story_of, cls.members = cls._cluster()

    @classmethod
    def _cluster(cls):
        np, items, vecs = cls.np, cls.items, cls.vecs
        window = timedelta(hours=DEFAULTS.story.window_hours)
        index = {i: n for n, i in enumerate(cls.ids)}
        story_of: dict[str, str] = {}
        members: dict[str, list[str]] = defaultdict(list)
        for n, item_id in enumerate(cls.ids):
            item = items[item_id]
            sid = story_of.get(item.retweeted_id) if item.retweeted_id else None
            if sid is None and n:
                sims = vecs[:n] @ vecs[n]
                tried = set()
                for m in np.argsort(-sims):
                    if sims[m] < DEFAULTS.embed.same_story_threshold:
                        break
                    other = cls.ids[m]
                    cand = story_of[other]
                    if cand in tried or abs(items[other].published_at - item.published_at) > window:
                        continue
                    tried.add(cand)
                    times = [items[k].published_at for k in members[cand]] + [item.published_at]
                    if max(times) - min(times) > window:
                        continue
                    distinct = [k for k in members[cand] if items[k].retweeted_id not in members[cand]]
                    centroid = vecs[[index[k] for k in distinct]].sum(0)
                    if float(centroid @ vecs[n]) / float(np.linalg.norm(centroid)) >= cls.CENTROID_MIN:
                        sid = cand
                        break
            sid = sid or item_id
            story_of[item_id] = sid
            members[sid].append(item_id)
        return story_of, members

    def test_glp1_items_nearer_the_seed_than_the_rising_theme(self):
        from intel.process.embed import FastEmbedder  # pylint: disable=import-outside-toplevel
        np = self.np
        seeds = np.array(FastEmbedder(DEFAULTS.embed).embed(key()['seed_themes']['glp1']['seed_texts']))
        seed = (seeds / np.linalg.norm(seeds, axis=1, keepdims=True)).sum(0)
        seed /= np.linalg.norm(seed)
        index = {i: n for n, i in enumerate(self.ids)}
        nuclear = self.vecs[[index[i] for i in key()['themes']['ai_nuclear']['items']]].mean(0)
        nuclear /= np.linalg.norm(nuclear)
        glp1 = self.vecs[[index[i] for i in key()['themes']['glp1']['items']]]
        self.assertGreater(float(np.mean(glp1 @ seed)), float(np.mean(glp1 @ nuclear)) + 0.1)


if __name__ == '__main__':
    unittest.main()
