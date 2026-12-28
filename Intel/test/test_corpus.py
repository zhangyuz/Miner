from __future__ import annotations

import asyncio
import json
import os
import unittest
from collections import defaultdict
from datetime import datetime
from functools import cache
from pathlib import Path
from types import SimpleNamespace

from youtube_transcript_api import NoTranscriptFound

from intel.contracts import Item, Source, YoutubeVideo
from intel.ingest.news import entries_to_items, parse_feed
from intel.ingest.x import PAGE_LIMIT, collect_list, tweet_authors, tweet_to_items
from intel.ingest.youtube import channel_entries, new_video, video_item
from intel.process.embed import CACHE_DIR_ENV, DEFAULT_CACHE_DIR
from intel.process.tickers import build_dictionary

HERE = Path(__file__).resolve().parent
CORPUS = HERE / 'fixtures' / 'wp8.1'
MODELS = Path(os.environ.get(CACHE_DIR_ENV) or DEFAULT_CACHE_DIR).expanduser()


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

    async def _gql_items(self, _op: str, _kv: dict, toggles):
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
                                           cursors.get(list_id), PAGE_LIMIT))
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
                                            PAGE_LIMIT)).new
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
            for item in entries_to_items(parsed, source, _at(rnd['at'])):
                items.setdefault(item.item_id, item)
    return items


@cache
def youtube_items() -> dict[str, Item]:
    videos: dict[str, YoutubeVideo] = {}
    transcripts = _json(manifest()['transcripts'])
    for rnd in manifest()['rounds']:
        for channel, rel in rnd['youtube'].items():
            for entry in channel_entries((CORPUS / rel).read_bytes()):
                videos.setdefault(entry.yt_videoid, new_video(entry, channel, _at(rnd['at'])))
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


class CorpusTest(unittest.TestCase):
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

    def test_linker_matches_key(self):
        wrong = {}
        for item_id, item in all_items().items():
            found = sorted({m.symbol for m in linker().link(f'{item.title}\n{item.text}')})
            if found != key()['items'][item_id]['tickers']:
                wrong[item_id] = (found, key()['items'][item_id]['tickers'], item.text[:90])
        self.assertEqual(wrong, {})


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


if __name__ == '__main__':
    unittest.main()
