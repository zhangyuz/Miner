"""dataminer.intel_read on synthetic data written through intel.store (WP7.3/7.4 read layer)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest import mock

from pymongo.errors import ExecutionTimeout, NetworkTimeout, ServerSelectionTimeoutError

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
        self.assertIsNone(page.next_before)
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
        self.assertEqual(two.next_before, (S.BASE + timedelta(hours=1)).replace(tzinfo=UTC))
        older = ir.latest_items(self.db, before=two.next_before, limit=2)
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
        self.assertIsNone(ir.story_detail(self.db, 'st_ffffffffffff'))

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
        self.assertEqual(([s.story_id for s in brk.stories], [t.theme_id for t in brk.themes]),
                         ([S.ST_INS], [S.TH_INS]))
        empty = ir.ticker_view(self.db, 'ZZZZ')
        self.assertEqual((empty.items, empty.stories, empty.themes), ([], [], []))

    def test_calls_filters(self):
        self.assertEqual([c.trade_date for c in ir.list_calls(self.db)], ['20261210', '20261209', '20261201'])
        self.assertEqual([c.theme_id for c in ir.list_calls(self.db, direction='fade')], [S.TH_INS, S.TH_AI])
        self.assertEqual([c.trade_date for c in ir.list_calls(self.db, theme_id=S.TH_AI, since_date='20261209')],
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
            'since_date': lambda: ir.list_calls(self.db, since_date='2026-12-01'),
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
