"""WP8.1: the offline end-to-end corpus is complete, parseable by the real adapters and agrees
with its answer key (``fixtures/wp8.1/key.json``)."""
from __future__ import annotations

import asyncio
import filecmp
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import cache
from pathlib import Path
from statistics import fmean
from types import SimpleNamespace

from youtube_transcript_api import NoTranscriptFound

from intel.config import DEFAULTS
from intel.contracts import BasketMember, Item, Source, Theme, YoutubeVideo
from intel.ingest.news import entries_to_items, parse_feed
from intel.ingest.x import collect_list, tweet_authors, tweet_to_items
from intel.ingest.youtube import (SubtitlesNotFound, parse_channel_feed, run_youtube_round,
                                  video_item)
from intel.llm.base import Outcome
from intel.llm.fake import FakeLLM
from intel.llm.schemas import AnnotationOut
from intel.process.tickers import build_dictionary
from intel.scoring.price import (Bar, DAILY_COLLECTION, forward_excess, price_confirmation,
                                 suspect_split)
from intel.store import find, insert_new

from _intel_testdb import IntelDbTestCase

HERE = Path(__file__).resolve().parent
CORPUS = HERE / 'fixtures' / 'wp8.1'
GENERATOR = CORPUS / 'generate.py'
INPUTS = {'generate.py', 'noise_lines.txt'}          # generator inputs, not outputs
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
    """twscrape API stand-in: ``list_timeline_raw`` yields one round's recorded pages."""

    def __init__(self, pages: list[dict]):
        self.pages = pages

    async def list_timeline_raw(self, list_id: int):
        for page in self.pages:
            yield page


@cache
def x_replay() -> dict:
    """Replay every round through the real ``collect_list`` with a cursor, like the collector."""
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
    # A repeated last round (second e2e run) finds nothing new.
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
    """Final video items: transcript when there is one, else the description (no_transcript)."""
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


def _max_authors_in_window(rows: list[tuple[datetime, str]], minutes: int) -> int:
    rows = sorted(rows)
    best = 0
    for i, (start, _) in enumerate(rows):
        authors = {a for t, a in rows[i:] if t - start < timedelta(minutes=minutes)}
        best = max(best, len(authors))
    return best


def _day(item: dict) -> str:
    k = key()['days']
    return 'day1' if item['published_at'].startswith(k['day1']) else \
        'day2' if item['published_at'].startswith(k['day2']) else 'other'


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

    def test_size_budget(self):
        total = sum(p.stat().st_size for p in CORPUS.rglob('*') if p.is_file())
        self.assertLess(total, 3_000_000)

    def test_nothing_private(self):
        """Invented identities only: syn_ handles, 7000... list ids, UCsyn channels, example hosts."""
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

    def test_noise_lines_distinct(self):
        lines = [ln.split('|', 4)[4].strip() for ln in
                 (CORPUS / 'noise_lines.txt').read_text(encoding='utf-8').splitlines()
                 if ln.strip() and not ln.startswith('#')]
        self.assertEqual(len(lines), len(set(lines)))
        self.assertGreaterEqual(len(lines), 300)


class TestRawFormats(unittest.TestCase):
    def test_x_pages_parse_and_resume(self):
        replay = x_replay()
        self.assertEqual({lid: len(v) for lid, v in replay['repeat'].items()},
                         dict.fromkeys(manifest()['rounds'][-1]['x'], 0))
        self.assertEqual({f'xlist:{lid}': c for lid, c in replay['cursors'].items()},
                         key()['x_final_cursors'])
        tweets = {i: it for i, it in key()['items'].items() if it['kind'] == 'tweet'}
        self.assertEqual(set(replay['items']), set(tweets))
        self.assertGreaterEqual(len(tweets), 580)
        self.assertGreaterEqual(len({it['author'] for it in tweets.values()}), 60)
        for item_id, item in replay['items'].items():
            k = tweets[item_id]
            self.assertEqual((item.author, item.published_at, item.lang),
                             (k['author'], _at(k['published_at']), k['lang']), item_id)
            self.assertEqual(item.retweeted_id, k['ref'] if k['role'] == 'retweet' else None)
            self.assertEqual(item.quoted_id, k['ref'] if k['role'] == 'quote' else None)
            self.assertEqual(item.reply_to_id, k['reply_to'])
            if k['reply_to']:
                parent = key()['items'][k['reply_to']]['author']
                self.assertTrue(item.text.startswith(f'@{parent} '), item_id)
        self.assertEqual(replay['authors'], {it['author'] for it in tweets.values()})

    def test_x_layouts_covered(self):
        """Both tweet layouts (legacy and legacy=null) and both overlap placements occur."""
        layouts = x_replay()['layouts']
        self.assertTrue({True, False} <= {v2 for v2, _ in layouts})
        self.assertTrue({'mixed', 'separate'} <= {o for _, o in layouts})

    def test_x_symbols_follow_text(self):
        pages = [p for r in manifest()['rounds'] for rel in r['x'].values() for p in _json(rel)['pages']]
        seen = 0
        for page in pages:
            for entry in page['data']['list']['tweets_timeline']['timeline']['instructions'][0]['entries']:
                result = entry['content'].get('itemContent', {}).get('tweet_results', {}).get('result')
                if not result:
                    continue
                fields = result['legacy'] or result
                tags = [m.group(1) for m in re.finditer(r'\$([A-Za-z][A-Za-z0-9]{0,5})(?![A-Za-z0-9_])',
                                                        fields['full_text'])]
                self.assertEqual([s['text'] for s in fields['entities']['symbols']], tags)
                seen += bool(tags)
        self.assertGreater(seen, 0)

    def test_every_round_has_x_activity_somewhere(self):
        active = [r['id'] for r in manifest()['rounds'] if x_replay()['per_round'].get(r['id'])]
        self.assertGreaterEqual(len(active), 20)

    def test_news_parse(self):
        items = news_replay()
        news = {i: it for i, it in key()['items'].items() if it['kind'] == 'news'}
        self.assertEqual(set(items), set(news))
        self.assertGreaterEqual(len(news), 40)
        for item_id, item in items.items():
            k = news[item_id]
            self.assertEqual((item.source_key, item.author, item.published_at, item.lang),
                             (k['feed'], k['author'], _at(k['published_at']), k['lang']), item_id)
            self.assertEqual(item.title, k['title'])
        titles = {it.title for it in items.values()}
        for excluded in key()['excluded_news']:
            self.assertNotIn(excluded['title'], titles)
        self.assertIn('NVDA', {e['title'] for e in key()['excluded_news']})
        unspaced = [t for t in titles if re.search(r'[一-鿿]', t) and ' ' not in t]
        self.assertGreaterEqual(len(unspaced), 3)

    def test_feed_dates_and_guids_vary(self):
        bodies = ''.join((CORPUS / rel).read_text(encoding='utf-8')
                         for rel in manifest()['rounds'][-1]['rss'].values())
        zones = set(re.findall(r'<pubDate>.* ([+-]\d{4}|GMT)</pubDate>', bodies))
        self.assertTrue({'+0800', '-0500', 'GMT'} <= zones, zones)
        self.assertIn('<guid isPermaLink="false">CBMi', bodies)

    def test_youtube_items(self):
        k = {i: it for i, it in key()['items'].items() if it['kind'] == 'video'}
        items = youtube_items()
        self.assertEqual(set(items), set(k))
        for item_id, item in items.items():
            self.assertEqual((item.author, item.published_at, item.lang),
                             (k[item_id]['author'], _at(k[item_id]['published_at']),
                              k[item_id]['lang']))
        self.assertEqual(sorted(s['status'] for s in key()['youtube'].values()),
                         ['no_transcript', 'transcribed', 'transcribed'])

    def test_sources_are_contracts(self):
        kinds = defaultdict(int)
        for s in sources().values():
            kinds[s.kind] += 1
        self.assertEqual(dict(kinds), {'x_list': 2, 'rss': 5, 'youtube': 2})
        self.assertEqual([s.key for s in sources().values() if s.flash], ['rss:syn_flash'])

    def test_manifest_documents_round_spacing(self):
        notes = manifest()['notes']
        self.assertIn('stale', notes['x_stale'])
        burst = [r['at'] for r in manifest()['rounds'] if '13:3' in r['at'] or '13:4' in r['at']]
        self.assertEqual(len(burst), 3)


class _Transcripts:
    """youtube-transcript-api stand-in serving transcripts.json at the replay clock."""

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


def without_speech(settings):
    """The corpus has no sound: its videos wait for their subtitles, however late."""
    speech = settings.youtube.speech.model_copy(update={'enabled': False})
    return settings.model_copy(update={'youtube': settings.youtube.model_copy(update={'speech': speech})})


class TestYoutubeReplay(IntelDbTestCase):
    def test_states_follow_the_key(self):
        insert_new(self.db, [s for s in sources().values() if s.kind == 'youtube'])
        api = _Transcripts(_json(manifest()['transcripts']))

        def no_subs(video_id, languages):
            raise SubtitlesNotFound('no subtitles')

        first: dict[str, str] = {}
        settings = without_speech(DEFAULTS)
        for rnd in manifest()['rounds']:
            api.now = _at(rnd['at'])
            urls = {DEFAULTS.youtube.feed_url.format(channel_id=c): CORPUS / rel
                    for c, rel in rnd['youtube'].items()}
            run_youtube_round(self.db, settings, feed_fetch=lambda url: urls[url].read_bytes(),
                              transcript_api=api, ytdlp=no_subs, now=api.now)
            for item in find(self.db, Item, {'kind': 'video'}):
                first.setdefault(item.item_id.removeprefix('yt:'), rnd['id'])
        videos = {v.video_id: v for v in find(self.db, YoutubeVideo, {})}
        for vid, state in key()['youtube'].items():
            self.assertEqual(videos[vid].status, state['status'], vid)
            self.assertEqual(first[vid], state['first_round'], vid)
            self.assertEqual(videos[vid].attempts, state['attempts'], vid)
        stored = {i.item_id: i for i in find(self.db, Item, {'kind': 'video'})}
        self.assertEqual({k: (v.text, v.lang) for k, v in stored.items()},
                         {k: (v.text, v.lang) for k, v in youtube_items().items()})


class TestKey(unittest.TestCase):
    def test_item_ids_unique_and_keyed(self):
        x, n, y = x_replay()['items'], news_replay(), youtube_items()
        self.assertFalse(set(x) & set(n) or set(x) & set(y) or set(n) & set(y))
        self.assertEqual(set(all_items()), set(key()['items']))
        self.assertEqual(len(key()['items']), len(x) + len(n) + len(y))

    def test_languages_mixed(self):
        langs = defaultdict(int)
        for it in key()['items'].values():
            langs[it.get('ann_lang', it['lang'])] += 1
        self.assertEqual(set(langs), {'en', 'zh'})
        self.assertGreater(langs['zh'], 0.2 * sum(langs.values()))

    def test_linker_matches_key(self):
        lk = linker()
        wrong = {}
        for item_id, item in all_items().items():
            text = f'{item.title}\n{item.text}' if item.title else item.text
            found = sorted({m.symbol for m in lk.link(text)})
            if found != key()['items'][item_id]['tickers']:
                wrong[item_id] = (found, key()['items'][item_id]['tickers'], text[:90])
        self.assertEqual(wrong, {})

    def test_cashtags_and_names_both_present(self):
        lk = linker()
        sources_seen = set()
        for item in all_items().values():
            sources_seen.update(m.source for m in lk.link(item.text))
        self.assertTrue({'cashtag', 'name'} <= sources_seen, sources_seen)

    def test_universe_lists(self):
        lk = linker()
        self.assertTrue(all(lk.canonical(s) is None for s in key()['not_in_universe']))
        self.assertTrue(all(lk.canonical(s) == s for s in key()['crypto_collisions_in_universe']))

    def test_story_and_theme_refs(self):
        k = key()
        for item_id, it in k['items'].items():
            if it['story']:
                self.assertIn(item_id, k['stories'][it['story']]['items'])
                self.assertEqual(it['theme'], k['stories'][it['story']]['theme'])
                self.assertEqual(it['group'], it['story'])
            self.assertTrue(it['group'], item_id)
        for ref, theme in k['themes'].items():
            self.assertEqual(len(theme['basket']), 5)
            self.assertTrue(set(theme['basket']) <= set(k['universe_extra']))
            linked = {s for i in theme['items'] for s in k['items'][i]['tickers']}
            self.assertEqual(linked, set(theme['basket']), ref)

    def test_breaking_rule(self):
        k = key()['breaking']
        cfg = DEFAULTS.story
        burst = [(_at(b['published_at']), b['author']) for b in k['burst']]
        x_authors = {a for _, a in burst if a.startswith('syn_')}
        self.assertEqual(len(x_authors), 5)
        self.assertLessEqual(max(t for t, _ in burst) - min(t for t, _ in burst), timedelta(minutes=10))
        self.assertGreaterEqual(_max_authors_in_window(burst, cfg.breaking_window_minutes),
                                cfg.breaking_min_authors)
        flash = key()['items'][k['flash_item']]
        self.assertTrue(flash['flash'])
        self.assertEqual(flash['story'], k['story'])
        self.assertTrue(all(key()['items'][b['item_id']]['story'] == k['story'] for b in k['burst']))

    def test_no_other_breaking_bursts(self):
        """Apart from the planted story, no story or noise group reaches the author rule."""
        cfg = DEFAULTS.story
        groups: dict[str, list] = defaultdict(list)
        for it in key()['items'].values():
            groups[it['group']].append((_at(it['published_at']), it['author']))
        hits = {g for g, rows in groups.items()
                if _max_authors_in_window(rows, cfg.breaking_window_minutes) >= cfg.breaking_min_authors}
        self.assertEqual(hits, {key()['breaking']['story']})
        flash_items = {i for i, it in key()['items'].items() if it.get('flash')}
        self.assertEqual(flash_items - set(key()['stories']['brk_fed_cut']['items']),
                         set(key()['flash_candidates_to_reject']))

    def test_rising_theme_spreads(self):
        k = key()
        items = [k['items'][i] for i in k['themes']['ai_nuclear']['items']]
        day1 = [it for it in items if _day(it) == 'day1']
        day2 = [it for it in items if _day(it) == 'day2']
        self.assertTrue(all(it.get('list') == '7000000000000000002' or it.get('feed') == 'rss:syn_power'
                            for it in day1))
        self.assertGreaterEqual(len({it['story'] for it in day1}), 8)    # 5 = discovery minimum
        self.assertGreaterEqual(len({it['author'] for it in day1}), DEFAULTS.theme.min_authors)
        self.assertGreater(len(day2), 1.5 * len(day1))
        self.assertTrue(any(it.get('list') == '7000000000000000001' for it in day2))
        self.assertTrue({'rss:syn_markets', 'rss:syn_cn'} <= {it.get('feed') for it in day2})
        self.assertIn('youtube', {it['source_kind'] for it in day2})

    def test_fading_theme_fades(self):
        by_day = key()['themes']['glp1']['by_day']
        self.assertGreater(by_day['day1']['items'], 3 * by_day['day2']['items'])
        self.assertEqual(by_day['day1']['source_kinds'], ['rss', 'x', 'youtube'])
        stances = defaultdict(lambda: defaultdict(int))
        llm = _json('llm.json')['annotate']
        for i in key()['themes']['glp1']['items']:
            stances[_day(key()['items'][i])][llm[i]['stance']] += 1
        self.assertGreater(stances['day1']['bullish'], 0.9 * sum(stances['day1'].values()))
        self.assertGreater(stances['day2']['bearish'], stances['day2']['bullish'])

    def test_glp1_is_a_seeded_old_theme(self):
        seed = key()['seed_themes']['glp1']
        theme = Theme.model_validate(seed['theme'])
        self.assertEqual(theme.stage, 'crowded')
        self.assertGreaterEqual(_at(key()['days']['day1']) - theme.first_seen, timedelta(days=60))
        self.assertEqual(sorted(m.symbol for m in theme.basket), sorted(key()['themes']['glp1']['basket']))
        self.assertGreaterEqual(len(seed['seed_texts']), 5)
        self.assertNotIn('glp1', [s.get('theme') for s in _json('llm_slots.json')['theme_name']
                                  if not s.get('case')])

    def test_prior_attention(self):
        prior = key()['prior_attention']
        self.assertIn('distinct authors', prior['unit'])
        day1 = key()['themes']['glp1']['by_day']['day1']['authors']
        glp1 = [d['authors'] for d in prior['glp1']]
        nuclear = [d['authors'] for d in prior['ai_nuclear']]
        self.assertEqual((len(glp1), len(nuclear)), (30, 30))
        self.assertLessEqual(max(glp1), day1)
        self.assertGreater(min(glp1), day1 / 3)
        self.assertAlmostEqual(fmean(nuclear), 1.0, delta=0.25)

    def test_search_expectations_hit_their_items(self):
        k = key()
        for exp in k['search']:
            if 'q' not in exp:
                self.assertIn(exp['ticker'], k['themes'][exp['theme']]['basket'])
                continue
            members = (k['stories'][exp['story']]['items'] if exp['story']
                       else k['themes'][exp['theme']]['items'])
            texts = [f'{it.title}\n{it.text}'.lower() for i, it in all_items().items() if i in members]
            self.assertTrue(any(all(w.lower() in t for w in exp['q'].split()) for t in texts), exp)


class TestRecordedLlm(unittest.TestCase):
    def test_annotations_cover_items_and_fit_schema(self):
        llm = _json('llm.json')
        self.assertEqual(set(llm['annotate']), set(key()['items']))
        self.assertEqual(llm['generate'], {})
        burst = {b['item_id'] for b in key()['breaking']['burst']}
        for item_id, raw in llm['annotate'].items():
            out = AnnotationOut.model_validate(raw)
            it = key()['items'][item_id]
            self.assertEqual(out.lang, it.get('ann_lang', it['lang']), item_id)
            self.assertEqual(sorted({t.symbol for t in out.tickers}), it['tickers_llm'], item_id)
            self.assertTrue(set(it['tickers']) <= set(it['tickers_llm']), item_id)
            if item_id in burst:
                self.assertTrue(out.breaking_candidate, item_id)
            elif out.breaking_candidate:
                self.assertEqual(it['story'], key()['breaking']['story'], item_id)

    def test_fake_llm_replays_every_item(self):
        fake = FakeLLM.from_file(CORPUS / 'llm.json')
        items = list(all_items().values())
        for i in range(0, len(items), DEFAULTS.llm.batch_size):
            self.assertEqual(fake.submit_annotations(items[i:i + DEFAULTS.llm.batch_size]).outcome,
                             Outcome.OK)
        results = [r for batch in fake.collect_annotations() for r in batch.results]
        self.assertEqual(len(results), len(items))
        self.assertEqual({r.outcome for r in results}, {Outcome.OK})

    def test_llm_only_hints(self):
        """Some hints the linker cannot see (Chinese names), some it must reject (NVO)."""
        lk = linker()
        extra = {s for it in key()['items'].values() for s in set(it['tickers_llm']) - set(it['tickers'])}
        self.assertIn('NVO', extra)
        self.assertIsNone(lk.canonical('NVO'))
        self.assertTrue(extra - {'NVO'})
        self.assertTrue(all(lk.canonical(s) == s for s in extra - {'NVO'}))

    def test_slots_for_every_purpose(self):
        slots = _json('llm_slots.json')
        purposes = set(type(DEFAULTS.llm.models).model_fields) - {'annotate'}
        self.assertEqual(purposes - set(slots), set())
        corpus_text = '\n'.join(f'{it.title}\n{it.text}' for it in all_items().values())
        for purpose in purposes:
            entries = slots[purpose]
            self.assertEqual(sum(1 for e in entries if e.get('default')), 1, purpose)
            for entry in entries:
                if entry.get('default') or purpose == 'brief':
                    continue
                self.assertGreaterEqual(len(entry['match']), 5, entry)
                self.assertIn(entry['match'], corpus_text, entry)


class TestBars(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = [json.loads(line) for line in
                    (CORPUS / manifest()['bars']).read_text().splitlines()]

    def test_no_gaps_on_trading_days(self):
        holidays = {date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26),
                    date(2026, 12, 25), date(2027, 1, 1)}
        by_sym = defaultdict(list)
        for d in self.docs:
            by_sym[d['ticker']].append(datetime.strptime(d['trade_date'][:10], '%Y,%m,%d').date())
        first, last = min(min(v) for v in by_sym.values()), max(max(v) for v in by_sym.values())
        expected, day = [], first
        while day <= last:
            if day.weekday() < 5 and day not in holidays:
                expected.append(day)
            day += timedelta(days=1)
        symbols = {s for t in key()['themes'].values() for s in t['basket']} | {'SPY'}
        self.assertEqual(set(by_sym), symbols)
        for sym, days in by_sym.items():
            self.assertEqual(days, expected, sym)
        day1 = date.fromisoformat(key()['days']['day1'])
        day2 = date.fromisoformat(key()['days']['day2'])
        self.assertGreaterEqual(sum(d < day1 for d in expected), 55)
        self.assertGreaterEqual(sum(d > day2 for d in expected), 20)

    def test_shape_and_no_split_flag(self):
        cfg = DEFAULTS.price
        by_sym = defaultdict(list)
        for d in self.docs:
            self.assertEqual(d['interval'], '1d')
            self.assertLessEqual(d['low'], min(d['open'], d['close']))
            self.assertGreaterEqual(d['high'], max(d['open'], d['close']))
            by_sym[d['ticker']].append(Bar(d['trade_date'][:10].replace(',', ''), d['close'], d['volume']))
        for sym, bars in by_sym.items():
            self.assertFalse(suspect_split(bars, cfg), sym)

    def test_ticker_rows(self):
        rows = _json(manifest()['tickers'])
        self.assertEqual({r['ticker'] for r in rows}, set(key()['universe_extra']))
        self.assertTrue(all({'ticker', 'name', 'sector', 'industry'} <= set(r) for r in rows))


class TestPriceStory(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        docs = [json.loads(line) for line in (CORPUS / manifest()['bars']).read_text().splitlines()]
        self.db[DAILY_COLLECTION].insert_many(docs)

    def _basket(self, ref):
        return [BasketMember(symbol=s, weight=0.2) for s in key()['themes'][ref]['basket']]

    def test_rs_turns_up_for_rising_and_down_for_fading(self):
        as_of = key()['price_expectations']['as_of']
        rising = price_confirmation(self.db, self._basket('ai_nuclear'), as_of, DEFAULTS.price)
        fading = price_confirmation(self.db, self._basket('glp1'), as_of, DEFAULTS.price)
        self.assertEqual(rising.bar_date, as_of)
        self.assertEqual((rising.excluded, fading.excluded), ({}, {}))
        self.assertGreater(rising.rs_spy_5d, 0)
        self.assertGreater(rising.rs_change, 0)
        self.assertGreater(rising.volume_ratio, 1.3)
        self.assertLess(fading.rs_spy_5d, 0)
        self.assertLess(fading.rs_change, 0)
        early = price_confirmation(self.db, self._basket('ai_nuclear'), '20261124', DEFAULTS.price)
        self.assertLess(early.rs_spy_20d, 0)          # ten sessions earlier it still lagged SPY

    def test_forward_excess_matches_key_and_ignores_the_call_day(self):
        exp = key()['price_expectations']
        for ref in ('ai_nuclear', 'glp1'):
            for horizon in (5, 20):
                fx = forward_excess(self.db, self._basket(ref), exp['as_of'], horizon, DEFAULTS.price)
                self.assertTrue(fx.complete, (ref, horizon))
                self.assertEqual(fx.base_date, exp['as_of'])
                self.assertAlmostEqual(fx.value, exp[ref][f'forward_excess_{horizon}d'], places=5)
                self.assertGreater(abs(exp[ref][f'with_call_day_{horizon}d'] - fx.value), 0.02)
        self.assertGreater(exp['ai_nuclear']['forward_excess_5d'], 0)
        self.assertLess(exp['glp1']['forward_excess_5d'], 0)


@unittest.skipUnless(any(MODELS.glob('models--*')), f'no embedding model in {MODELS}')
class TestEmbeddingHygiene(unittest.TestCase):
    """Optional (needs the cached model, loaded offline): cluster every item the way WP3.1 does
    (nearest clustered item >= embed.same_story_threshold within 48 h, then a centroid guard) and
    check that only the planted breaking story, or bursts the key lists, reach the author rule."""

    CENTROID_MIN = 0.55                  # WP3.1 StoryClusterCfg.centroid_min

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

    def test_only_planted_bursts(self):
        cfg = DEFAULTS.story
        allowed = {key()['breaking']['story']} | set(key().get('embedding_bursts_to_reject', []))
        bad = {}
        for sid, mem in self.members.items():
            rows = [(self.items[k].published_at, (self.items[k].author or self.items[k].source_key).lower())
                    for k in mem]
            if _max_authors_in_window(rows, cfg.breaking_window_minutes) >= cfg.breaking_min_authors:
                groups = {key()['items'][k]['group'] for k in mem}
                if not groups <= allowed:
                    bad[sid] = sorted(groups)[:6]
        self.assertEqual(bad, {})

    def test_no_giant_noise_story(self):
        for sid, mem in self.members.items():
            planted = [k for k in mem if key()['items'][k]['story']]
            if not planted:
                self.assertLess(len(mem), 25, [key()['items'][k]['group'] for k in mem][:8])

    def test_breaking_story_holds_together(self):
        brk = key()['stories']['brk_fed_cut']['items']
        burst = [b['item_id'] for b in key()['breaking']['burst']]
        self.assertEqual(len({self.story_of[i] for i in burst}), 1)
        self.assertGreaterEqual(sum(self.story_of[i] == self.story_of[burst[0]] for i in brk),
                                0.8 * len(brk))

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
