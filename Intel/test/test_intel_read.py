from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta, timezone
from unittest import mock

from pymongo.errors import ExecutionTimeout, NetworkTimeout, ServerSelectionTimeoutError

from intel.contracts import Item
from intel.store import save_items

from _intel_testdb import IntelDbTestCase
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
        self.assertEqual(brk.symbol, 'BRK.B')
        self.assertEqual(([s.story_id for s in brk.stories], [t.theme_id for t in brk.themes]),
                         ([S.ST_INS], [S.TH_INS]))
        self.assertEqual([t.theme_id for t in ir.ticker_view(self.db, 'tsm').themes], [S.TH_AI])
        empty = ir.ticker_view(self.db, 'ZZZZ')
        self.assertEqual((empty.symbol, empty.items, empty.stories, empty.themes), ('ZZZZ', [], [], []))

    def test_calls_filters(self):
        self.assertEqual([c.trade_date for c in ir.list_calls(self.db)], ['20261210', '20261209', '20261201'])
        self.assertEqual([c.theme_id for c in ir.list_calls(self.db, direction='fade')], [S.TH_INS, S.TH_AI])
        self.assertEqual([c.trade_date for c in ir.list_calls(self.db, theme_id=S.TH_AI, since_date=date(2026, 12, 9))],
                         ['20261209'])
        graded = ir.list_calls(self.db, theme_id=S.TH_AI, direction='rise')[0]
        self.assertEqual((graded.excess_5d, graded.reasons[0]), (0.031, '关注度加速'))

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
        items = [Item(item_id=f'{prefix}{i}', kind='news', source_key='rss:feed-b', published_at=fetched_at,
                      fetched_at=fetched_at, text=f'undated {i}', date_estimated=True) for i in range(n)]
        save_items(self.db, items)
        return [i.item_id for i in items]

    def test_browse_pages_split_a_timestamp_tie(self):
        ids = self._undated_round(S.BASE + timedelta(minutes=45))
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
        self.assertEqual(seen[2:7], sorted(ids, reverse=True))
        with self.assertRaises(ir.InvalidQuery) as ctx:
            ir.latest_items(self.db, before_id='x:1')
        self.assertEqual(ctx.exception.field, 'before_id')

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

    def test_empty_database(self):
        self.db.intel_item.drop()
        self.assertEqual(ir.latest_items(self.db).items, [])
        self.assertIsInstance(ir.search(self.db, 'x', now=datetime(2026, 1, 1)).items, list)


class _SlowCursor:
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
