"""WP7.1 brief / close report lists from intel_theme_metric and intel_call (real-shaped rows)."""
from dataclasses import fields, replace
from datetime import datetime, timedelta

from intel.config import DEFAULTS
from intel.contracts import BasketMember, Call, ThemeMetric
from intel.deliver import email as em
from intel.scoring.daily import mark_scored
from intel.scoring.scores import ScoreInputs, metric_contributions, score_both
from intel.store import find, insert_new, upsert

from _intel_testdb import IntelDbTestCase
from _scoring_kit import hexid, store, theme

CLOSE_NOW = datetime(2026, 12, 10, 22, 30)
PRE_NEXT = datetime(2026, 12, 11, 13, 30)
DAY = datetime(2026, 12, 10)
EMPTY = ScoreInputs(**{f.name: None for f in fields(ScoreInputs)})
RISING = replace(EMPTY, mentions_w=20.0, authors=10.0, new_authors=6.0, diffusion=0.5, diffusion_before=0.2,
                 disagreement=0.8, sentiment=0.6, attn_ratio=2.1, attn_accel=0.6, rs_spy_5d=0.02,
                 rs_spy_20d=0.01, rs_change=0.03, age_days=3.0, reactivated=False, peak_mentions=20.0)
FADING = replace(EMPTY, mentions_w=90.0, authors=40.0, new_authors=2.0, diffusion=0.9, sentiment=0.95,
                 sentiment_extreme=0.9, attn_ratio=0.55, rs_spy_5d=-0.03, rs_spy_20d=-0.01, rs_change=-0.04,
                 age_days=75.0, reactivated=False, peak_mentions=200.0)
QUIET = replace(EMPTY, mentions_w=1.0, authors=1.0, new_authors=0.0, age_days=200.0, reactivated=False)


def metric_row(n: int, x: ScoreInputs, stage: str, ts=DAY) -> ThemeMetric:
    rise, fade = score_both(x, DEFAULTS.scores)
    values = {f.name: getattr(x, f.name) for f in fields(ScoreInputs)
              if f.name not in ('diffusion_before', 'peak_mentions')}
    return ThemeMetric(theme_id=hexid('th', n), period='day', ts=ts, stage=stage, **values,
                       rise_score=rise.value, fade_score=fade.value, contributions=metric_contributions(rise, fade),
                       basket=[BasketMember(symbol=s, weight=0.25) for s in ('CEG', 'OKLO')] if n == 1 else [])


def a_call(n: int, direction: str, created: datetime, **grades) -> Call:
    return Call(theme_id=hexid('th', n), trade_date=created.strftime('%Y%m%d'), as_of=created,
                created_at=created, direction=direction, score=0.6, stage='emerging', reasons=['理由'],
                contributions={'attn_ratio': 0.6}, basket=[BasketMember(symbol='AAA', weight=0.25)], **grades)


class BriefListsTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        first = datetime(2026, 10, 1)
        store(self.db, themes=[theme(1, first, name_zh='核电', basket=(('CEG', 0.25), ('OKLO', 0.25))),
                               theme(2, first, name_zh='减肥药'), theme(3, first, name_zh='安静')])
        mark_scored(self.db, '20261210')

    def rows(self):
        for row in (metric_row(1, RISING, 'emerging'), metric_row(2, FADING, 'fading'),
                    metric_row(3, QUIET, 'mainstream')):
            upsert(self.db, row)

    def test_no_daily_rows_leaves_the_sections_unavailable(self):
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual((brief.themes, brief.rising, brief.fading, brief.calls), (None, None, None, None))

    def test_a_session_scored_only_partway_is_not_shown(self):
        self.rows()
        upsert(self.db, metric_row(2, RISING, 'emerging', ts=DAY + timedelta(days=1)))
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW + timedelta(days=1))
        self.assertEqual((brief.scored_date, [t.name_zh for t in brief.rising]), (DAY.date(), ['核电']))
        mark_scored(self.db, '20261211')
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW + timedelta(days=1))
        self.assertEqual([t.name_zh for t in brief.rising], ['减肥药'])

    def test_the_scored_basket_is_shown_after_the_theme_changed_its_members(self):
        row = metric_row(1, RISING, 'emerging').model_copy(update={'basket': [BasketMember(symbol='VST', weight=0.25)]})
        upsert(self.db, row)
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual(brief.rising[0].tickers, ('VST',))

    def test_members_added_after_scoring_are_not_shown_beside_the_old_score(self):
        upsert(self.db, metric_row(1, RISING, 'emerging').model_copy(update={'basket': []}))
        self.assertEqual(em.collect_close(self.db, DEFAULTS, CLOSE_NOW).rising[0].tickers, ())

    def test_a_catch_up_call_says_when_it_was_made_and_graded_from(self):
        self.rows()
        insert_new(self.db, [a_call(1, 'rise', datetime(2026, 12, 10, 22)).model_copy(update={'trade_date': '20261208'}),
                             a_call(2, 'fade', datetime(2026, 12, 10, 22))])
        calls = find(self.db, Call, {}, sort=[('theme_id', 1)])
        late, same_day = (em.call_line(c, DEFAULTS) for c in em.describe_calls(self.db, calls, DEFAULTS))
        self.assertIn('20261208', late)
        self.assertIn('补算：12月10日生成，自该日收盘起评', late)
        self.assertNotIn('补算', same_day)

    def test_rise_and_fade_lists_with_stage_score_and_top_three_reasons(self):
        self.rows()
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        rising, = brief.rising
        self.assertEqual((rising.theme_id, rising.name_zh, rising.stage, rising.tickers),
                         (hexid('th', 1), '核电', 'emerging', ('CEG', 'OKLO')))
        self.assertAlmostEqual(rising.score, score_both(RISING, DEFAULTS.scores)[0].value)
        self.assertEqual(len(rising.reasons), 3)
        self.assertIn('关注度加速 2.1 倍', [r.text for r in rising.reasons])
        fading, = brief.fading
        self.assertEqual((fading.name_zh, fading.stage), ('减肥药', 'fading'))
        self.assertIn('观点一边倒看多（看多 95%）', [r.text for r in fading.reasons])
        self.assertEqual([t.name_zh for t in brief.themes], ['减肥药', '核电', '安静'])

    def test_lists_are_labelled_with_the_scored_trade_date(self):
        self.rows()
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual(brief.scored_date, DAY.date())
        text = em.render_brief(brief, DEFAULTS).text
        for heading in ('即将上涨（基于 12月10日收盘）', '即将向下（基于 12月10日收盘）', '活跃主题（基于 12月10日收盘）',
                        '判断记录（基于 12月10日收盘）'):
            self.assertIn(heading, text)

    def test_next_close_report_before_scoring_shows_the_previous_session_labelled(self):
        self.rows()
        insert_new(self.db, [a_call(1, 'rise', datetime(2026, 12, 10, 23, 30))])
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW + timedelta(days=1))
        self.assertEqual(brief.scored_date, DAY.date())
        self.assertEqual([t.name_zh for t in brief.rising], ['核电'])
        self.assertEqual([c.trade_date for c in brief.calls], ['20261210'])
        self.assertIn('即将上涨（基于 12月10日收盘）', em.render_brief(brief, DEFAULTS).text)

    def test_premarket_uses_the_previous_after_close_rows(self):
        self.rows()
        upsert(self.db, metric_row(1, RISING, 'emerging', ts=datetime(2026, 12, 9)).model_copy(
            update={'theme_id': hexid('th', 3)}))
        brief = em.collect_premarket(self.db, DEFAULTS, PRE_NEXT)
        self.assertEqual([t.name_zh for t in brief.rising], ['核电'])

    def test_rows_but_nothing_qualifying_render_empty_lists(self):
        upsert(self.db, metric_row(3, QUIET, 'mainstream'))
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual((brief.rising, brief.fading, brief.calls), ((), (), ()))
        rendered = em.render_brief(brief, DEFAULTS)
        for heading in ('即将上涨（基于 12月10日收盘）：\n  无', '即将向下（基于 12月10日收盘）：\n  无',
                        '判断记录（基于 12月10日收盘）：\n  无'):
            self.assertIn(heading, rendered.text)

    def test_calls_created_or_graded_in_the_window(self):
        self.rows()
        start = datetime(2026, 12, 10, 13, 30)
        insert_new(self.db, [
            a_call(1, 'rise', datetime(2026, 12, 10, 22, 0)),
            a_call(2, 'fade', datetime(2026, 12, 1, 22), excess_5d=-0.02, graded_5d_at=start.replace(hour=20)),
            a_call(3, 'rise', datetime(2026, 12, 2, 22)),
        ])
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual([(c.name_zh, c.direction, c.excess_5d) for c in brief.calls],
                         [('核电', 'rise', None), ('减肥药', 'fade', -0.02)])
        rendered = em.render_brief(brief, DEFAULTS)
        self.assertIn('减肥药 · 即将向下', rendered.text)
        self.assertIn('关注度加速 2.1 倍', rendered.text)

    def test_the_days_own_calls_come_first_and_the_ones_left_out_are_counted(self):
        self.rows()
        today, a_day_late = datetime(2026, 12, 10, 22, 0), datetime(2026, 12, 10, 22, 16)
        insert_new(self.db, [a_call(1, 'rise', today), a_call(2, 'fade', today)] + [
            a_call(n, 'rise', datetime(2026, 12, 9, 22, 0)).model_copy(update={'created_at': a_day_late})
            for n in (1, 2, 3)])
        for limit, dates, note in ((3, ['20261210', '20261210', '20261209'], '另有 2 条未列出'),
                                   (5, ['20261210', '20261210', *['20261209'] * 3], '')):
            with self.subTest(limit=limit):
                settings = DEFAULTS.model_copy(update={'email': DEFAULTS.email.model_copy(
                    update={'max_calls': limit})})
                brief = em.collect_close(self.db, settings, CLOSE_NOW)
                self.assertEqual([c.trade_date for c in brief.calls], dates)
                mail = em.render_brief(brief, settings)
                for body in (mail.text, mail.html):
                    self.assertEqual('条未列出' in body, bool(note))
                    self.assertIn(note, body)

    def test_a_call_of_a_session_scored_a_day_late_is_mailed_once(self):
        self.rows()
        previous_session = datetime(2026, 12, 9, 22, 0)
        scored_the_next_evening = datetime(2026, 12, 10, 22, 16)
        insert_new(self.db, [a_call(1, 'rise', previous_session).model_copy(
            update={'created_at': scored_the_next_evening})])
        mail_sent = datetime(2026, 12, 11, 1, 46)
        brief = em.collect_close(self.db, DEFAULTS, mail_sent)
        self.assertEqual([(c.trade_date, bool(c.late)) for c in brief.calls], [('20261209', True)])
        next_evening = em.collect_close(self.db, DEFAULTS, mail_sent + timedelta(days=1))
        self.assertEqual(next_evening.calls, ())

    def test_stale_rows_of_a_merged_theme_are_not_listed(self):
        self.rows()
        upsert(self.db, theme(4, datetime(2026, 10, 1), status='merged', merged_into=hexid('th', 1)))
        upsert(self.db, metric_row(4, FADING, 'fading'))
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual([t.theme_id for t in brief.fading], [hexid('th', 2)])

    def test_call_of_a_merged_theme_shows_the_survivor_name(self):
        self.rows()
        upsert(self.db, theme(4, datetime(2026, 10, 1), status='merged', merged_into=hexid('th', 1)))
        insert_new(self.db, [a_call(4, 'rise', datetime(2026, 12, 10, 22, 0))])
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual([c.name_zh for c in brief.calls], ['核电'])


class BriefOrderTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        first = datetime(2026, 10, 1)
        store(self.db, themes=[theme(n, first, name_zh=f'主题{n}') for n in (1, 2, 3)])
        mark_scored(self.db, '20261210')

    def plain_row(self, n, rise=0.0, mentions_w=None):
        upsert(self.db, ThemeMetric(theme_id=hexid('th', n), period='day', ts=DAY, stage='emerging',
                                    mentions_w=mentions_w, rise_score=rise, fade_score=0.0,
                                    contributions={'rise:attn_ratio': rise}))

    def test_rise_list_best_first_from_the_minimum_score(self):
        floor = DEFAULTS.scores.list_min_score
        self.plain_row(1, rise=floor)
        self.plain_row(2, rise=0.9)
        self.plain_row(3, rise=floor - 0.01)
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual([t.name_zh for t in brief.rising], ['主题2', '主题1'])

    def test_active_list_by_attention_with_unknown_attention_last(self):
        self.plain_row(1, mentions_w=None)
        self.plain_row(2, mentions_w=0.5)
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual([t.name_zh for t in brief.themes], ['主题2', '主题1'])

    def test_calls_of_one_day_newest_first(self):
        self.plain_row(1)
        insert_new(self.db, [a_call(n, 'rise', datetime(2026, 12, 10, 22, minute)) for n, minute in
                             ((1, 0), (2, 10), (3, 5))])
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual([c.name_zh for c in brief.calls], ['主题2', '主题3', '主题1'])

    def test_call_of_a_merge_cycle_has_no_name(self):
        self.plain_row(1)
        upsert(self.db, theme(4, datetime(2026, 10, 1), status='merged', merged_into=hexid('th', 5)))
        upsert(self.db, theme(5, datetime(2026, 10, 1), status='merged', merged_into=hexid('th', 4)))
        insert_new(self.db, [a_call(4, 'rise', datetime(2026, 12, 10, 22, 0))])
        brief = em.collect_close(self.db, DEFAULTS, CLOSE_NOW)
        self.assertEqual([c.name_zh for c in brief.calls], [''])
