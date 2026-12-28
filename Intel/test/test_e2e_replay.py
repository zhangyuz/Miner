from __future__ import annotations

import importlib.util
from datetime import date, datetime, timedelta
from unittest import TestCase

from _e2e_world import DAY2, FED_TITLE, GLP1, RECEIVER, VIDEO_POINT, World, require_services
from _wp73 import REPO, import_safely, test_mongo_env

import test_corpus as corpus
from intel.contracts import Alert, Call, Item, Period, StageState, Story, Theme, ThemeMetric, YoutubeVideo
from intel.health import STALE_MINUTES
from intel.process.videos import MIN_TRANSCRIPT_CHARS
from intel.store import find, get

NUCLEAR_ZH = 'AI 数据中心核电'
TRADE_DAY = f'{DAY2:%Y%m%d}'
GRADE_DAY = date(2026, 12, 16)


def _load_mcp_test_server():
    spec = importlib.util.spec_from_file_location('mcp_test_server', REPO / 'MinerMCP/test/test_server.py')
    module = importlib.util.module_from_spec(spec)
    with test_mongo_env():
        spec.loader.exec_module(module)
    return module


class TwoDaysTest(TestCase):
    @classmethod
    def setUpClass(cls):
        require_services()
        cls.world = World().open()
        cls.addClassCleanup(cls.world.close)
        world = cls.world
        world.two_days()
        cls.db = world.db
        cls.cursors = {s.key: s.cursor for s in world.x_sources()}
        cls.before = world.footprint()
        world.at(world.now + timedelta(minutes=10))
        world.replay_feeds()
        cls.after = world.footprint()
        world.land_bars(after=world.bars_until, until=f'{GRADE_DAY:%Y%m%d}')
        world.grade(GRADE_DAY)

    def theme(self, name_zh: str) -> Theme:
        found = find(self.db, Theme, {'name_zh': name_zh})
        self.assertEqual(len(found), 1, name_zh)
        return found[0]

    def daily(self, theme_id: str) -> list[ThemeMetric]:
        return find(self.db, ThemeMetric, {'theme_id': theme_id, 'period': Period.DAY.value}, sort=[('ts', 1)])

    def calls(self, theme_id: str, trade_date: str) -> list[Call]:
        return find(self.db, Call, {'theme_id': theme_id, 'trade_date': trade_date})

    def posts(self, channel: str) -> list:
        return [p for p in self.world.posts if p.channel == channel]

    def test_discord_gets_every_brief_and_call_once(self):
        self.assertEqual(len(self.posts('12')), 4)
        self.assertEqual(len(self.posts('15')), len(find(self.db, Call, {})))
        self.assertTrue(self.posts('13') and self.posts('14'))
        texts = [(p.channel, p.text) for p in self.world.posts]
        self.assertEqual(len(texts), len(set(texts)))

    def mails(self, start: str) -> list:
        return [m for m in self.world.mails if m.subject.startswith(start)]

    def test_digests_fill_the_hours_without_another_news_mail(self):
        news = [m for m in self.world.mails if not m.subject.startswith('Intel')]
        digests = [n for n, m in enumerate(news) if m.subject.startswith('新闻速递')]
        self.assertTrue(digests)
        for n in digests:
            self.assertIn('【今日总结】', news[n].text)
            if n:
                self.assertGreaterEqual(news[n].at - news[n - 1].at, timedelta(hours=1))

    def test_every_item_is_stored_once_and_a_second_pass_changes_nothing(self):
        stored = [i.item_id for i in find(self.db, Item, {'item_id': {'$ne': 'x:1'}})]
        self.assertEqual(sorted(stored), sorted(corpus.all_items()))
        self.assertEqual(self.after, self.before)

    def test_collectors_end_where_the_key_says(self):
        key = corpus.key()
        self.assertEqual(self.cursors, key['x_final_cursors'])
        for video, expected in key['youtube'].items():
            state = get(self.db, YoutubeVideo, video_id=video)
            self.assertEqual((state.status, state.attempts), (expected['status'], expected['attempts']), video)

    def test_every_video_with_a_transcript_is_summarized_and_mailed(self):
        videos = find(self.db, YoutubeVideo, {'status': 'transcribed'})
        long_enough = [v for v in videos if len(v.transcript) >= MIN_TRANSCRIPT_CHARS]
        self.assertGreater(len(long_enough), 0)
        briefs = '\n'.join(m.text for m in (*self.mails('盘前简报'), *self.mails('收盘')))
        for video in long_enough:
            self.assertEqual(video.summary_points, [VIDEO_POINT], video.video_id)
            self.assertIn(video.summary_zh, briefs)
        self.assertIn(f'  - {VIDEO_POINT}', briefs)

    def test_every_item_is_embedded_and_linked_to_its_tickers(self):
        items = {i.item_id: i for i in find(self.db, Item, {'item_id': {'$ne': 'x:1'}})}
        self.assertEqual([i.item_id for i in items.values() if i.embedded_at is None or i.ann is None], [])
        wrong = {}
        for item_id, known in corpus.key()['items'].items():
            item = items.get(item_id)
            if item and set(item.tickers) != set(known['tickers']) | {t.symbol for t in item.ann.tickers}:
                wrong[item_id] = (item.tickers, known['tickers'])
        self.assertEqual(wrong, {})

    def test_the_planted_event_breaks_once(self):
        stories = find(self.db, Story, {'breaking': True, 'merged_into': None})
        self.assertEqual([s.title_zh for s in stories], [FED_TITLE])
        alerts = find(self.db, Alert, {'kind': 'breaking'})
        self.assertEqual([(a.status, a.channels) for a in alerts], [('sent', ['email', 'discord'])])
        first = self.mails('【突发】')
        self.assertEqual([m.at for m in first], [datetime(2026, 12, 9, 13, 35)])
        self.assertIn(FED_TITLE, first[0].subject)
        told = [m for m in self.world.mails if m.subject.startswith('【突发')]
        self.assertEqual([p.at for p in self.posts('11')], [m.at for m in told])
        self.assertTrue(all(FED_TITLE in p.text for p in self.posts('11')))

    def test_the_themes_hold_the_planted_stories(self):
        planted = {item_id: item['theme'] for item_id, item in corpus.key()['items'].items()}
        for theme, theme_id, share in (('glp1', GLP1, 1.0), ('ai_nuclear', self.theme(NUCLEAR_ZH).theme_id, 0.6)):
            held = [s.story_id for s in find(self.db, Story, {'primary_theme_id': theme_id, 'merged_into': None})]
            got = [planted.get(i.item_id) for i in find(self.db, Item, {'story_id': {'$in': held}})]
            self.assertGreaterEqual(got.count(theme), 10, theme)
            self.assertGreaterEqual(got.count(theme), share * len(got), theme)

    def test_the_rising_theme(self):
        theme = self.theme(NUCLEAR_ZH)
        self.assertTrue(theme.name_en)
        self.assertEqual(theme.stage, 'emerging')
        self.assertEqual([m.stage for m in self.daily(theme.theme_id)], ['nascent', 'emerging'])
        risen = self.calls(theme.theme_id, TRADE_DAY)
        self.assertEqual([c.direction for c in risen], ['rise'])
        reasons = '；'.join(risen[0].reasons)
        for part in ('阶段变为升温', '相对 SPY 强弱改善', '关注度加速'):
            self.assertIn(part, reasons)

    def test_the_fading_theme(self):
        self.assertEqual([m.stage for m in self.daily(GLP1)], ['crowded', 'fading'])
        self.assertEqual([c.direction for c in self.calls(GLP1, TRADE_DAY)], ['fade'])

    def closes(self, symbol: str) -> dict[str, float]:
        return {''.join(b['trade_date'].split(',')[:3]): b['close'] for b in self.world.bars if b['ticker'] == symbol}

    def test_calls_are_graded_on_the_five_sessions_after_them(self):
        end = f'{GRADE_DAY:%Y%m%d}'

        def ret(symbol):
            closes = self.closes(symbol)
            return closes[end] / closes[TRADE_DAY] - 1

        for theme_id, sign in ((self.theme(NUCLEAR_ZH).theme_id, 1), (GLP1, -1)):
            call, = self.calls(theme_id, TRADE_DAY)
            weight = sum(m.weight for m in call.basket)
            expected = sum(m.weight * ret(m.symbol) for m in call.basket) / weight - ret('SPY')
            self.assertAlmostEqual(call.excess_5d, expected, places=6)
            self.assertGreater(call.excess_5d * sign, 0)
            self.assertIsNone(call.excess_20d)

    def test_the_briefs(self):
        briefs = self.mails('盘前简报') + self.mails('收盘日报')
        self.assertEqual([m.subject for m in briefs], ['盘前简报 · 12月8日 周二', '盘前简报 · 12月9日 周三',
                                                       '收盘日报 · 12月8日 周二', '收盘日报 · 12月9日 周三'])
        report = briefs[-1].text
        for part in (FED_TITLE, '热门事件', '视频观点', '【今日总结】', NUCLEAR_ZH, 'GLP-1 减肥药'):
            self.assertIn(part, report)
        self.assertIn('先看这 1 条', briefs[1].text)
        rising, rest = report.split('【即将上涨】')[1].split('【即将向下】')
        fading = rest.split('活跃主题')[0]
        self.assertIn(NUCLEAR_ZH, rising)
        self.assertIn('GLP-1 减肥药', fading)
        self.assertEqual({tuple(m.to) for m in self.world.mails}, {(RECEIVER,)})

    def test_the_close_report_shows_the_posts_that_broke_the_event(self):
        section = self.mails('收盘日报')[-1].text.split('【突发】')[1].split('【热门事件】')[0]
        burst = [i['item_id'].removeprefix('x:') for i in corpus.key()['breaking']['burst']]
        self.assertTrue(any(i in section for i in burst), section)

    def test_the_api_serves_the_planted_objects(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        router = import_safely('minerservice.api.v1').api_v1_router
        intel_api = import_safely('minerservice.api.v1.intel')
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[intel_api.intel_db] = lambda: self.db
        client = TestClient(app, base_url='http://localhost')

        def fetch(path, **params):
            response = client.get(f'/api/v1/intel{path}', params=params)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        self.check_readers(
            themes=fetch('/themes'), theme=lambda t: fetch(f'/themes/{t}'),
            ticker=lambda s: fetch(f'/ticker/{s}'), calls=fetch('/calls', since_date='2026-12-01'),
            search=lambda q: fetch('/search', q=q))

    def test_the_mcp_tools_serve_the_planted_objects(self):
        server = _load_mcp_test_server()
        service = import_safely('dataminer.market_data').MarketDataService(lambda: self.db)
        app = import_safely('minermcp').create_app(server.settings(), service, intel_db=lambda: self.db)
        with server.ServerThread(app) as base:
            def tool(name, **args):
                result = server.call(base, name, args)
                self.assertFalse(result.is_error, result.content)
                return result.structured_content

            self.check_readers(
                themes=tool('intel_themes'), theme=lambda t: tool('intel_theme', theme_id=t),
                ticker=lambda s: tool('intel_ticker', symbol=s), calls=tool('intel_calls'),
                search=lambda q: tool('intel_search', query=q))

    def check_readers(self, *, themes, theme, ticker, calls, search):
        nuclear = self.theme(NUCLEAR_ZH).theme_id
        ids = {'ai_nuclear': nuclear, 'glp1': GLP1}
        self.assertEqual({t['theme_id'] for t in themes['themes']}, set(ids.values()))
        self.assertEqual(theme(nuclear)['theme']['stage'], 'emerging')
        self.assertIn((GLP1, 'fade', TRADE_DAY),
                      {(c['theme_id'], c['direction'], c['trade_date']) for c in calls['calls']})
        key_items = corpus.key()['items']
        for wanted in corpus.key()['search']:
            with self.subTest(wanted=wanted):
                if 'ticker' in wanted:
                    self.assertIn(ids[wanted['theme']], str(ticker(wanted['ticker'])))
                    continue
                found = search(wanted['q'])
                if wanted['story']:
                    hits = {key_items[i['item_id']]['story'] for i in found['items'] if i['item_id'] in key_items}
                    self.assertIn(wanted['story'], hits)


class OutageTest(TestCase):
    @classmethod
    def setUpClass(cls):
        require_services()

    def setUp(self):
        self.world = World().open()
        self.addCleanup(self.world.close)
        self.rounds = corpus.manifest()['rounds']

    def test_a_rate_limited_llm_leaves_a_backlog_that_the_next_rounds_clear(self):
        world = self.world
        world.collect(self.rounds[0])
        world.llm.rate_limit_after = world.llm.calls
        for rnd in self.rounds[1:4]:
            world.collect(rnd)
        items = find(world.db, Item, {'item_id': {'$ne': 'x:1'}})
        waiting = [i.item_id for i in items if i.ann is None]
        self.assertTrue(waiting)
        self.assertLess(len(waiting), len(items))
        self.assertEqual([i.item_id for i in items if i.embedded_at is None or i.story_id is None], [])
        self.assertEqual([s.name for s in find(world.db, StageState, {}) if s.last_error], [])
        world.llm.rate_limit_after = None
        world.collect(self.rounds[4])
        self.assertEqual(find(world.db, Item, {'ann': None, 'item_id': {'$ne': 'x:1'}}), [])

    def health_mails(self) -> list[str]:
        return [m.subject for m in self.world.mails if m.subject.startswith('Intel')]

    def test_x_down_for_31_minutes_alerts_once_and_recovers_once(self):
        world = self.world
        world.collect(self.rounds[0])
        world.x_down = True
        down_after = STALE_MINUTES['x']
        for minutes in (down_after + 1, down_after + 16):
            world.at(datetime.fromisoformat(self.rounds[0]['at']) + timedelta(minutes=minutes))
            world.everything_but_x()
            world.collect_x()
            world.health_check()
        self.assertEqual(self.health_mails(), ['Intel: x down'])
        world.x_down = False
        for _ in range(2):
            world.at(world.now + timedelta(minutes=10))
            world.everything_but_x()
            world.collect_x()
            world.health_check()
        self.assertEqual(self.health_mails(), ['Intel: x down', 'Intel: x recovered'])
