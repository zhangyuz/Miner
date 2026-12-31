from __future__ import annotations

from dataclasses import fields, replace
from datetime import datetime, timedelta

from intel.config import DEFAULTS
from intel.contracts import BasketMember, Call, ThemeMetric
from intel.deliver.brief import Told, collect
from intel.deliver.render import Section, section_text
from intel.scoring.daily import mark_scored
from intel.scoring.scores import ScoreInputs, metric_contributions, score_both
from intel.store import insert_new, upsert

from _intel_testdb import IntelDbTestCase
from _scoring_kit import hexid, store, theme

OPEN, CLOSE = datetime(2026, 12, 10, 13, 30), datetime(2026, 12, 10, 22, 30)
FIRST = datetime(2026, 10, 1)
EMPTY = ScoreInputs(**{f.name: None for f in fields(ScoreInputs)})
RISING = replace(EMPTY, mentions_w=20.0, authors=10.0, new_authors=6.0, diffusion=0.5, diffusion_before=0.2,
                 disagreement=0.8, sentiment=0.6, attn_ratio=2.1, attn_accel=0.6, rs_spy_5d=0.02,
                 rs_spy_20d=0.01, rs_change=0.03, age_days=3.0, reactivated=False, peak_mentions=20.0)
FADING = replace(EMPTY, mentions_w=90.0, authors=40.0, new_authors=2.0, diffusion=0.9, sentiment=0.95,
                 sentiment_extreme=0.9, attn_ratio=0.55, rs_spy_5d=-0.03, rs_spy_20d=-0.01, rs_change=-0.04,
                 age_days=75.0, reactivated=False, peak_mentions=200.0)
QUIET = replace(EMPTY, mentions_w=1.0, authors=1.0, new_authors=0.0, age_days=200.0, reactivated=False)


def metric_row(n: int, x: ScoreInputs, stage: str) -> ThemeMetric:
    rise, fade = score_both(x, DEFAULTS.scores)
    values = {f.name: getattr(x, f.name) for f in fields(ScoreInputs)
              if f.name not in ('diffusion_before', 'peak_mentions')}
    return ThemeMetric(theme_id=hexid('th', n), period='day', ts=datetime(2026, 12, 10), stage=stage, **values,
                       rise_score=rise.value, fade_score=fade.value, contributions=metric_contributions(rise, fade),
                       basket=[BasketMember(symbol=s, weight=0.25) for s in ('CEG', 'OKLO')] if n == 1 else [])


def a_call(n: int, direction: str, day: datetime, **changes) -> Call:
    at = day.replace(hour=22)
    return Call(**{'theme_id': hexid('th', n), 'trade_date': f'{day:%Y%m%d}', 'as_of': at, 'created_at': at,
                   'direction': direction, 'score': 0.6, 'stage': 'emerging', 'reasons': ['理由'],
                   'contributions': {'attn_ratio': 0.6}, 'basket': [BasketMember(symbol='AAA', weight=0.25)],
                   **changes})


class BriefListsTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        store(self.db, themes=[theme(1, FIRST, name_zh='核电'), theme(2, FIRST, name_zh='减肥药'),
                               theme(3, FIRST, name_zh='安静'),
                               theme(4, FIRST, status='merged', merged_into=hexid('th', 1))])
        mark_scored(self.db, '20261210')
        for n, inputs, stage in ((1, RISING, 'emerging'), (2, FADING, 'fading'), (3, QUIET, 'mainstream'),
                                 (4, FADING, 'fading')):
            upsert(self.db, metric_row(n, inputs, stage))

    def test_a_day_without_trading_has_no_scores_of_an_earlier_close(self):
        saturday = collect(self.db, DEFAULTS, Told(), CLOSE, datetime(2026, 12, 13, 3))
        self.assertEqual([(s.heading, s.numbered) for s in saturday], [('热门事件', True), ('视频观点', True), ('附：视频要点', False)])

    def section(self, heading: str, end=CLOSE) -> Section:
        return next(s for s in collect(self.db, DEFAULTS, Told(), OPEN, end) if s.heading == heading)

    def names(self, heading: str, end=CLOSE) -> list[str]:
        return [b.title.split('（')[0] for b in self.section(heading, end).blocks]

    def test_the_lists_show_live_themes_with_stage_score_and_three_reasons(self):
        self.assertEqual([self.names(h) for h in ('即将上涨', '即将向下', '活跃主题')],
                         [['核电'], ['减肥药'], ['减肥药', '核电', '安静']])
        rising, = self.section('即将上涨').blocks
        score = score_both(RISING, DEFAULTS.scores)[0].value
        self.assertEqual((rising.cells, rising.tickers, len(rising.points)), (('升温', f'{score:.2f}'), ('CEG', 'OKLO'), 3))
        self.assertIn('关注度加速 2.1 倍', ''.join(rising.points))
        self.assertIn('观点一边倒看多（看多 95%）', ''.join(self.section('即将向下').blocks[0].points))
        self.assertEqual([(s.columns, s.note) for s in map(self.section, ('即将上涨', '活跃主题'))],
                         [(('主题', '阶段', '分数'), '基于 12月10日收盘'), (('主题', '阶段'), '基于 12月10日收盘')])
        self.assertEqual([b.cells for b in self.section('活跃主题').blocks], [('降温',), ('升温',), ('主流',)])

    def test_every_live_theme_is_listed(self):
        more = range(5, 17)
        store(self.db, themes=[theme(n, FIRST, name_zh=f'主题{n}') for n in more])
        for n in more:
            upsert(self.db, metric_row(n, RISING, 'emerging'))
        self.assertEqual([len(self.names(h)) for h in ('即将上涨', '活跃主题')], [13, 15])

    def test_a_theme_that_just_reaches_the_score_is_listed(self):
        for more, listed in ((0, 1), (0.001, 0)):
            scores = DEFAULTS.scores.model_copy(update={'list_min_score': score_both(RISING, DEFAULTS.scores)[0].value + more})
            sections = collect(self.db, DEFAULTS.model_copy(update={'scores': scores}), Told(), OPEN, CLOSE)
            self.assertEqual([len(s.blocks) for s in sections if s.heading == '即将上涨'], [listed])

    def test_calls_made_or_graded_in_the_window_under_the_name_of_the_live_theme(self):
        insert_new(self.db, [
            a_call(4, 'rise', CLOSE), a_call(3, 'rise', datetime(2026, 12, 2)),
            a_call(2, 'fade', datetime(2026, 12, 1), excess_5d=-0.02, graded_5d_at=OPEN)])
        self.assertEqual(section_text(self.section('判断记录')),
                         ['【判断记录】基于 12月10日收盘',
                          '- 核电 · 判断 即将上涨 · 分数 0.60 · 收盘日 12-10 · 5日超额 — · 20日超额 —',
                          '- 减肥药 · 判断 即将向下 · 分数 0.60 · 收盘日 12-01 · 5日超额 -2.0% · 20日超额 —'])

    def test_every_call_is_listed_and_those_of_the_day_come_first(self):
        insert_new(self.db, [a_call(1, 'rise', CLOSE), a_call(2, 'fade', CLOSE),
                             *(a_call(n, 'rise', datetime(2026, 12, 9), created_at=CLOSE - timedelta(minutes=n)) for n in range(12, 0, -1))])
        blocks = self.section('判断记录').blocks
        self.assertEqual([b.cells[2] for b in blocks], ['12-10'] * 2 + ['12-09'] * 12)
        self.assertEqual([b.title for b in blocks[2:5]], ['核电', '减肥药', '安静'])

    def test_a_call_made_a_day_late_is_listed_once(self):
        insert_new(self.db, [a_call(1, 'rise', datetime(2026, 12, 9), created_at=CLOSE - timedelta(minutes=14))])
        self.assertEqual([(b.title, b.meta) for b in self.section('判断记录').blocks],
                         [('核电', '补算：12月10日生成，自该日收盘起评')])
        sections = collect(self.db, DEFAULTS, Told(), CLOSE, CLOSE + timedelta(days=1))
        self.assertEqual(next(s.blocks for s in sections if s.heading == '判断记录'), ())
