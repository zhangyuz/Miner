"""dataminer.intel_read on synthetic data written through intel.store (WP7.3/7.4 read layer)."""
from __future__ import annotations

import inspect
import threading
import time
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from pymongo import MongoClient, monitoring
from pymongo.errors import ExecutionTimeout, NetworkTimeout, ServerSelectionTimeoutError

from intel.contracts import Item
from intel.store import save_items

from _intel_testdb import IntelDbTestCase, test_mongo_uri
from _wp73 import import_safely, load_seed, seed_through_store

ir = import_safely('dataminer.intel_read')
S = load_seed()
UTC = timezone.utc


class IntelReadTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        seed_through_store(self.db, S)

    def test_latest_items_newest_first_and_filters(self):
        page = ir.latest_items(self.db)
        self.assertEqual([i.item_id for i in page.items],
                         ['yt:vid0001', 'rss:feed-a:abc', 'x:1002', 'x:1001', 'x:1003'])
        self.assertIsNone(page.next_cursor)
        self.assertEqual(page.order, 'published_desc')
        first = page.items[0]
        self.assertTrue(first.text_truncated)
        self.assertEqual(len(first.text), ir.limits.TEXT_PREVIEW_CHARS)
        self.assertEqual(first.published_at.tzinfo, UTC)
        self.assertFalse(page.items[1].text_truncated)
        self.assertEqual(page.items[3].ann.summary_zh, '英伟达上调指引，数据中心需求强劲')
        self.assertEqual(page.items[3].ann.tickers[0].symbol, 'NVDA')

        self.assertEqual([i.item_id for i in ir.latest_items(self.db, kind='news').items], ['rss:feed-a:abc'])
        self.assertEqual([i.item_id for i in ir.latest_items(self.db, ticker='$nvda').items], ['x:1002', 'x:1001'])
        self.assertEqual([i.item_id for i in ir.latest_items(self.db, ticker='BRK-B').items], ['rss:feed-a:abc'])
        # since is exclusive; an aware bound is converted to UTC.
        since = (S.BASE + timedelta(minutes=30)).replace(tzinfo=UTC).astimezone(timezone(timedelta(hours=-5)))
        self.assertEqual([i.item_id for i in ir.latest_items(self.db, since=since).items],
                         ['yt:vid0001', 'rss:feed-a:abc'])
        two = ir.latest_items(self.db, limit=2)
        self.assertEqual((two.next_cursor.at, two.next_cursor.item_id),
                         ((S.BASE + timedelta(hours=1)).replace(tzinfo=UTC), 'rss:feed-a:abc'))
        older = ir.latest_items(self.db, before=two.next_cursor.at, before_id=two.next_cursor.item_id, limit=2)
        self.assertEqual([i.item_id for i in older.items], ['x:1002', 'x:1001'])

    def test_stories_and_detail(self):
        self.assertEqual([s.story_id for s in ir.list_stories(self.db)], [S.ST_AI, S.ST_INS, S.ST_LOOSE])
        self.assertEqual([s.story_id for s in ir.list_stories(self.db, ticker='amd')], [S.ST_AI])
        self.assertEqual([s.story_id for s in ir.list_stories(self.db, theme_id=S.TH_INS)], [S.ST_AI, S.ST_INS])
        self.assertEqual([s.story_id for s in ir.list_stories(self.db, breaking=True)], [S.ST_AI])
        self.assertEqual([s.story_id for s in ir.list_stories(self.db, since=S.BASE)], [S.ST_AI, S.ST_INS])

        detail = ir.story_detail(self.db, S.ST_AI)
        self.assertEqual(detail.story.title_zh, '英伟达上调指引')
        self.assertEqual([i.item_id for i in detail.items], ['x:1001', 'x:1002', 'yt:vid0001'])
        self.assertFalse(detail.items_truncated)
        self.assertFalse(ir.story_detail(self.db, S.ST_AI, item_limit=3).items_truncated)
        cut = ir.story_detail(self.db, S.ST_AI, item_limit=2)
        self.assertEqual(([i.item_id for i in cut.items], cut.items_truncated), (['x:1001', 'x:1002'], True))
        self.assertIsNone(ir.story_detail(self.db, 'st_ffffffffffff'))

    def test_merged_stories_are_hidden_from_lists_but_resolvable(self):
        self.db.intel_story.insert_one({
            'story_id': 'st_eeeeeeeeeeee', 'first_seen': S.BASE + timedelta(hours=9),
            'last_seen': S.BASE + timedelta(hours=9), 'item_count': 0, 'author_count': 0,
            'source_kinds': [], 'tickers': [], 'merged_into': S.ST_AI})
        self.assertNotIn('st_eeeeeeeeeeee', [s.story_id for s in ir.list_stories(self.db)])
        self.db.intel_story.insert_one({
            'story_id': 'st_dddddddddddd', 'first_seen': S.BASE, 'last_seen': S.BASE, 'item_count': 0,
            'author_count': 0, 'source_kinds': [], 'tickers': [], 'merged_into': 'st_eeeeeeeeeeee'})
        for merged in ('st_eeeeeeeeeeee', 'st_dddddddddddd'):
            with self.subTest(merged):
                detail = ir.story_detail(self.db, merged)
                self.assertEqual((detail.story.story_id, [i.item_id for i in detail.items]),
                                 (S.ST_AI, ['x:1001', 'x:1002', 'yt:vid0001']))

    def test_a_story_whose_survivor_is_gone_or_goes_in_a_circle_is_shown_as_it_is(self):
        empty = {'first_seen': S.BASE, 'last_seen': S.BASE, 'item_count': 0, 'author_count': 0,
                 'source_kinds': [], 'tickers': []}
        self.db.intel_story.insert_many([
            {'story_id': 'st_aaaaaaaaaaa1', 'merged_into': 'st_ffffffffffff', **empty},
            {'story_id': 'st_aaaaaaaaaaa2', 'merged_into': 'st_aaaaaaaaaaa3', **empty},
            {'story_id': 'st_aaaaaaaaaaa3', 'merged_into': 'st_aaaaaaaaaaa2', **empty}])
        self.assertEqual(ir.story_detail(self.db, 'st_aaaaaaaaaaa1').story.story_id, 'st_aaaaaaaaaaa1')
        self.assertIn(ir.story_detail(self.db, 'st_aaaaaaaaaaa2').story.story_id,
                      ('st_aaaaaaaaaaa2', 'st_aaaaaaaaaaa3'))

    def test_defaults_match_the_plan(self):
        def default(fn, name):
            return inspect.signature(fn).parameters[name].default
        self.assertEqual(default(ir.story_detail, 'item_limit'), 100)
        self.assertEqual(default(ir.list_themes, 'limit'), 100)
        self.assertEqual(default(ir.theme_detail, 'metric_limit'), 60)

    def test_themes_and_detail(self):
        self.assertEqual([t.theme_id for t in ir.list_themes(self.db)], [S.TH_AI, S.TH_INS])
        self.assertEqual([t.theme_id for t in ir.list_themes(self.db, status=None)],
                         [S.TH_AI, S.TH_INS, S.TH_OLD, S.TH_DORM])
        self.assertEqual([t.theme_id for t in ir.list_themes(self.db, status=None, stage='dormant')],
                         [S.TH_OLD, S.TH_DORM])
        merged = ir.theme_detail(self.db, S.TH_OLD)
        self.assertEqual((merged.theme.status, merged.theme.merged_into), ('merged', S.TH_AI))

        detail = ir.theme_detail(self.db, S.TH_AI)
        self.assertEqual(detail.theme.basket[0].symbol, 'NVDA')
        self.assertEqual([m.ts.day for m in detail.metrics], [10, 9, 8])
        self.assertEqual(detail.metrics[0].rise_score, 0.72)
        self.assertEqual(detail.metrics[0].contributions, {'attn_accel': 0.3, 'rs_change': 0.2})
        self.assertEqual(detail.lineage[0].op, 'merge_in')
        self.assertEqual([s.story_id for s in detail.stories], [S.ST_AI])
        self.assertEqual([c.trade_date for c in detail.calls], ['20261209', '20261201'])
        hourly = ir.theme_detail(self.db, S.TH_AI, period='hour')
        self.assertEqual([m.ts.hour for m in hourly.metrics], [14])
        self.assertIsNone(ir.theme_detail(self.db, 'th_ffffffffffff'))

    def test_ticker_view(self):
        view = ir.ticker_view(self.db, ' $nvda ')
        self.assertEqual(view.symbol, 'NVDA')
        self.assertEqual([i.item_id for i in view.items], ['x:1002', 'x:1001'])
        self.assertEqual([s.story_id for s in view.stories], [S.ST_AI])
        self.assertEqual([t.theme_id for t in view.themes], [S.TH_AI])
        brk = ir.ticker_view(self.db, 'BRK-B')
        self.assertEqual(brk.symbol, 'BRK.B')            # the form the pipeline stored
        self.assertEqual(([s.story_id for s in brk.stories], [t.theme_id for t in brk.themes]),
                         ([S.ST_INS], [S.TH_INS]))
        # TSM is only in the merged theme's basket: the answer is its survivor, not the merged theme.
        self.assertEqual([t.theme_id for t in ir.ticker_view(self.db, 'tsm').themes], [S.TH_AI])
        empty = ir.ticker_view(self.db, 'ZZZZ')
        self.assertEqual((empty.symbol, empty.items, empty.stories, empty.themes), ('ZZZZ', [], [], []))

    def test_ticker_view_follows_a_merge_chain_without_looping(self):
        self.db.intel_theme.update_one({'theme_id': S.TH_AI}, {'$set': {'status': 'merged', 'merged_into': S.TH_INS}})
        self.assertEqual([t.theme_id for t in ir.ticker_view(self.db, 'TSM').themes], [S.TH_INS])
        self.db.intel_theme.update_one({'theme_id': S.TH_INS}, {'$set': {'status': 'merged', 'merged_into': S.TH_OLD}})
        self.assertEqual(ir.ticker_view(self.db, 'TSM').themes, [])     # a cycle has no survivor

    def test_calls_filters(self):
        self.assertEqual([c.trade_date for c in ir.list_calls(self.db)], ['20261210', '20261209', '20261201'])
        self.assertEqual([c.theme_id for c in ir.list_calls(self.db, direction='fade')], [S.TH_INS, S.TH_AI])
        self.assertEqual([c.trade_date for c in ir.list_calls(self.db, theme_id=S.TH_AI, since_date=date(2026, 12, 9))],
                         ['20261209'])
        graded = ir.list_calls(self.db, theme_id=S.TH_AI, direction='rise')[0]
        self.assertEqual((graded.excess_5d, graded.reasons[0]), (0.031, '关注度加速'))

    def test_search_keyword(self):
        def ids(result):
            return ([i.item_id for i in result.items], [s.story_id for s in result.stories],
                    [t.theme_id for t in result.themes])

        result = ir.search(self.db, 'datacenter', now=S.NOW)
        self.assertEqual(result.mode, 'keyword')
        # The 40-day-old item is outside the default 30-day window.
        self.assertEqual(ids(result), (['yt:vid0001', 'x:1001'], [], [S.TH_AI]))
        self.assertIn('x:1003', ids(ir.search(self.db, 'datacenter', days=60, now=S.NOW))[0])
        self.assertEqual(ids(ir.search(self.db, 'DATACENTER guidance', now=S.NOW)), (['x:1001'], [], []))
        self.assertEqual(ids(ir.search(self.db, '算力', now=S.NOW)), (['x:1002'], [], [S.TH_AI]))
        self.assertEqual(ids(ir.search(self.db, '伯克希尔', now=S.NOW)),
                         (['rss:feed-a:abc'], [S.ST_INS], []))
        # Metacharacters are literal: "(S&P" matches the tweet, ".*" matches nothing.
        self.assertEqual(ids(ir.search(self.db, '(S&P 500)', now=S.NOW))[0], ['x:1002'])
        self.assertEqual(ids(ir.search(self.db, '.*', now=S.NOW)), ([], [], []))
        # A cashtag also matches linked tickers (the news text never says "BRK").
        self.assertEqual(ids(ir.search(self.db, '$BRK.B', now=S.NOW)),
                         (['rss:feed-a:abc'], [S.ST_INS], [S.TH_INS]))
        aware_now = S.NOW.replace(tzinfo=UTC)
        self.assertEqual(ids(ir.search(self.db, 'datacenter', now=aware_now)), ids(result))

    def test_invalid_inputs(self):
        cases = {
            'symbol': lambda: ir.ticker_view(self.db, 'not a symbol'),
            'kind': lambda: ir.latest_items(self.db, kind='podcast'),
            'theme_id': lambda: ir.theme_detail(self.db, 'th_XYZ'),
            'story_id': lambda: ir.story_detail(self.db, '../etc'),
            'period': lambda: ir.theme_detail(self.db, S.TH_AI, period='week'),
            'status': lambda: ir.list_themes(self.db, status='gone'),
            'direction': lambda: ir.list_calls(self.db, direction='up'),
            'since_date': lambda: ir.list_calls(self.db, since_date='20261201'),
            'limit': lambda: ir.latest_items(self.db, limit=0),
            'q': lambda: ir.search(self.db, '   '),
            'days': lambda: ir.search(self.db, 'x', days=1000),
        }
        for field, call in cases.items():
            with self.subTest(field=field), self.assertRaises(ir.InvalidQuery) as ctx:
                call()
            self.assertEqual(ctx.exception.field, field)
        with self.assertRaises(ir.InvalidQuery):
            ir.search(self.db, 'a b c d e f')
        with self.assertRaises(ir.InvalidQuery):
            ir.latest_items(self.db, limit=ir.limits.MAX_LIMIT + 1)

    def _undated_round(self, fetched_at, n=5, prefix='rss:feed-b:'):
        """One RSS round without usable dates: every item shares published_at (= fetch time)."""
        items = [Item(item_id=f'{prefix}{i}', kind='news', source_key='rss:feed-b', published_at=fetched_at,
                      fetched_at=fetched_at, text=f'undated {i}', date_estimated=True) for i in range(n)]
        save_items(self.db, items)
        return [i.item_id for i in items]

    def test_browse_pages_split_a_timestamp_tie(self):
        ids = self._undated_round(S.BASE + timedelta(minutes=45))     # between x:1002 and rss:feed-a:abc
        seen, cursor = [], None
        while True:
            page = ir.latest_items(self.db, limit=2, before=cursor and cursor.at,
                                   before_id=cursor and cursor.item_id)
            seen += [i.item_id for i in page.items]
            cursor = page.next_cursor
            if cursor is None:
                break
        everything = [i.item_id for i in ir.latest_items(self.db, limit=ir.limits.MAX_LIMIT).items]
        self.assertEqual(seen, everything)
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(seen[2:7], sorted(ids, reverse=True))      # tie broken by item_id, newest first
        with self.assertRaises(ir.InvalidQuery) as ctx:
            ir.latest_items(self.db, before_id='x:1')
        self.assertEqual(ctx.exception.field, 'before_id')

    def test_polling_by_fetch_time_sees_late_and_tied_items(self):
        now = S.NOW
        first = ir.items_fetched_since(self.db, fetched_since=S.BASE, limit=3, now=now)
        self.assertEqual(first.order, 'fetched_asc')
        # x:1001 was fetched at BASE+1min, so it is after BASE; the 40-day-old tweet is not.
        self.assertEqual([i.item_id for i in first.items], ['x:1001', 'x:1002', 'rss:feed-a:abc'])
        cursor = first.next_cursor
        # A late arrival: published long ago (outside any `since` window), fetched now; plus a tied round.
        late = Item(item_id='x:2001', kind='tweet', source_key='x:list-synthetic', published_at=S.BASE - timedelta(days=3),
                    fetched_at=now - timedelta(minutes=10), text='late backfill')
        save_items(self.db, [late])
        tied = self._undated_round(now - timedelta(minutes=10), n=3, prefix='rss:feed-c:')
        fresh = self._undated_round(now - timedelta(seconds=5), n=1, prefix='rss:feed-d:')   # not settled yet
        seen = []
        while True:
            page = ir.items_fetched_since(self.db, fetched_since=cursor.at, fetched_since_id=cursor.item_id,
                                          limit=2, now=now)
            seen += [i.item_id for i in page.items]
            if not page.items:
                break
            cursor = page.next_cursor
        self.assertEqual(seen, ['yt:vid0001', *sorted(tied), 'x:2001'])
        self.assertNotIn('x:2001', [i.item_id for i in ir.latest_items(self.db, since=S.BASE).items])
        later = ir.items_fetched_since(self.db, fetched_since=cursor.at, fetched_since_id=cursor.item_id,
                                       now=now + timedelta(minutes=5))
        self.assertEqual([i.item_id for i in later.items], fresh)

    def test_mongo_errors_are_translated(self):
        cases = [(ExecutionTimeout('operation exceeded time limit'), ir.DeadlineExceeded),
                 (ServerSelectionTimeoutError('no servers'), ir.Unavailable),
                 (NetworkTimeout('timed out'), ir.Unavailable)]
        for error, expected in cases:
            db = mock.MagicMock()
            db.__getitem__.return_value.find.side_effect = error
            for name, call in {'items': lambda: ir.latest_items(db), 'themes': lambda: ir.list_themes(db),
                               'theme': lambda: ir.theme_detail(db, S.TH_AI),
                               'search': lambda: ir.search(db, 'x', now=S.NOW)}.items():
                with self.subTest(error=type(error).__name__, call=name), self.assertRaises(expected):
                    call()

    def test_unencodable_inputs_are_invalid(self):
        for q in ('a\x00b', 'x\x07', 'ok \x7fbad', '\x85'):
            with self.subTest(q=repr(q)), self.assertRaises(ir.InvalidQuery) as ctx:
                ir.search(self.db, q, now=S.NOW)
            self.assertEqual(ctx.exception.field, 'q')
        far = datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=5)))     # UTC would be year 0
        for field, call in {'since': lambda: ir.latest_items(self.db, since=far),
                            'before': lambda: ir.latest_items(self.db, before=far),
                            'since ': lambda: ir.list_stories(self.db, since=far),
                            'since  ': lambda: ir.ticker_view(self.db, 'NVDA', since=far),
                            'now': lambda: ir.search(self.db, 'x', now=far)}.items():
            with self.subTest(field=field), self.assertRaises(ir.InvalidQuery) as ctx:
                call()
            self.assertEqual(ctx.exception.field, field.strip())

    def test_empty_database(self):
        self.db.intel_item.drop()
        self.assertEqual(ir.latest_items(self.db).items, [])
        self.assertIsInstance(ir.search(self.db, 'x', now=datetime(2026, 1, 1)).items, list)


class _ReplySizes(monitoring.CommandListener):
    def __init__(self):
        self.largest = 0

    def started(self, event):
        pass

    def succeeded(self, event):
        if event.command_name in ('find', 'aggregate', 'getMore'):
            self.largest = max(self.largest, len(str(event.reply)))

    def failed(self, event):
        pass


class LargeTextTest(IntelDbTestCase):
    """Item lists cut text in MongoDB: a transcript never travels to the reader whole."""

    BIG = '英伟达' * 200_000

    def setUp(self):
        super().setUp()
        base = datetime(2026, 12, 13, 12)
        save_items(self.db, [Item(item_id=f'yt:v{i:04d}', kind='video', source_key='youtube:UCx',
                                  author='ch', published_at=base - timedelta(minutes=i),
                                  fetched_at=base - timedelta(minutes=i), text=self.BIG,
                                  tickers=['NVDA'], story_id='st_0123456789ab')
                             for i in range(5)] + [
            Item(item_id='x:short', kind='tweet', source_key='x:a', author='a',
                 published_at=base - timedelta(hours=1), fetched_at=base - timedelta(hours=1),
                 text='x' * ir.limits.TEXT_PREVIEW_CHARS, tickers=['NVDA'], story_id='st_0123456789ab')])
        self.db.intel_story.insert_one({'story_id': 'st_0123456789ab', 'first_seen': base, 'last_seen': base,
                                        'item_count': 6, 'author_count': 2, 'source_kinds': ['video']})
        self.listener = _ReplySizes()
        client = MongoClient(test_mongo_uri(), event_listeners=[self.listener])
        self.addCleanup(client.close)
        self.watched = client[self.db.name]
        self.now = base + timedelta(minutes=5)

    def test_lists_receive_only_the_preview(self):
        reads = {'latest': lambda: ir.latest_items(self.watched, kind='video').items,
                 'polling': lambda: ir.items_fetched_since(self.watched, fetched_since=datetime(2026, 1, 1),
                                                           now=self.now).items,
                 'story': lambda: ir.story_detail(self.watched, 'st_0123456789ab').items,
                 'ticker': lambda: ir.ticker_view(self.watched, 'NVDA').items,
                 'search': lambda: ir.search(self.watched, 'NVDA', now=self.now).items}
        for name, read in reads.items():
            with self.subTest(read=name):
                self.listener.largest = 0
                items = {i.item_id: i for i in read()}
                video = items['yt:v0000']
                self.assertEqual(video.text, self.BIG[:ir.limits.TEXT_PREVIEW_CHARS])
                self.assertTrue(video.text_truncated)
                self.assertLess(self.listener.largest, 100_000)
                if 'x:short' in items:
                    self.assertFalse(items['x:short'].text_truncated)
                    self.assertEqual(len(items['x:short'].text), ir.limits.TEXT_PREVIEW_CHARS)


class _SlowCursor:
    """Stands in for a pymongo cursor whose documents take a while to arrive."""

    def __init__(self, gauge):
        self.gauge = gauge

    def sort(self, *_):
        return self

    def limit(self, *_):
        return self

    def max_time_ms(self, *_):
        return self

    def __iter__(self):
        with self.gauge['lock']:
            self.gauge['now'] += 1
            self.gauge['peak'] = max(self.gauge['peak'], self.gauge['now'])
        time.sleep(0.05)
        with self.gauge['lock']:
            self.gauge['now'] -= 1
        return iter([])


class ConcurrencyGateTest(IntelDbTestCase):
    """Intel reads share the production MongoDB with the daily chain: at most two queries at once."""

    def test_at_most_two_queries_run_at_once(self):
        gauge = {'lock': threading.Lock(), 'now': 0, 'peak': 0}
        db = mock.MagicMock()
        db.__getitem__.return_value.find.side_effect = lambda *a, **kw: _SlowCursor(gauge)
        errors = []

        def read():
            try:
                ir.search(db, 'nvda', now=S.NOW)
                ir.latest_items(db)
            except Exception as error:  # pylint: disable=broad-exception-caught
                errors.append(error)

        threads = [threading.Thread(target=read) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(gauge['peak'], ir.limits.MAX_CONCURRENT_QUERIES)
        self.assertEqual(ir.limits.MAX_CONCURRENT_QUERIES, 2)

    def test_a_read_that_cannot_get_a_slot_is_busy_and_retryable(self):
        slots = ir._queries.QUERY_SLOTS    # pylint: disable=protected-access
        held = [slots.acquire(timeout=1) for _ in range(ir.limits.MAX_CONCURRENT_QUERIES)]
        self.addCleanup(lambda: [slots.release() for got in held if got])
        with mock.patch.object(ir.limits, 'QUERY_SLOT_WAIT_S', 0.05), self.assertRaises(ir.Busy) as ctx:
            ir.latest_items(self.db)
        self.assertIsInstance(ctx.exception, ir.Unavailable)
