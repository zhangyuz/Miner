"""WP8.1: the offline end-to-end corpus is complete, parseable by the real adapters and agrees
with its answer key (``fixtures/wp8.1/key.json``)."""
from __future__ import annotations

import asyncio
import filecmp
import json
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from datetime import date, datetime, timedelta
from functools import cache
from pathlib import Path

from twscrape.models import parse_tweets

from intel.config import DEFAULTS
from intel.contracts import BasketMember, Item, Source, YoutubeVideo
from intel.ingest.news import entries_to_items, parse_feed
from intel.ingest.x import collect_list, tweet_authors, tweet_to_items
from intel.ingest.youtube import parse_channel_feed, video_item
from intel.llm.base import Outcome
from intel.llm.fake import FakeLLM
from intel.llm.schemas import AnnotationOut
from intel.process.tickers import build_dictionary
from intel.scoring.price import (Bar, DAILY_COLLECTION, forward_excess, price_confirmation,
                                 suspect_split)

from _intel_testdb import IntelDbTestCase

HERE = Path(__file__).resolve().parent
CORPUS = HERE / 'fixtures' / 'wp8.1'
GENERATOR = CORPUS / 'generate.py'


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
    for rnd in manifest()['rounds']:
        now = _at(rnd['at'])
        for list_id, rel in rnd['x'].items():
            pages = _json(rel)['pages']
            got = asyncio.run(collect_list(_FakeTimeline(pages), list_id, cursors.get(list_id),
                                           DEFAULTS.x.page_limit))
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
    return {'items': items, 'authors': authors, 'repeat': repeat, 'per_round': dict(per_round)}


@cache
def news_replay() -> dict[str, Item]:
    items: dict[str, Item] = {}
    for rnd in manifest()['rounds']:
        for slug, rel in rnd['rss'].items():
            source = sources()[f'rss:{slug}']
            parsed = parse_feed((CORPUS / rel).read_bytes(), source.url)
            if not parsed.entries:
                continue
            for item in entries_to_items(parsed, source, DEFAULTS.news, _at(rnd['at'])):
                items.setdefault(item.item_id, item)
    return items


@cache
def youtube_replay() -> tuple[dict[str, YoutubeVideo], dict[str, Item]]:
    videos: dict[str, YoutubeVideo] = {}
    transcripts = _json(manifest()['transcripts'])
    for rnd in manifest()['rounds']:
        for channel, rel in rnd['youtube'].items():
            for video in parse_channel_feed((CORPUS / rel).read_bytes(), channel, _at(rnd['at'])):
                videos.setdefault(video.video_id, video)
    items = {}
    for vid, video in videos.items():
        tr = transcripts[vid]
        final = video.model_copy(update={
            'transcript': '\n'.join(s['text'] for s in tr['snippets']),
            'transcript_lang': tr['language_code'], 'transcript_generated': tr['is_generated']})
        item = video_item(final, sources()[f'yt:{video.channel_id}'], video.published_at)
        items[item.item_id] = item
    return videos, items


def all_items() -> dict[str, Item]:
    out = dict(x_replay()['items'])
    out.update(news_replay())
    out.update(youtube_replay()[1])
    return out


@cache
def linker():
    rows = [{'ticker': t, 'name': n} for t, n in
            json.loads((HERE / 'fixtures/wp2.2/universe_snapshot.json').read_text())['rows']]
    extra = _json(manifest()['tickers'])
    names = {r['ticker']: r['name'] for r in rows}
    names.update({r['ticker']: r['name'] for r in extra})
    return build_dictionary([{'ticker': t, 'name': n} for t, n in sorted(names.items())])


def _max_authors_in_window(rows: list[tuple[datetime, str]], minutes: int) -> int:
    rows = sorted(rows)
    best = 0
    for i, (start, _) in enumerate(rows):
        authors = {a for t, a in rows[i:] if t - start < timedelta(minutes=minutes)}
        best = max(best, len(authors))
    return best


class TestGenerator(unittest.TestCase):
    def test_regenerates_identically(self):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run([sys.executable, str(GENERATOR), tmp], check=True)
            fresh = {p.relative_to(tmp) for p in Path(tmp).rglob('*') if p.is_file()}
            committed = {p.relative_to(CORPUS) for p in CORPUS.rglob('*')
                         if p.is_file() and p.name != 'generate.py' and '__pycache__' not in p.parts}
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


class TestRawFormats(unittest.TestCase):
    def test_x_pages_parse_and_resume(self):
        replay = x_replay()
        self.assertGreaterEqual(sum(len(_json(rel)['pages']) for r in manifest()['rounds']
                                    for rel in r['x'].values()), 52)
        self.assertEqual({lid: len(v) for lid, v in replay['repeat'].items()},
                         dict.fromkeys(manifest()['rounds'][-1]['x'], 0))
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
        self.assertEqual(replay['authors'], {it['author'] for it in tweets.values()})

    def test_every_round_has_x_activity_somewhere(self):
        """Rounds after the first see new tweets on most rounds (2 h cadence over two days)."""
        active = [r['id'] for r in manifest()['rounds'] if x_replay()['per_round'].get(r['id'])]
        self.assertGreaterEqual(len(active), 20)

    def test_news_parse(self):
        items = news_replay()
        news = {i: it for i, it in key()['items'].items() if it['kind'] == 'news'}
        self.assertEqual(set(items), set(news))
        self.assertGreaterEqual(len(news), 38)
        for item_id, item in items.items():
            k = news[item_id]
            self.assertEqual((item.source_key, item.author, item.published_at, item.lang),
                             (k['feed'], k['author'], _at(k['published_at']), k['lang']), item_id)
            self.assertEqual(item.title, k['title'])
        titles = {it.title for it in items.values()}
        for excluded in key()['excluded_news']:
            self.assertNotIn(excluded['title'], titles)

    def test_youtube_parse(self):
        videos, items = youtube_replay()
        self.assertEqual(len(videos), 3)
        k = {i: it for i, it in key()['items'].items() if it['kind'] == 'video'}
        self.assertEqual(set(items), set(k))
        for item_id, item in items.items():
            self.assertEqual((item.author, item.published_at, item.lang),
                             (k[item_id]['author'], _at(k[item_id]['published_at']), k[item_id]['lang']))
            self.assertGreater(len(item.text), 100)

    def test_sources_are_contracts(self):
        kinds = defaultdict(int)
        for s in sources().values():
            kinds[s.kind] += 1
        self.assertEqual(dict(kinds), {'x_list': 2, 'rss': 5, 'youtube': 2})
        self.assertEqual([s.key for s in sources().values() if s.flash], ['rss:syn_flash'])


class TestKey(unittest.TestCase):
    def test_item_ids_unique_and_keyed(self):
        x, n, y = x_replay()['items'], news_replay(), youtube_replay()[1]
        self.assertFalse(set(x) & set(n) or set(x) & set(y) or set(n) & set(y))
        self.assertEqual(set(all_items()), set(key()['items']))
        self.assertEqual(len(key()['items']), len(x) + len(n) + len(y))

    def test_languages_mixed(self):
        langs = defaultdict(int)
        for it in key()['items'].values():
            langs[it['lang']] += 1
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

    def test_story_and_theme_refs(self):
        k = key()
        for item_id, it in k['items'].items():
            if it['story']:
                self.assertIn(item_id, k['stories'][it['story']]['items'])
                self.assertEqual(it['theme'], k['stories'][it['story']]['theme'])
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
        """Apart from the planted story, no story or noise family reaches the author rule."""
        cfg = DEFAULTS.story
        groups: dict[str, list] = defaultdict(list)
        for it in key()['items'].values():
            group = it['story'] or (f'family:{it["family"]}' if it['family'] else None)
            if group:
                groups[group].append((_at(it['published_at']), it['author']))
        hits = {g for g, rows in groups.items()
                if _max_authors_in_window(rows, cfg.breaking_window_minutes) >= cfg.breaking_min_authors}
        self.assertEqual(hits, {key()['breaking']['story']})
        flash_items = {i for i, it in key()['items'].items() if it.get('flash')}
        self.assertEqual(flash_items - set(key()['stories']['brk_fed_cut']['items']),
                         set(key()['flash_candidates_to_reject']))

    def test_rising_theme_spreads(self):
        k = key()
        theme = k['themes']['ai_nuclear']
        day1 = [k['items'][i] for i in theme['items'] if i in k['items']
                and k['items'][i]['published_at'].startswith(k['days']['day1'])]
        day2 = [k['items'][i] for i in theme['items']
                if k['items'][i]['published_at'].startswith(k['days']['day2'])]
        niche_feed = 'rss:syn_power'
        self.assertTrue(all(it.get('list') == '7000000000000000002' or it.get('feed') == niche_feed
                            for it in day1))
        self.assertGreaterEqual(len({s for s in (it['story'] for it in day1)}), 5)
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
            day = 'day1' if key()['items'][i]['published_at'].startswith(key()['days']['day1']) else 'day2'
            stances[day][llm[i]['stance']] += 1
        self.assertGreater(stances['day1']['bullish'], 0.9 * sum(stances['day1'].values()))
        self.assertGreater(stances['day2']['bearish'], stances['day2']['bullish'])


class TestRecordedLlm(unittest.TestCase):
    def test_annotations_cover_items_and_fit_schema(self):
        llm = _json('llm.json')
        self.assertEqual(set(llm['annotate']), set(key()['items']))
        self.assertEqual(llm['generate'], {})
        for item_id, raw in llm['annotate'].items():
            out = AnnotationOut.model_validate(raw)
            it = key()['items'][item_id]
            self.assertEqual(out.lang, it['lang'], item_id)
            self.assertEqual(sorted({t.symbol for t in out.tickers}), it['tickers_llm'], item_id)
            self.assertTrue(set(it['tickers']) <= set(it['tickers_llm']), item_id)
            if item_id in {b['item_id'] for b in key()['breaking']['burst']}:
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

    def test_slots_documented(self):
        slots = _json('llm_slots.json')
        self.assertEqual({'breaking_confirm', 'theme_name'} - set(slots), set())
        self.assertEqual({t['theme'] for t in slots['theme_name']}, set(key()['themes']))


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
        # ten sessions earlier the rising basket still lagged SPY over 20 days
        early = price_confirmation(self.db, self._basket('ai_nuclear'), '20261124', DEFAULTS.price)
        self.assertLess(early.rs_spy_20d, 0)

    def test_forward_excess_after_the_corpus(self):
        as_of = key()['price_expectations']['as_of']
        for ref, sign in (('ai_nuclear', 1), ('glp1', -1)):
            for horizon in (5, 20):
                fx = forward_excess(self.db, self._basket(ref), as_of, horizon, DEFAULTS.price)
                self.assertTrue(fx.complete, (ref, horizon))
                self.assertGreater(sign * fx.value, 0, (ref, horizon, fx.value))


if __name__ == '__main__':
    unittest.main()
