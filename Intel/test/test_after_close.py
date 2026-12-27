"""WP5.3/5.4 after-close round: daily rows, stage, scores, calls (test Mongo, synthetic bars)."""
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from celery.exceptions import SoftTimeLimitExceeded

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import BasketMember, Call, Period, Theme, ThemeMetric
from intel.scoring.daily import (NO_BAR_ON_OPEN_DAY, THEME_FAILED, NO_BASKET_NOTE, NOT_IN_YET_NOTE, NOT_READY_NOTE, NOT_TRADING_NOTE,
                                 PARTIAL_BARS_NOTE, TOO_EARLY_NOTE, DayScorer, close_as_of, lagged_diffusion,
                                 mark_scored, market_time, recent_peak, run_after_close_round, scored_dates, trade_date_of)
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


class ClockTest(unittest.TestCase):
    def test_trade_date_and_as_of_in_the_market_zone(self):
        self.assertEqual(trade_date_of(datetime(2026, 12, 11, 2, 0), DEFAULTS), TRADE)
        self.assertEqual(close_as_of(TRADE, DEFAULTS), AS_OF)
        self.assertEqual(close_as_of('20260710', DEFAULTS), datetime(2026, 7, 10, 21))


def daily(n: int, mentions_w=None, diffusion=None) -> ThemeMetric:
    return ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 12, 9) - timedelta(days=n), stage='emerging',
                       mentions_w=mentions_w, diffusion=diffusion)


class HistoryTest(unittest.TestCase):
    def test_peak_over_today_and_the_lookback_rows(self):
        previous = [daily(0, 5.0), daily(1, None), daily(2, 30.0), daily(3, 90.0)]
        self.assertEqual(recent_peak(10.0, previous, 4), 30.0)
        self.assertEqual(recent_peak(10.0, previous, 5), 90.0)
        self.assertEqual(recent_peak(None, previous[:2], 3), 5.0)
        self.assertIsNone(recent_peak(None, [daily(0)], 3))

    def test_diffusion_of_the_row_lag_dates_back(self):
        previous = [daily(0, diffusion=0.1), daily(1, diffusion=0.2), daily(2, diffusion=0.3)]
        self.assertEqual(lagged_diffusion(previous, 3), 0.3)
        self.assertEqual(lagged_diffusion(previous, 1), 0.1)
        self.assertIsNone(lagged_diffusion(previous[:2], 3))


class AfterCloseTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        bars(self.db)
        first = datetime(2026, 12, 7)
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
        self.assertEqual((result.stages, result.saved), ({T1: 'emerging'}, 1))
        hourly = find(self.db, ThemeMetric, {'theme_id': T1, 'period': 'hour'}, sort=[('ts', -1)], limit=1)
        self.assertEqual(hourly[0].ts, AS_OF - timedelta(hours=1))

    def test_stage_change_into_emerging_makes_one_rise_call(self):
        result = run_after_close_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(result.calls, [f'{T1}:rise'])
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
        again = run_after_close_round(self.db, DEFAULTS, now=NOW + timedelta(hours=2))
        self.assertEqual(again.calls, [])
        self.assertEqual(self.db['intel_call'].count_documents({}), 1)
        self.assertEqual(self.db['intel_theme_metric'].find_one({'period': 'day'}, {'_id': 0}), before)

    def test_items_and_bars_after_as_of_change_nothing(self):
        run_after_close_round(self.db, DEFAULTS, now=NOW)
        before = self.db['intel_theme_metric'].find_one({'period': 'day'}, {'_id': 0})
        store(self.db, items=[item(hexid('st', 1), AS_OF, 'syn_late', stance='bullish'),
                              item(hexid('st', 1), AS_OF + timedelta(minutes=30), 'syn_later')])
        insert_bars(self.db, 'AAA', [date(2026, 12, 11)], [500.0])
        insert_bars(self.db, 'SPY', [date(2026, 12, 11)], [1.0])
        run_after_close_round(self.db, DEFAULTS, now=NOW + timedelta(days=1), trade_date=TRADE)
        self.assertEqual(self.db['intel_theme_metric'].find_one({'period': 'day'}, {'_id': 0}), before)

    def test_holiday_after_the_cutoff_scores_nothing_new(self):
        run_after_close_round(self.db, DEFAULTS, now=NOW)
        result = run_after_close_round(self.db, DEFAULTS, now=et(11, 22, 15))
        self.assertEqual((result.scored, result.skipped, result.saved), ([], [NOT_TRADING_NOTE], 0))
        self.assertEqual(sorted(day_rows(self.db)), [datetime(2026, 12, 10)])

    def test_run_before_the_after_close_time_scores_nothing_today(self):
        result = run_after_close_round(self.db, DEFAULTS, now=AS_OF - timedelta(minutes=1))
        self.assertEqual((result.skipped, result.waiting), ([], [TOO_EARLY_NOTE]))
        self.assertNotIn(datetime(2026, 12, 10), day_rows(self.db))
        at_close = run_after_close_round(self.db, DEFAULTS, now=AS_OF)
        self.assertEqual((at_close.scored, at_close.skipped, at_close.waiting), ([TRADE], [], []))

    def test_forced_date_runs_from_its_as_of(self):
        early = run_after_close_round(self.db, DEFAULTS, now=AS_OF - timedelta(minutes=1), trade_date=TRADE)
        self.assertEqual((early.scored, early.skipped, early.waiting), ([], [], [TOO_EARLY_NOTE]))
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=AS_OF, trade_date=TRADE).scored, [TRADE])

    def test_forced_date_without_a_benchmark_bar_is_not_a_session(self):
        result = run_after_close_round(self.db, DEFAULTS, now=et(11, 22, 15), trade_date='20261211')
        self.assertEqual((result.scored, result.skipped), ([], [NOT_TRADING_NOTE]))

    def test_no_call_below_the_score_without_a_stage_change(self):
        upsert(self.db, ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 12, 9), stage='emerging',
                                    mentions_w=1.0))
        settings = IntelSettings.model_validate({'calls': {'rise_min_score': 1.0}})
        result = run_after_close_round(self.db, settings, now=NOW)
        self.assertEqual(result.calls, [])
        self.assertLess(day_rows(self.db)[datetime(2026, 12, 10)].rise_score, 1.0)

    def test_score_over_the_threshold_calls_without_a_stage_change(self):
        upsert(self.db, ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 12, 9), stage='emerging',
                                    mentions_w=1.0))
        settings = IntelSettings.model_validate({'calls': {'rise_min_score': 0.01, 'fade_min_score': 0.0}})
        result = run_after_close_round(self.db, settings, now=NOW)
        self.assertEqual(result.calls, [f'{T1}:rise'])
        call, = find(self.db, Call, {})
        self.assertNotIn('阶段变为升温', call.reasons)

    def test_previous_daily_row_sets_the_peak_and_the_previous_stage(self):
        upsert(self.db, ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 12, 9), stage='crowded',
                                    mentions_w=500.0, diffusion=0.2))
        run_after_close_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(day_rows(self.db)[datetime(2026, 12, 10)].stage, 'fading')

    def test_a_call_on_the_oldest_cooldown_session_cools_a_stage_change_call(self):
        recent = Call(theme_id=T1, trade_date='20261203', as_of=AS_OF - timedelta(days=7), created_at=AS_OF,
                      direction='rise', score=0.6, stage='emerging', reasons=['理由'], contributions={},
                      basket=[BasketMember(symbol='AAA', weight=0.25)])
        insert_new(self.db, [recent])
        stage_only = IntelSettings.model_validate({'calls': {'rise_min_score': 1.0}})
        self.assertEqual(run_after_close_round(self.db, stage_only, now=NOW).calls, [])
        self.assertEqual(day_rows(self.db)[datetime(2026, 12, 10)].stage, 'emerging')

    def test_a_call_older_than_the_cooldown_does_not_cool(self):
        old = Call(theme_id=T1, trade_date='20261202', as_of=AS_OF - timedelta(days=7), created_at=AS_OF,
                   direction='rise', score=0.6, stage='emerging', reasons=['理由'], contributions={},
                   basket=[BasketMember(symbol='AAA', weight=0.25)])
        insert_new(self.db, [old])
        stage_only = IntelSettings.model_validate({'calls': {'rise_min_score': 1.0}})
        self.assertEqual(run_after_close_round(self.db, stage_only, now=NOW).calls, [f'{T1}:rise'])

    def test_a_date_scored_late_does_not_repeat_a_later_stage_change_call(self):
        later = Call(theme_id=T1, trade_date='20261211', as_of=AS_OF + timedelta(days=1), created_at=AS_OF,
                     direction='rise', score=0.6, stage='emerging', reasons=['理由'], contributions={},
                     basket=[BasketMember(symbol='AAA', weight=0.25)])
        insert_new(self.db, [later])
        stage_only = IntelSettings.model_validate({'calls': {'rise_min_score': 1.0}})
        self.assertEqual(run_after_close_round(self.db, stage_only, now=NOW).calls, [])
        self.assertEqual(day_rows(self.db)[datetime(2026, 12, 10)].stage, 'emerging')

    def test_a_rerun_of_an_older_date_leaves_the_current_stage(self):
        run_after_close_round(self.db, DEFAULTS, now=NOW)
        upsert(self.db, ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 12, 11), stage='mainstream'))
        upsert(self.db, theme(1, datetime(2026, 12, 7), basket=BASKET, stage='mainstream'))
        run_after_close_round(self.db, DEFAULTS, now=et(14, 18, 0), trade_date=TRADE)
        self.assertEqual(day_rows(self.db)[datetime(2026, 12, 10)].stage, 'emerging')
        self.assertEqual(get(self.db, Theme, theme_id=T1).stage, 'mainstream')

    def test_theme_without_basket_gets_no_call_and_a_note(self):
        first = datetime(2026, 12, 7)
        st = story(2, first, AS_OF, primary=T2)
        store(self.db, themes=[theme(2, first)], stories=[st], items=buzz(st.story_id))
        result = run_after_close_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(result.calls, [f'{T1}:rise'])
        self.assertEqual(result.skipped, [NO_BASKET_NOTE])
        self.assertIsNone(day_rows(self.db, T2)[datetime(2026, 12, 10)].rs_spy_5d)

    def test_dormant_theme_gets_one_dormant_row(self):
        store(self.db, themes=[theme(2, datetime(2026, 11, 1), status='dormant', stage='mainstream')])
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=NOW).saved, 2)
        row = day_rows(self.db, T2)[datetime(2026, 12, 10)]
        self.assertEqual((row.stage, row.mentions_w, row.rise_score), ('dormant', None, None))
        self.assertAlmostEqual(row.age_days, (AS_OF - datetime(2026, 11, 1)).total_seconds() / 86400)
        self.assertEqual(get(self.db, Theme, theme_id=T2).stage, 'dormant')
        bars(self.db, last=date(2026, 12, 11), first=date(2026, 12, 11))
        later = run_after_close_round(self.db, DEFAULTS, now=datetime(2026, 12, 11, 22, 30))
        self.assertEqual(later.scored, ['20261211'])
        self.assertNotIn(T2, later.stages)
        self.assertNotIn(datetime(2026, 12, 11), day_rows(self.db, T2))

    def test_theme_created_after_as_of_is_not_scored(self):
        store(self.db, themes=[theme(2, AS_OF + timedelta(minutes=10))])
        result = run_after_close_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(sorted(result.stages), [T1])


class EveningTest(IntelDbTestCase):
    """Bars land through the evening (MinerService chain from 17:00 ET); the round reruns until scored."""

    def setUp(self):
        super().setUp()
        bars(self.db, last=date(2026, 12, 9))
        first = datetime(2026, 12, 7)
        st = story(1, first, AS_OF, primary=T1)
        store(self.db, themes=[theme(1, first, basket=BASKET)], stories=[st],
              items=[item(None, datetime(2026, 11, 1), 'syn_collector'), *buzz(st.story_id)],
              authors=[x_author(f'syn_big{a}', 500_000) for a in range(20)])
        upsert(self.db, ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 12, 9), stage='nascent',
                                    mentions_w=1.0))
        mark_scored(self.db, '20261209')

    def test_first_run_before_the_bars_skips_and_a_later_run_scores(self):
        early = run_after_close_round(self.db, DEFAULTS, now=et(10, 17, 15))
        self.assertEqual((early.scored, early.skipped, early.waiting, early.ok), ([], [], [NOT_IN_YET_NOTE], True))
        self.assertNotIn(datetime(2026, 12, 10), day_rows(self.db))
        bars(self.db, first=date(2026, 12, 10))
        later = run_after_close_round(self.db, DEFAULTS, now=et(10, 18, 45))
        self.assertEqual((later.scored, later.skipped), ([TRADE], []))
        self.assertEqual(later.coverage, {TRADE: 1.0})
        self.assertEqual(day_rows(self.db)[datetime(2026, 12, 10)].stage, 'emerging')
        again = run_after_close_round(self.db, DEFAULTS, now=et(10, 19, 15))
        self.assertEqual((again.scored, again.saved, again.calls), ([], 0, []))

    def test_partial_basket_bars_wait_for_the_cutoff_then_score_with_a_note(self):
        bars(self.db, first=date(2026, 12, 10), symbols=('SPY', 'AAA'))
        waiting = run_after_close_round(self.db, DEFAULTS, now=et(10, 19, 0))
        self.assertEqual((waiting.scored, waiting.skipped, waiting.waiting), ([], [], [NOT_READY_NOTE]))
        self.assertEqual(waiting.coverage, {TRADE: 0.5})
        self.assertNotIn(datetime(2026, 12, 10), day_rows(self.db))
        final = run_after_close_round(self.db, DEFAULTS, now=et(10, 21, 45))
        self.assertEqual((final.scored, final.skipped, final.coverage), ([TRADE], [PARTIAL_BARS_NOTE], {TRADE: 0.5}))
        self.assertEqual(final.waiting, [])
        self.assertIn(datetime(2026, 12, 10), day_rows(self.db))

    def test_a_delisted_member_without_recent_bars_does_not_block_readiness(self):
        insert_bars(self.db, 'ZZZ', weekdays(date(2026, 10, 1), 20), [10.0] * 20)
        upsert(self.db, theme(1, datetime(2026, 12, 7), basket=(*BASKET, ('ZZZ', 0.25))))
        bars(self.db, first=date(2026, 12, 10))
        result = run_after_close_round(self.db, DEFAULTS, now=et(10, 19, 0))
        self.assertEqual((result.scored, result.coverage, result.waiting), ([TRADE], {TRADE: 1.0}, []))

    def test_ready_coverage_is_inclusive(self):
        bars(self.db, first=date(2026, 12, 10), symbols=('SPY', 'AAA'))
        half = IntelSettings.model_validate({'after_close': {'min_bar_coverage': 0.5}})
        result = run_after_close_round(self.db, half, now=et(10, 19, 0))
        self.assertEqual((result.scored, result.skipped), ([TRADE], []))

    def test_a_missed_evening_is_caught_up_the_next_run_oldest_first(self):
        bars(self.db, last=date(2026, 12, 10), first=date(2026, 12, 10))
        result = run_after_close_round(self.db, DEFAULTS, now=et(11, 17, 15))
        self.assertEqual((result.scored, result.skipped, result.waiting), ([TRADE], [], [NOT_IN_YET_NOTE]))
        self.assertIn(datetime(2026, 12, 10), day_rows(self.db))
        bars(self.db, last=date(2026, 12, 11), first=date(2026, 12, 11))
        result = run_after_close_round(self.db, DEFAULTS, now=et(11, 18, 0))
        self.assertEqual(result.scored, ['20261211'])

    def test_a_session_whose_benchmark_bar_lands_after_a_later_one_was_scored_is_still_scored(self):
        bars(self.db, last=date(2026, 12, 11), first=date(2026, 12, 11))
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=et(11, 18, 0)).scored, ['20261211'])
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=et(14, 6, 0)).scored, [])
        bars(self.db, first=date(2026, 12, 10))
        late = run_after_close_round(self.db, DEFAULTS, now=et(14, 6, 30))
        self.assertEqual(late.scored, [TRADE])
        self.assertEqual(scored_dates(self.db), ['20261209', TRADE, '20261211'])
        self.assertEqual(sorted(day_rows(self.db)), [datetime(2026, 12, d) for d in (9, 10, 11)])
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=et(14, 7, 0)).scored, [])

    def test_sessions_before_the_first_scored_one_stay_unscored(self):
        bars(self.db, first=date(2026, 12, 10))
        self.db['intel_state'].delete_many({})
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=et(10, 19, 0)).scored, [TRADE])
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=et(10, 19, 30)).scored, [])

    def test_today_without_a_benchmark_bar_is_a_holiday_only_at_the_last_run(self):
        final = run_after_close_round(self.db, DEFAULTS, now=et(10, 21, 45))
        self.assertEqual((final.scored, final.skipped, final.waiting), ([], [], [NOT_IN_YET_NOTE]))
        last = run_after_close_round(self.db, DEFAULTS, now=et(10, 22, 15))
        self.assertEqual((last.scored, last.skipped, last.waiting), ([], [NOT_TRADING_NOTE], []))

    def test_a_missing_benchmark_bar_on_a_day_the_exchange_was_open_is_a_failure_at_the_last_run(self):
        for is_open, errors, skipped in ((True, [NO_BAR_ON_OPEN_DAY], []), (False, [], [NOT_TRADING_NOTE])):
            with self.subTest(is_open=is_open):
                self.db.trade_calendar.delete_many({})
                self.db.trade_calendar.insert_many([
                    {'country': 'us', 'exchange': 'XNYS', 'cal_date': TRADE, 'is_open': is_open},
                    {'country': 'hk', 'exchange': 'XHKG', 'cal_date': TRADE, 'is_open': not is_open}])
                earlier = run_after_close_round(self.db, DEFAULTS, now=et(10, 21, 45))
                self.assertEqual((earlier.errors, earlier.waiting), ([], [NOT_IN_YET_NOTE]))
                last = run_after_close_round(self.db, DEFAULTS, now=et(10, 22, 15))
                self.assertEqual((last.errors, last.skipped), (errors, skipped))

    def test_a_benchmark_bar_landing_after_the_final_time_is_scored_without_a_holiday_note(self):
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=et(10, 21, 45)).skipped, [])
        bars(self.db, first=date(2026, 12, 10))
        late = run_after_close_round(self.db, DEFAULTS, now=et(10, 22, 15))
        self.assertEqual((late.scored, late.skipped), ([TRADE], []))

    def test_a_forced_date_is_a_proven_holiday_once_a_later_session_exists(self):
        waiting = run_after_close_round(self.db, DEFAULTS, now=et(10, 19, 0), trade_date=TRADE)
        self.assertEqual((waiting.skipped, waiting.waiting), ([], [NOT_IN_YET_NOTE]))
        bars(self.db, last=date(2026, 12, 11), first=date(2026, 12, 11))
        proven = run_after_close_round(self.db, DEFAULTS, now=et(11, 19, 0), trade_date=TRADE)
        self.assertEqual((proven.scored, proven.skipped, proven.waiting), ([], [NOT_TRADING_NOTE], []))

    def test_two_partial_dates_after_the_final_time_score_with_one_note(self):
        bars(self.db, last=date(2026, 12, 11), first=date(2026, 12, 10), symbols=('SPY', 'AAA'))
        result = run_after_close_round(self.db, DEFAULTS, now=et(11, 22, 15))
        self.assertEqual((result.scored, result.skipped), ([TRADE, '20261211'], [PARTIAL_BARS_NOTE]))

    def test_catch_up_is_bounded_by_the_lookback(self):
        bars(self.db, last=date(2026, 12, 11), first=date(2026, 12, 10))
        one = IntelSettings.model_validate({'after_close': {'catch_up_sessions': 1}})
        result = run_after_close_round(self.db, one, now=et(11, 18, 0))
        self.assertEqual(result.scored, ['20261211'])
        self.assertNotIn(datetime(2026, 12, 10), day_rows(self.db))

    def test_a_fresh_install_scores_only_the_newest_session(self):
        self.db['intel_state'].delete_many({})
        result = run_after_close_round(self.db, DEFAULTS, now=et(10, 17, 15))
        self.assertEqual(result.scored, ['20261209'])


def edt(month_day: int, hour: int, minute: int = 0) -> datetime:
    """A July New York time (UTC-4) as naive UTC."""
    return datetime(2026, 7, month_day, hour, minute) + timedelta(hours=4)


class SummerEveningTest(IntelDbTestCase):
    """New York is UTC-4 in July: the evening path keeps its New York times (review m5)."""

    def setUp(self):
        super().setUp()
        self.days = weekdays(date(2026, 3, 2), 95)
        self.july_10 = self.days.index(date(2026, 7, 10))
        self.insert_bars(self.days[:self.july_10])
        as_of = datetime(2026, 7, 10, 21)
        st = story(1, datetime(2026, 7, 6), as_of, primary=T1)
        store(self.db, themes=[theme(1, datetime(2026, 7, 6), basket=BASKET)], stories=[st],
              items=[item(st.story_id, as_of - timedelta(hours=h, minutes=a), f'syn_big{a}')
                     for a in range(10) for h in (2, 9)])
        mark_scored(self.db, '20260709')

    def insert_bars(self, days):
        for sym in ('SPY', 'AAA', 'BBB'):
            insert_bars(self.db, sym, days, [100.0 + self.days.index(d) for d in days])

    def test_the_bars_wait_and_the_session_is_scored_at_its_summer_as_of(self):
        early = run_after_close_round(self.db, DEFAULTS, now=edt(10, 17, 15))
        self.assertEqual((early.scored, early.skipped, early.waiting), ([], [], [NOT_IN_YET_NOTE]))
        self.insert_bars([date(2026, 7, 10)])
        later = run_after_close_round(self.db, DEFAULTS, now=edt(10, 18, 45))
        self.assertEqual((later.scored, later.skipped), (['20260710'], []))
        self.assertEqual(close_as_of('20260710', DEFAULTS), datetime(2026, 7, 10, 21))
        hourly = find(self.db, ThemeMetric, {'theme_id': T1, 'period': 'hour'}, sort=[('ts', -1)], limit=1)
        self.assertEqual(hourly[0].ts, datetime(2026, 7, 10, 20))

    def test_no_benchmark_bar_is_a_holiday_only_at_the_summer_last_run(self):
        final = run_after_close_round(self.db, DEFAULTS, now=edt(10, 21, 45))
        self.assertEqual((final.skipped, final.waiting), ([], [NOT_IN_YET_NOTE]))
        last = run_after_close_round(self.db, DEFAULTS, now=edt(10, 22, 15))
        self.assertEqual((last.skipped, last.waiting), ([NOT_TRADING_NOTE], []))


class Killed(BaseException):
    """A worker killed mid-round (hard time limit): nothing after it runs."""


class CompletionTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        bars(self.db)
        first = datetime(2026, 12, 7)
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
        again = run_after_close_round(self.db, DEFAULTS, now=NOW + timedelta(minutes=30))
        self.assertEqual((again.scored, again.calls), ([TRADE], [f'{T2}:rise']))
        self.assertEqual(sorted(c.theme_id for c in find(self.db, Call, {})), [T1, T2])
        self.assertEqual(scored_dates(self.db), [TRADE])
        self.assertEqual(run_after_close_round(self.db, DEFAULTS, now=NOW + timedelta(hours=1)).scored, [])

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
        self.assertEqual((result.errors, result.skipped, result.scored), ([THEME_FAILED], [], []))
        self.assertEqual(scored_dates(self.db), [])
        again = run_after_close_round(self.db, DEFAULTS, now=NOW + timedelta(minutes=30))
        self.assertEqual((again.ok, again.scored, again.calls), (True, [TRADE], [f'{T2}:rise']))

    def test_a_theme_that_fails_every_run_does_not_block_the_date_after_the_last_run(self):
        last = market_time(TRADE, DEFAULTS.after_close.last_run_time, DEFAULTS)
        self.assertEqual(self.fail_on_the_second(last - timedelta(seconds=1)).scored, [])
        result = self.fail_on_the_second(last)
        self.assertEqual((result.ok, result.skipped, result.scored), (False, [THEME_FAILED], [TRADE]))
        self.assertEqual(scored_dates(self.db), [TRADE])

    def test_a_soft_time_limit_stops_the_round_and_leaves_the_date_due(self):
        with patch.object(DayScorer, 'score', side_effect=SoftTimeLimitExceeded()), \
                self.assertRaises(SoftTimeLimitExceeded):
            run_after_close_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(scored_dates(self.db), [])

    def test_completion_memory_is_bounded(self):
        for n in range(1, 31):
            mark_scored(self.db, f'202611{n:02d}')
        mark_scored(self.db, TRADE)
        got = scored_dates(self.db)
        self.assertEqual((len(got), got[-1]), (DEFAULTS.after_close.catch_up_sessions * 4, TRADE))


if __name__ == '__main__':
    unittest.main()
