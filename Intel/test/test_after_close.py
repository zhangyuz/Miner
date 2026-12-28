import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from intel.config import DEFAULTS, LAST_EVENING_RUN, IntelSettings
from intel.contracts import BasketMember, Call, Period, Theme, ThemeMetric
from intel.market_time import day_of, utc_at
from intel.scoring.daily import (NO_BAR_ON_OPEN_DAY, NOT_TRADING_NOTE, PARTIAL_BARS_NOTE, THEME_FAILED, DayScorer,
                                 bar_coverage, close_as_of, mark_scored, run_after_close_round, score_inputs,
                                 scored_dates)
from intel.scoring.lifecycle import PEAK_LOOKBACK_DAYS
from intel.scoring.scores import DIFFUSION_LAG_DAYS
from intel.store import find, get, insert_new, upsert

from _intel_testdb import IntelDbTestCase
from _scoring_kit import hexid, insert_bars, item, store, story, theme, weekdays, x_author

TRADE = '20261210'
AS_OF = datetime(2026, 12, 10, 22)
NOW = datetime(2026, 12, 10, 22, 20)
T1, T2 = hexid('th', 1), hexid('th', 2)
BASKET = (('AAA', 0.25), ('BBB', 0.25))


def bars(db, last=date(2026, 12, 10), first=None, symbols=('SPY', 'AAA', 'BBB')):
    every = [d for d in weekdays(date(2026, 7, 1), 140) if d <= last]
    n = len(every)
    closes = {'SPY': [100 * 1.001 ** i for i in range(n)]}
    for sym in ('AAA', 'BBB'):
        excess = [1.0] * (n - 8) + [1.005 ** k for k in range(1, 9)]
        closes[sym] = [50 * 1.001 ** i * e for i, e in enumerate(excess)]
    for sym in symbols:
        kept = [(d, c) for d, c in zip(every, closes[sym]) if first is None or d >= first]
        insert_bars(db, sym, [d for d, _ in kept], [c for _, c in kept])


def et(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute) + timedelta(hours=5)


def buzz(story_id, n_authors=20, stances=('bullish', 'bearish')):
    out = []
    for a in range(n_authors):
        for h in (3, 12):
            out.append(item(story_id, AS_OF - timedelta(hours=h, minutes=a), f'syn_big{a}',
                            stance=stances[a % len(stances)]))
    return out


def day_rows(db, theme_id=T1):
    return {r.ts: r for r in find(db, ThemeMetric, {'theme_id': theme_id, 'period': Period.DAY.value})}


def called(db):
    return [(c.theme_id, c.direction) for c in find(db, Call, {}, sort=[('theme_id', 1)])]


class AfterCloseTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        bars(self.db)
        first = datetime(2026, 12, 10)
        st = story(1, first, AS_OF, primary=T1)
        store(self.db, themes=[theme(1, first, basket=BASKET)], stories=[st],
              items=[item(None, datetime(2026, 11, 1), 'syn_collector'), *buzz(st.story_id)],
              authors=[x_author(f'syn_big{a}', 500_000) for a in range(20)])

    def test_daily_row_stage_and_theme_stage(self):
        result = run_after_close_round(self.db, DEFAULTS, now=NOW)
        self.assertTrue(result.ok, result.errors)
        row = day_rows(self.db)[datetime(2026, 12, 10)]
        self.assertEqual((row.stage, row.mentions_w, row.authors, row.diffusion), ('emerging', 40.0, 20.0, 1.0))
        self.assertEqual(row.basket, get(self.db, Theme, theme_id=T1).basket)
        self.assertGreater(row.attn_ratio, DEFAULTS.lifecycle.emerging_min_ratio)
        self.assertGreater(row.rs_spy_5d, 0)
        self.assertGreater(row.rs_change, 0)
        self.assertAlmostEqual(row.disagreement, 1.0)
        self.assertEqual(sum(v for k, v in row.contributions.items() if k.startswith('rise:')), row.rise_score)
        self.assertEqual(get(self.db, Theme, theme_id=T1).stage, 'emerging')
        self.assertEqual(result.saved, 1)
        hourly = find(self.db, ThemeMetric, {'theme_id': T1, 'period': 'hour'}, sort=[('ts', -1)], limit=1)
        self.assertEqual(hourly[0].ts, AS_OF - timedelta(hours=1))

    def test_stage_change_into_emerging_makes_one_rise_call(self):
        run_after_close_round(self.db, DEFAULTS, now=NOW)
        call, = find(self.db, Call, {})
        self.assertEqual((call.trade_date, call.direction, call.stage, call.as_of, call.created_at),
                         (TRADE, 'rise', 'emerging', AS_OF, NOW))
        self.assertEqual(call.reasons[0], '阶段变为升温')
        self.assertEqual([(m.symbol, m.weight) for m in call.basket], list(BASKET))
        self.assertEqual(set(call.contributions), set(DEFAULTS.scores.rise_weights))
        self.assertEqual(call.score, day_rows(self.db)[datetime(2026, 12, 10)].rise_score)

    def test_rerun_writes_the_same_row_and_no_new_call(self):
        run_after_close_round(self.db, DEFAULTS, now=NOW)
        before = self.db['intel_theme_metric'].find_one({'period': 'day'}, {'_id': 0})
        self.db['intel_state'].delete_many({})
        run_after_close_round(self.db, DEFAULTS, now=NOW + timedelta(hours=2))
        self.assertEqual(self.db['intel_call'].count_documents({}), 1)
        self.assertEqual(self.db['intel_theme_metric'].find_one({'period': 'day'}, {'_id': 0}), before)

    def test_items_and_bars_after_as_of_change_nothing(self):
        run_after_close_round(self.db, DEFAULTS, now=NOW)
        before = self.db['intel_theme_metric'].find_one({'period': 'day'}, {'_id': 0})
        store(self.db, items=[item(hexid('st', 1), AS_OF, 'syn_late', stance='bullish'),
                              item(hexid('st', 1), AS_OF + timedelta(minutes=30), 'syn_later')])
        insert_bars(self.db, 'AAA', [date(2026, 12, 11)], [500.0])
        insert_bars(self.db, 'SPY', [date(2026, 12, 11)], [1.0])
        DayScorer(self.db, DEFAULTS, TRADE, NOW + timedelta(days=1)).score(get(self.db, Theme, theme_id=T1))
        self.assertEqual(self.db['intel_theme_metric'].find_one({'period': 'day'}, {'_id': 0}), before)

    def test_holiday_after_the_cutoff_scores_nothing_new(self):
        run_after_close_round(self.db, DEFAULTS, now=NOW)
        result = run_after_close_round(self.db, DEFAULTS, now=et(11, 22, 15))
        self.assertEqual((result.skipped, result.saved), ([NOT_TRADING_NOTE], 0))
        self.assertEqual(sorted(day_rows(self.db)), [datetime(2026, 12, 10)])

    def test_run_before_the_after_close_time_scores_nothing_today(self):
        result = run_after_close_round(self.db, DEFAULTS, now=AS_OF - timedelta(minutes=1))
        self.assertEqual(result.skipped, [])
        self.assertNotIn(datetime(2026, 12, 10), day_rows(self.db))
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=AS_OF).skipped, [])
        self.assertIn(datetime(2026, 12, 10), day_rows(self.db))

    def test_score_over_the_threshold_calls_without_a_stage_change(self):
        upsert(self.db, ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 12, 9), stage='emerging',
                                    mentions_w=1.0))
        settings = IntelSettings.model_validate({'calls': {'rise_min_score': 0.01, 'fade_min_score': 0.0}})
        run_after_close_round(self.db, settings, now=NOW)
        call, = find(self.db, Call, {})
        self.assertNotIn('阶段变为升温', call.reasons)

    def test_a_call_on_the_oldest_cooldown_session_cools_a_stage_change_call(self):
        recent = Call(theme_id=T1, trade_date='20261203', as_of=AS_OF - timedelta(days=7), created_at=AS_OF,
                      direction='rise', score=0.6, stage='emerging', reasons=['理由'], contributions={},
                      basket=[BasketMember(symbol='AAA', weight=0.25)])
        insert_new(self.db, [recent])
        stage_only = IntelSettings.model_validate({'calls': {'rise_min_score': 1.0}})
        run_after_close_round(self.db, stage_only, now=NOW)
        self.assertEqual([c.trade_date for c in find(self.db, Call, {})], ['20261203'])
        self.assertEqual(day_rows(self.db)[datetime(2026, 12, 10)].stage, 'emerging')

    def test_a_day_scored_late_does_not_move_the_stage_back(self):
        upsert(self.db, ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 12, 11), stage='crowded'))
        run_after_close_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(day_rows(self.db)[datetime(2026, 12, 10)].stage, 'emerging')
        self.assertEqual(get(self.db, Theme, theme_id=T1).stage, 'nascent')

    def test_the_peak_and_the_earlier_diffusion_come_from_the_days_before(self):
        before = [ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 12, 9) - timedelta(days=n),
                              mentions_w=float(n), diffusion=n / 100) for n in range(PEAK_LOOKBACK_DAYS)]
        today = dict.fromkeys(ThemeMetric.model_fields) | {'mentions_w': 5.0}
        got = score_inputs(today, before)
        self.assertEqual((got.peak_mentions, got.diffusion_before),
                         (PEAK_LOOKBACK_DAYS - 2, (DIFFUSION_LAG_DAYS - 1) / 100))
        self.assertIsNone(score_inputs(today, before[:DIFFUSION_LAG_DAYS - 1]).diffusion_before)
        insert_new(self.db, before)
        got = DayScorer(self.db, DEFAULTS, TRADE, NOW)._previous_rows(get(self.db, Theme, theme_id=T1))
        self.assertEqual([r.mentions_w for r in got[:3]], [0.0, 1.0, 2.0])

    def test_dormant_theme_gets_one_dormant_row(self):
        store(self.db, themes=[theme(2, datetime(2026, 11, 1), status='dormant', stage='mainstream')])
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=NOW).saved, 2)
        row = day_rows(self.db, T2)[datetime(2026, 12, 10)]
        self.assertEqual((row.stage, row.mentions_w, row.rise_score), ('dormant', None, None))
        self.assertAlmostEqual(row.age_days, (AS_OF - datetime(2026, 11, 1)).total_seconds() / 86400)
        self.assertEqual(get(self.db, Theme, theme_id=T2).stage, 'dormant')
        bars(self.db, last=date(2026, 12, 11), first=date(2026, 12, 11))
        run_after_close_round(self.db, DEFAULTS, now=datetime(2026, 12, 11, 22, 30))
        self.assertIn(datetime(2026, 12, 11), day_rows(self.db))
        self.assertNotIn(datetime(2026, 12, 11), day_rows(self.db, T2))

    def test_theme_created_after_as_of_is_not_scored(self):
        store(self.db, themes=[theme(2, AS_OF + timedelta(minutes=10))])
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=NOW).saved, 1)
        self.assertEqual(day_rows(self.db, T2), {})


class EveningTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        bars(self.db, last=date(2026, 12, 9))
        first = datetime(2026, 12, 10)
        st = story(1, first, AS_OF, primary=T1)
        store(self.db, themes=[theme(1, first, basket=BASKET)], stories=[st],
              items=[item(None, datetime(2026, 11, 1), 'syn_collector'), *buzz(st.story_id)],
              authors=[x_author(f'syn_big{a}', 500_000) for a in range(20)])
        upsert(self.db, ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 12, 9), stage='nascent',
                                    mentions_w=1.0))
        mark_scored(self.db, '20261209')

    def test_first_run_before_the_bars_skips_and_a_later_run_scores(self):
        early = run_after_close_round(self.db, DEFAULTS, now=et(10, 17, 15))
        self.assertEqual((early.skipped, early.ok), ([], True))
        self.assertNotIn(datetime(2026, 12, 10), day_rows(self.db))
        bars(self.db, first=date(2026, 12, 10))
        later = run_after_close_round(self.db, DEFAULTS, now=et(10, 18, 45))
        self.assertEqual((scored_dates(self.db)[-1], later.skipped), (TRADE, []))
        self.assertEqual(day_rows(self.db)[datetime(2026, 12, 10)].stage, 'emerging')
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=et(10, 19, 15)).saved, 0)

    def test_partial_basket_bars_wait_for_the_cutoff_then_score_with_a_note(self):
        bars(self.db, first=date(2026, 12, 10), symbols=('SPY', 'AAA'))
        waiting = run_after_close_round(self.db, DEFAULTS, now=et(10, 19, 0))
        self.assertEqual((waiting.skipped, bar_coverage(self.db, TRADE, AS_OF)), ([], 0.5))
        self.assertNotIn(datetime(2026, 12, 10), day_rows(self.db))
        final = run_after_close_round(self.db, DEFAULTS, now=et(10, 21, 45))
        self.assertEqual(final.skipped, [PARTIAL_BARS_NOTE])
        self.assertIn(datetime(2026, 12, 10), day_rows(self.db))

    def test_a_missed_evening_is_caught_up_the_next_run_oldest_first(self):
        bars(self.db, last=date(2026, 12, 10), first=date(2026, 12, 10))
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=et(11, 17, 15)).skipped, [])
        self.assertEqual(scored_dates(self.db), ['20261209', TRADE])
        bars(self.db, last=date(2026, 12, 11), first=date(2026, 12, 11))
        run_after_close_round(self.db, DEFAULTS, now=et(11, 18, 0))
        self.assertEqual(scored_dates(self.db)[-1], '20261211')

    def test_a_missing_benchmark_bar_on_a_day_the_exchange_was_open_is_a_failure_at_the_last_run(self):
        for is_open, errors, skipped in ((True, [NO_BAR_ON_OPEN_DAY], []), (False, [], [NOT_TRADING_NOTE])):
            with self.subTest(is_open=is_open):
                self.db.trade_calendar.delete_many({})
                self.db.trade_calendar.insert_many([
                    {'country': 'us', 'exchange': 'XNYS', 'cal_date': TRADE, 'is_open': is_open},
                    {'country': 'hk', 'exchange': 'XHKG', 'cal_date': TRADE, 'is_open': not is_open}])
                earlier = run_after_close_round(self.db, DEFAULTS, now=et(10, 21, 45))
                self.assertEqual((earlier.errors, earlier.skipped), ([], []))
                last = run_after_close_round(self.db, DEFAULTS, now=et(10, 22, 15))
                self.assertEqual((last.errors, last.skipped), (errors, skipped))


def edt(month_day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 7, month_day, hour, minute) + timedelta(hours=4)


class SummerEveningTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.days = weekdays(date(2026, 3, 2), 95)
        self.july_10 = self.days.index(date(2026, 7, 10))
        self.insert_bars(self.days[:self.july_10])
        as_of = datetime(2026, 7, 10, 21)
        st = story(1, datetime(2026, 7, 10), as_of, primary=T1)
        store(self.db, themes=[theme(1, datetime(2026, 7, 10), basket=BASKET)], stories=[st],
              items=[item(st.story_id, as_of - timedelta(hours=h, minutes=a), f'syn_big{a}')
                     for a in range(10) for h in (2, 9)])
        mark_scored(self.db, '20260709')

    def insert_bars(self, days):
        for sym in ('SPY', 'AAA', 'BBB'):
            insert_bars(self.db, sym, days, [100.0 + self.days.index(d) for d in days])

    def test_the_bars_wait_and_the_session_is_scored_at_its_summer_as_of(self):
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=edt(10, 17, 15)).saved, 0)
        self.insert_bars([date(2026, 7, 10)])
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=edt(10, 18, 45)).saved, 1)
        self.assertEqual(close_as_of('20260710', DEFAULTS), datetime(2026, 7, 10, 21))
        hourly = find(self.db, ThemeMetric, {'theme_id': T1, 'period': 'hour'}, sort=[('ts', -1)], limit=1)
        self.assertEqual(hourly[0].ts, datetime(2026, 7, 10, 20))


class Killed(BaseException):
    pass


class CompletionTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        bars(self.db)
        first = datetime(2026, 12, 10)
        stories = [story(n, first, AS_OF, primary=hexid('th', n)) for n in (1, 2)]
        store(self.db, themes=[theme(n, first, basket=BASKET) for n in (1, 2)], stories=stories,
              items=[item(None, datetime(2026, 11, 1), 'syn_collector'),
                     *(i for st in stories for i in buzz(st.story_id))],
              authors=[x_author(f'syn_big{a}', 500_000) for a in range(20)])

    def test_a_round_killed_halfway_is_scored_again_without_duplicate_calls(self):
        score = DayScorer.score

        def die_on_the_second(day, theme_):
            if theme_.theme_id == T2:
                raise Killed()
            score(day, theme_)
        with patch.object(DayScorer, 'score', die_on_the_second), self.assertRaises(Killed):
            run_after_close_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(sorted(day_rows(self.db)), [datetime(2026, 12, 10)])
        self.assertEqual(scored_dates(self.db), [])
        run_after_close_round(self.db, DEFAULTS, now=NOW + timedelta(minutes=30))
        self.assertEqual((called(self.db), scored_dates(self.db)), ([(T1, 'rise'), (T2, 'rise')], [TRADE]))
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=NOW + timedelta(hours=1)).saved, 0)

    def fail_on_the_second(self, now):
        score = DayScorer.score

        def scorer(day, theme_):
            if theme_.theme_id == T2:
                raise RuntimeError('boom')
            score(day, theme_)
        with patch.object(DayScorer, 'score', scorer):
            return run_after_close_round(self.db, DEFAULTS, now=now)

    def test_a_failed_theme_leaves_the_date_due_for_the_next_run(self):
        result = self.fail_on_the_second(NOW)
        self.assertEqual((result.errors, scored_dates(self.db)), ([THEME_FAILED], []))
        self.assertTrue(run_after_close_round(self.db, DEFAULTS, now=NOW + timedelta(minutes=30)).ok)
        self.assertEqual((called(self.db), scored_dates(self.db)), ([(T1, 'rise'), (T2, 'rise')], [TRADE]))

    def test_a_theme_that_fails_every_run_does_not_block_the_date_after_the_last_run(self):
        last = utc_at(day_of(TRADE), LAST_EVENING_RUN)
        self.fail_on_the_second(last - timedelta(seconds=1))
        self.assertEqual(scored_dates(self.db), [])
        self.assertEqual((self.fail_on_the_second(last).errors, scored_dates(self.db)), ([THEME_FAILED], [TRADE]))


if __name__ == '__main__':
    unittest.main()
