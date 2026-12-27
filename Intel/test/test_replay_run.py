"""WP6.2 replay engine, grading and report: look-ahead, call dedup, grading (synthetic data, no network)."""
import csv
import json
import math
import random
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.config.defaults import IntelSettings
from intel.contracts import BasketMember, Period, ThemeMetric
from intel.evaluate import replay, replay_report
from intel.evaluate.replay_data import ReplayTheme, read_points, theme_id
from intel.evaluate.replay_report import (BREAK, CHECK, SELECT, WARMUP, SweepPoint, monthly_norm, period_of,
                                          run_replay, suggest, weekday_profile, with_thresholds, write_outputs, _jsonable)
from intel.evaluate.replay_run import (GDELT, PRODUCTION, BarIndex, Day, ReplayCall, attention_on, daily_shares,
                                       forward_on, level_neutral, prepare_days, replay_calls, rescaled, scored_row,
                                       stage_of, streak_starts)
from intel.evaluate.replay_stats import (Graded, Interval, Summary, block_interval, block_of, grade, grouped, summarise,
                                         t_quantile)
from intel.ingest.gdelt import VolumePoint
from intel.scoring.daily import close_as_of
from intel.scoring.lifecycle import StageInputs
from intel.scoring.price import Bar, ForwardExcess, forward_excess, load_bars, load_span
from intel.scoring.scores import Score, ScoreInputs

from _intel_testdb import IntelDbTestCase, test_mongo_uri
from test_price import insert_bars, weekdays, ymd
from test_replay import FakeTimeline, a_theme, plan_with

SESSIONS = weekdays(date(2024, 1, 1), 200)
BASKET5 = ('AAA', 'BBB', 'CCC', 'DDD', 'EEE')


def bars_for(symbols, days=SESSIONS, step=lambda sym, i: 1.0):
    out = {}
    for sym in symbols:
        close, seq = 100.0, []
        for i, d in enumerate(days):
            close *= step(sym, i)
            seq.append(Bar(date=ymd(d), close=close, volume=1e6))
        out[sym] = seq
    return out


def points_from(shares, start=datetime(2023, 9, 1), end=datetime(2024, 10, 1), norm=100_000):
    out, day = [], start
    while day < end:
        out.append(VolumePoint(day, round(shares(day) * norm), norm))
        day += timedelta(days=1)
    return out


def a_replay_theme(key='alpha', basket=BASKET5, polarity=1) -> ReplayTheme:
    return ReplayTheme.model_validate(a_theme(key=key, basket=basket, polarity=polarity))


class BarIndexTest(IntelDbTestCase):
    def test_cuts_match_the_mongo_loaders(self):
        days = SESSIONS[:40]
        insert_bars(self.db, 'SPY', days, [100.0 + i for i in range(40)])
        insert_bars(self.db, 'AAA', days[5:30], [50.0 + i for i in range(25)])
        index = BarIndex(load_span(self.db, ['SPY', 'AAA'], '20230101', '20251231'))
        for as_of in (ymd(days[3]), ymd(days[20]), ymd(days[35]), '20231231'):
            for count in (1, 5, 60):
                with self.subTest(as_of=as_of, count=count):
                    self.assertEqual(index.upto(['SPY', 'AAA', 'ZZZ'], as_of, count),
                                     load_bars(self.db, ['SPY', 'AAA', 'ZZZ'], as_of, count))
        self.assertEqual(index.span(['SPY', 'AAA', 'ZZZ'], ymd(days[2]), ymd(days[8])),
                         load_span(self.db, ['SPY', 'AAA', 'ZZZ'], ymd(days[2]), ymd(days[8])))
        self.assertEqual(index.dates('ZZZ'), [])


class AttentionLookAheadTest(unittest.TestCase):
    def setUp(self):
        self.shares = {datetime(2024, 3, 1) + timedelta(days=n): 0.001 for n in range(60)}
        self.as_of = close_as_of('20240415', DEFAULTS)

    def test_the_trade_dates_own_utc_day_and_later_days_are_never_read(self):
        before = attention_on(self.shares, self.as_of, DEFAULTS)
        later = dict(self.shares)
        for day in (datetime(2024, 4, 15), datetime(2024, 4, 16), datetime(2024, 4, 20)):
            later[day] = 0.05
        self.assertEqual(attention_on(later, self.as_of, DEFAULTS), before)

    def test_the_previous_utc_day_is_the_share_and_drives_the_trend(self):
        hot = {**self.shares, datetime(2024, 4, 14): 0.004}
        share, mentions, trend = attention_on(hot, self.as_of, DEFAULTS)
        self.assertEqual((share, mentions), (0.004, 0.004 * DEFAULTS.replay.share_scale))
        self.assertGreater(trend.attn_ratio, 1.0)
        self.assertEqual(attention_on(self.shares, self.as_of, DEFAULTS)[2].attn_ratio, 1.0)

    def test_days_without_a_share_are_left_out_of_the_trend(self):
        gaps = {**self.shares, datetime(2024, 4, 10): None, datetime(2024, 4, 14): None}
        share, mentions, trend = attention_on(gaps, self.as_of, DEFAULTS)
        self.assertEqual((share, mentions, trend.attn_ratio), (None, None, 1.0))

    def test_daily_shares_gate_each_day_on_its_own_norm(self):
        points = points_from(lambda d: 0.002, start=datetime(2024, 1, 1), end=datetime(2024, 3, 1))
        points[45] = VolumePoint(points[45].ts, 1, 10)
        got = daily_shares(points, datetime(2024, 1, 20), datetime(2024, 2, 29), DEFAULTS.attention)
        self.assertIsNone(got[datetime(2024, 1, 20)])
        self.assertIsNone(got[points[45].ts])
        self.assertEqual(got[datetime(2024, 2, 29)], 0.002)


class PrepareDaysTest(unittest.TestCase):
    def test_a_day_reads_no_bar_after_its_trade_date(self):
        theme = a_replay_theme()
        full = bars_for(('SPY', *BASKET5), step=lambda s, i: 1.01 if s != 'SPY' and i % 3 else 1.0)
        trade_date = ymd(SESSIONS[100])
        cut = {s: [b for b in seq if b.date <= trade_date] for s, seq in full.items()}
        shares = {datetime(2024, 1, 1) + timedelta(days=n): 0.001 for n in range(300)}
        got = prepare_days(theme, shares, BarIndex(full), [ymd(d) for d in SESSIONS[90:101]], DEFAULTS)
        alone = prepare_days(theme, shares, BarIndex(cut), [ymd(d) for d in SESSIONS[90:101]], DEFAULTS)
        self.assertEqual(got[-1], alone[-1])
        self.assertIsNotNone(got[-1].row.rs_spy_5d)

    def test_the_peak_covers_the_lookback_sessions(self):
        theme = a_replay_theme()
        shares = {datetime(2024, 1, 1) + timedelta(days=n): 0.001 for n in range(300)}
        shares[datetime(2024, 4, 1)] = 0.01
        dates = [ymd(d) for d in SESSIONS if date(2024, 3, 25) <= d <= date(2024, 5, 10)]
        days = prepare_days(theme, shares, BarIndex(bars_for(('SPY', *BASKET5))), dates, DEFAULTS)
        peaks = {d.trade_date: d.stage_inputs.peak_mentions for d in days}
        lookback = DEFAULTS.lifecycle.peak_lookback_days
        spike = dates.index('20240402')
        self.assertEqual(peaks[dates[spike]], 1000.0)
        self.assertEqual(peaks[dates[spike + lookback - 1]], 1000.0)
        self.assertEqual(peaks[dates[spike + lookback]], 100.0)


class LevelNeutralTest(unittest.TestCase):
    def days(self, base, surge):
        shares = {datetime(2024, 1, 1) + timedelta(days=n): base for n in range(300)}
        for n in range(3):
            shares[datetime(2024, 4, 8) + timedelta(days=n)] = surge
        dates = [ymd(d) for d in SESSIONS if date(2024, 3, 1) <= d <= date(2024, 4, 30)]
        return prepare_days(a_replay_theme(), shares, BarIndex(bars_for(('SPY', *BASKET5))), dates, DEFAULTS)

    def test_a_surge_in_a_big_share_theme_still_counts_under_the_gdelt_rules(self):
        day = next(d for d in self.days(0.005, 0.02) if d.trade_date == '20240411')
        self.assertGreater(day.row.mentions_w, DEFAULTS.scores.high_level_mentions)
        self.assertGreater(day.row.attn_ratio, 1.0)
        self.assertEqual(day.rise.contributions['attn_ratio'], 0.0)
        self.assertGreater(day.gdelt_rise.contributions['attn_ratio'], 0.0)
        row = scored_row(day, 'emerging', DEFAULTS, GDELT)
        self.assertGreater(row.contributions['rise:attn_ratio'], 0.0)
        self.assertEqual(scored_row(day, 'emerging', DEFAULTS, PRODUCTION).contributions['rise:attn_ratio'], 0.0)

    def test_the_fade_level_factor_is_one_and_the_peak_share_is_kept(self):
        days = self.days(0.0002, 0.0004)
        day = next(d for d in days if d.trade_date == '20240419')
        peak = day.stage_inputs.peak_mentions
        self.assertLess(peak, DEFAULTS.scores.high_level_mentions)
        production = day.fade.contributions['decel_from_high']
        self.assertGreater(production, 0.0)
        self.assertAlmostEqual(day.gdelt_fade.contributions['decel_from_high'],
                               production / (peak / DEFAULTS.scores.high_level_mentions))

    def test_level_neutral_leaves_unknown_levels_alone(self):
        def x(mentions, peak):
            return ScoreInputs(mentions_w=mentions, authors=None, new_authors=None, diffusion=None,
                               diffusion_before=None, disagreement=None, sentiment=None, sentiment_extreme=None,
                               attn_ratio=2.0, attn_accel=None, rs_spy_5d=None, rs_spy_20d=None, rs_change=None,
                               age_days=None, reactivated=None, peak_mentions=peak)
        cfg = DEFAULTS.scores
        for unknown in (x(None, 50.0), x(10.0, None), x(10.0, 0.0)):
            with self.subTest(mentions=unknown.mentions_w, peak=unknown.peak_mentions):
                self.assertEqual(level_neutral(unknown, cfg)[1], unknown)
        rise, fade = level_neutral(x(10.0, 400.0), cfg)
        self.assertEqual(rise.mentions_w, 0.0)
        self.assertEqual((fade.mentions_w, fade.peak_mentions), (2.5, cfg.high_level_mentions))

    def test_level_counts_at_the_edges(self):
        plan = plan_with([a_theme()], fit_start='2024-01-01', check_start='2024-01-15', break_start='2024-03-01',
                         end='2024-06-01')
        high, gate = DEFAULTS.scores.high_level_mentions, DEFAULTS.lifecycle.fading_min_peak_mentions
        days = {'alpha': [a_day(0, mentions=high, peak=gate), a_day(1, mentions=high - 1, peak=gate - 1)]}
        got = replay_report.level_counts(days, plan, DEFAULTS)
        self.assertEqual((got['theme_days'], got['high_level'], got['below_fading_peak']), (2, 1, 1))

    def test_level_counts_over_the_fit_window(self):
        plan = plan_with([a_theme()], fit_start='2024-04-01', check_start='2024-04-15', break_start='2024-05-01',
                         end='2024-06-01')
        got = replay_report.level_counts({'alpha': self.days(0.005, 0.02), 'beta': self.days(5e-6, 5e-6)}, plan,
                                         DEFAULTS)
        fit_days = 2 * sum(1 for d in SESSIONS if date(2024, 4, 1) <= d <= date(2024, 4, 30))
        self.assertEqual(got['theme_days'], fit_days)
        self.assertEqual(got['high_level'], fit_days // 2)
        self.assertEqual(got['below_fading_peak'], fit_days // 2)
        self.assertEqual(got['no_ratio'], fit_days // 2)


class ForwardTest(IntelDbTestCase):
    def test_matches_the_live_grade_and_reads_nothing_past_the_horizon(self):
        days = SESSIONS[:60]
        insert_bars(self.db, 'SPY', days, [100.0 * 1.002 ** i for i in range(60)])
        insert_bars(self.db, 'AAA', days, [50.0 * 1.01 ** i for i in range(60)])
        insert_bars(self.db, 'BBB', days, [20.0] * 60)
        basket = [BasketMember(symbol='AAA', weight=0.25), BasketMember(symbol='BBB', weight=0.25)]
        index = BarIndex(load_span(self.db, ['SPY', 'AAA', 'BBB'], '20230101', '20251231'))
        for i, horizon in ((10, 5), (30, 20), (54, 5)):
            with self.subTest(i=i, horizon=horizon):
                self.assertEqual(forward_on(basket, index, ymd(days[i]), horizon, DEFAULTS),
                                 forward_excess(self.db, basket, ymd(days[i]), horizon, DEFAULTS.price))
        later = BarIndex({s: [b if b.date <= ymd(days[15]) else replace(b, close=b.close * 3) for b in seq]
                          for s, seq in load_span(self.db, ['SPY', 'AAA', 'BBB'], '20230101', '20251231').items()})
        self.assertEqual(forward_on(basket, later, ymd(days[10]), 5, DEFAULTS),
                         forward_on(basket, index, ymd(days[10]), 5, DEFAULTS))
        for unfinished in (ymd(days[55]), '20231229'):
            got = forward_on(basket, index, unfinished, 5, DEFAULTS)
            self.assertEqual((got.value, got.end_date), (None, None))


def inputs(ratio=None, mentions=50.0, peak=50.0, previous='nascent'):
    return StageInputs(status='active', age_days=None, mentions_w=mentions, authors=None, diffusion=None,
                       sentiment_extreme=None, attn_ratio=ratio, peak_mentions=peak, previous=previous)


class StageRulesTest(unittest.TestCase):
    def test_production_needs_authors_for_emerging_and_gdelt_rules_do_not(self):
        hot = inputs(ratio=DEFAULTS.lifecycle.emerging_min_ratio)
        self.assertEqual(stage_of(hot, DEFAULTS, PRODUCTION), 'nascent')
        self.assertEqual(stage_of(hot, DEFAULTS, GDELT), 'emerging')
        self.assertEqual(stage_of(inputs(ratio=1.2), DEFAULTS, GDELT), 'nascent')
        self.assertEqual(stage_of(inputs(ratio=None), DEFAULTS, GDELT), 'nascent')

    def test_fading_comes_first_in_both(self):
        cold = inputs(ratio=0.5, mentions=10.0, peak=200.0, previous='emerging')
        self.assertEqual(stage_of(cold, DEFAULTS, PRODUCTION), 'fading')
        self.assertEqual(stage_of(cold, DEFAULTS, GDELT), 'fading')

    def test_gdelt_scores_rescale_over_the_observable_terms(self):
        score = Score(value=0.3, contributions={'attn_ratio': 0.25, 'attn_accel': 0.05, 'rs_turn': 0.0,
                                                'novelty': 0.0})
        self.assertAlmostEqual(rescaled(score, DEFAULTS.scores.rise_weights, 'rise'), 0.3 / 0.55)
        fade = Score(value=0.2, contributions={'decel_from_high': 0.1, 'rs_weakening': 0.1})
        self.assertAlmostEqual(rescaled(fade, DEFAULTS.scores.fade_weights, 'fade'), 0.2 / 0.5)


def a_day(i, ratio=1.0, rise=0.0, fade=0.0, mentions=50.0, peak=50.0, dates=None) -> Day:
    trade_date = ymd((dates or SESSIONS)[i])
    rise_score = Score(rise, {'attn_ratio': rise * 0.25 / 0.55, 'attn_accel': rise * 0.1 / 0.55,
                              'rs_turn': rise * 0.2 / 0.55})
    fade_score = Score(fade, {'decel_from_high': fade * 0.3 / 0.5, 'rs_weakening': fade * 0.2 / 0.5})
    row = ThemeMetric(theme_id=theme_id('alpha'), period=Period.DAY, ts=datetime.strptime(trade_date, '%Y%m%d'),
                      mentions_w=mentions, attn_ratio=ratio, attn_accel=0.5, rs_spy_5d=0.01, rs_spy_20d=0.0,
                      rs_change=0.02, rise_score=rise, fade_score=fade,
                      contributions={**{f'rise:{k}': v for k, v in rise_score.contributions.items()},
                                     **{f'fade:{k}': v for k, v in fade_score.contributions.items()}})
    return Day(trade_date, close_as_of(trade_date, DEFAULTS), inputs(ratio=ratio, mentions=mentions, peak=peak),
               rise_score, fade_score, rise_score, fade_score, row)


class ReplayCallsTest(unittest.TestCase):
    def setUp(self):
        self.theme = a_replay_theme()

    def calls(self, days, rules=GDELT, settings=DEFAULTS):
        return replay_calls(self.theme, days, settings, rules, datetime(2023, 10, 1))

    def test_a_stage_change_calls_once_and_the_cooldown_holds_repeat_changes(self):
        ratios = [1.0, 2.0, 2.0, 1.0, 0.5, 2.0, 1.0, 1.0, 1.0, 1.0, 1.0, 0.5, 2.0]
        days = [a_day(i, ratio=r, mentions=50.0, peak=200.0 if r == 0.5 else 50.0) for i, r in enumerate(ratios)]
        calls, stages = self.calls(days)
        self.assertEqual(stages[:6], ['nascent', 'emerging', 'emerging', 'emerging', 'fading', 'emerging'])
        rises = [(c.trade_date, c.trigger, c.stage) for c in calls if c.direction == 'rise']
        self.assertEqual(rises, [(days[1].trade_date, 'stage', 'emerging'), (days[12].trade_date, 'stage', 'emerging')])
        fades = [c.trade_date for c in calls if c.direction == 'fade']
        self.assertEqual(fades, [days[4].trade_date, days[11].trade_date])

    def test_the_cooldown_covers_exactly_the_configured_sessions(self):
        window = DEFAULTS.calls.stage_call_cooldown_sessions
        for gap, called in ((window, False), (window + 1, True)):
            ratios = [1.0, 2.0] + [1.0] * (gap - 2) + [0.5, 2.0]
            days = [a_day(i, ratio=r, peak=200.0 if r == 0.5 else 50.0) for i, r in enumerate(ratios)]
            rises = [c.trade_date for c in self.calls(days)[0] if c.direction == 'rise']
            with self.subTest(gap=gap):
                self.assertEqual(days[-1].trade_date in rises, called)
                self.assertEqual(rises[0], days[1].trade_date)

    def test_the_trigger_compares_each_direction_with_its_own_minimum(self):
        raw = DEFAULTS.model_dump()
        raw['calls'].update(rise_min_score=0.5, fade_min_score=0.9)
        settings = IntelSettings.model_validate(raw)
        days = [a_day(0, ratio=1.0), a_day(1, ratio=0.5, peak=200.0, fade=0.6)]
        fade, = self.calls(days, rules=PRODUCTION, settings=settings)[0]
        self.assertEqual((fade.direction, fade.trigger), ('fade', 'stage'))
        level, = self.calls([a_day(0, rise=0.5)], rules=PRODUCTION)[0]
        self.assertEqual((level.direction, level.score, level.trigger), ('rise', 0.5, 'score'))

    def test_production_rules_never_reach_emerging_from_news_alone(self):
        calls, stages = self.calls([a_day(i, ratio=2.5) for i in range(5)], rules=PRODUCTION)
        self.assertEqual((calls, set(stages)), ([], {'nascent'}))

    def test_a_high_score_calls_every_day_and_streak_starts_count_it_once(self):
        days = [a_day(i, rise=0.3) for i in range(12)]
        calls, _ = self.calls(days)
        self.assertEqual(len(calls), 12)
        self.assertEqual({c.trigger for c in calls}, {'score'})
        self.assertAlmostEqual(calls[0].score, 0.3 / 0.55)
        dates = [d.trade_date for d in days]
        self.assertEqual(streak_starts(calls, dates, 5), calls[:1])
        production, _ = self.calls(days, rules=PRODUCTION)
        self.assertEqual(production, [])


def a_call(trade_date, key='alpha', direction='rise'):
    return ReplayCall(key, trade_date, direction, 'emerging', 0.6, 'score')


class StreakStartsTest(unittest.TestCase):
    def test_a_gap_longer_than_the_window_starts_a_new_streak(self):
        dates = [ymd(d) for d in SESSIONS[:20]]
        calls = [a_call(dates[i]) for i in (0, 1, 2, 7, 8, 14)] + [a_call(dates[1], key='beta'),
                                                                   a_call(dates[2], direction='fade')]
        got = streak_starts(calls, dates, 5)
        self.assertEqual([(c.key, c.trade_date, c.direction) for c in got],
                         [('alpha', dates[0], 'rise'), ('beta', dates[1], 'rise'), ('alpha', dates[2], 'fade'),
                          ('alpha', dates[14], 'rise')])


def priced(value, used=5, members=5, **excluded):
    return ForwardExcess(value=value, members=members, used=used, excluded=excluded, base_date='20240405',
                         end_date='20240412')


UNFINISHED = ForwardExcess(value=None, members=5)


class GradeTest(unittest.TestCase):
    def test_excess_is_signed_by_direction_against_every_basket_that_day(self):
        table = {('alpha', '20240405', 5): priced(0.04), ('beta', '20240405', 5): priced(-0.02),
                 ('gamma', '20240405', 5): priced(None, used=1), ('alpha', '20240405', 20): UNFINISHED}
        rise, fade = a_call('20240405'), a_call('20240405', key='beta', direction='fade')
        got = grade([rise, fade, a_call('20240405', key='gamma')], table, ['alpha', 'beta', 'gamma'], 5)
        self.assertEqual(len(got), 2)
        self.assertAlmostEqual(got[0].excess, 0.04)
        self.assertAlmostEqual(got[0].baseline, 0.01)
        self.assertAlmostEqual(got[0].lift, 0.03)
        self.assertEqual((got[0].hit, got[0].base_hit), (True, 0.5))
        self.assertAlmostEqual(got[1].excess, 0.02)
        self.assertAlmostEqual(got[1].baseline, -0.01)
        self.assertEqual((got[1].hit, got[1].base_hit), (True, 0.5))
        self.assertEqual(grade([rise], table, ['alpha', 'beta'], 20), [])


def graded(trade_date, excess, baseline=0.0, key='alpha', horizon=5, base_hit=0.5):
    return Graded(a_call(trade_date, key=key), horizon, excess, baseline, base_hit)


def null_calls(seed, horizon, themes=3, n_sessions=660):
    """Calls every session on ``themes`` themes whose daily excess is i.i.d. with mean 0 (overlapping windows)."""
    rng = random.Random(seed)
    days = [ymd(d) for d in weekdays(date(2024, 1, 1), n_sessions)]
    values, dates = [], []
    for _ in range(themes):
        daily = [rng.gauss(0, 0.01) for _ in range(n_sessions + horizon)]
        for i, day in enumerate(days):
            values.append(sum(daily[i + 1:i + 1 + horizon]))
            dates.append(day)
    return values, dates


class IntervalTest(unittest.TestCase):
    def test_blocks_span_at_least_twice_the_horizon_in_whole_weeks(self):
        cfg = DEFAULTS.replay
        self.assertEqual(block_of('20240101', 5, cfg), block_of('20240112', 5, cfg))
        self.assertNotEqual(block_of('20240112', 5, cfg), block_of('20240115', 5, cfg))
        self.assertEqual(block_of('20240101', 20, cfg), block_of('20240223', 20, cfg))
        self.assertNotEqual(block_of('20240223', 20, cfg), block_of('20240226', 20, cfg))

    def test_null_mean_intervals_cover_about_ninety_five_percent_at_both_horizons(self):
        for horizon in DEFAULTS.replay.horizons:
            covered = 0
            for seed in range(300):
                values, dates = null_calls(seed, horizon)
                got = block_interval(values, dates, horizon, DEFAULTS.replay)
                covered += got.low <= 0 <= got.high
            with self.subTest(horizon=horizon):
                self.assertGreaterEqual(covered / 300, 0.9)
                self.assertLessEqual(covered / 300, 0.99)

    def test_constant_values_give_a_point_and_one_block_gives_no_interval(self):
        dates = ['20240101', '20240201', '20240301', '20240401']
        self.assertEqual(block_interval([0.02] * 4, dates, 5, DEFAULTS.replay), Interval(0.02, 0.02))
        one = block_interval([0.0, 0.1], ['20240101', '20240102'], 5, DEFAULTS.replay)
        self.assertEqual(one, Interval(-math.inf, math.inf))

    def test_the_interval_is_the_block_t_interval_of_the_mean(self):
        values = [0.03, 0.01, -0.01, 0.05]
        dates = ['20240101', '20240102', '20240115', '20240129']
        got = block_interval(values, dates, 5, DEFAULTS.replay)
        mean = 0.02
        residuals = [0.03 + 0.01 - 2 * mean, -0.01 - mean, 0.05 - mean]
        se = math.sqrt(3 / 2 * sum(r * r for r in residuals)) / 4
        self.assertAlmostEqual(got.low, mean - t_quantile(0.975, 2) * se)
        self.assertAlmostEqual(got.high, mean + t_quantile(0.975, 2) * se)
        narrow = block_interval(values, dates, 5, DEFAULTS.replay.model_copy(update={'confidence': 0.5}))
        self.assertLess(got.low, narrow.low)
        self.assertLess(narrow.high, got.high)
        with self.assertRaises(ValueError):
            block_interval([0.1, 0.2], ['20240101'], 5, DEFAULTS.replay)

    def test_t_quantiles(self):
        for p, dof, exact in ((0.975, 1, 12.7062), (0.025, 1, -12.7062), (0.75, 1, 1.0), (0.5, 1, 0.0),
                              (0.975, 2, 4.30265), (0.025, 2, -4.30265), (0.75, 2, 0.81650)):
            with self.subTest(p=p, dof=dof):
                self.assertAlmostEqual(t_quantile(p, dof), exact, delta=0.00005)
        self.assertAlmostEqual(t_quantile(0.975, 3), 3.1824, delta=0.005)
        self.assertAlmostEqual(t_quantile(0.975, 5), 2.5706, delta=0.0005)
        self.assertAlmostEqual(t_quantile(0.975, 6), 2.44691, delta=0.00012)
        self.assertAlmostEqual(t_quantile(0.975, 10), 2.22814, delta=0.00005)
        self.assertAlmostEqual(t_quantile(0.975, 30), 2.04227, delta=0.00005)
        self.assertAlmostEqual(t_quantile(0.75, 3), 0.76489, delta=0.0002)
        self.assertAlmostEqual(t_quantile(0.75, 30), 0.68276, delta=0.00005)

    def test_two_blocks_give_a_finite_interval(self):
        got = block_interval([0.01, 0.03], ['20240101', '20240115'], 5, DEFAULTS.replay)
        self.assertAlmostEqual(got.low, 0.02 - t_quantile(0.975, 1) * 0.01)
        self.assertAlmostEqual(got.high, 0.02 + t_quantile(0.975, 1) * 0.01)

    def test_zero_excess_is_not_a_hit_for_the_call_or_its_peers(self):
        table = {('alpha', '20240405', 5): priced(0.0), ('beta', '20240405', 5): priced(0.0)}
        got, = grade([a_call('20240405')], table, ['alpha', 'beta'], 5)
        self.assertEqual((got.hit, got.base_hit), (False, 0.0))

    def test_groups_come_in_label_order(self):
        rows = [graded('20240401', 0.01, key='beta'), graded('20240402', 0.02), graded('20240403', 0.03, key='beta')]
        got = grouped(rows, lambda g: 'z' if g.call.key == 'alpha' else 'a', DEFAULTS.replay)
        self.assertEqual(list(got), ['a', 'z'])
        self.assertEqual(got['a'].n, 2)

    def test_summary(self):
        rows = [graded('20240401', 0.03, 0.01), graded('20240402', -0.01, 0.01, key='beta'),
                graded('20240410', 0.05, 0.0, base_hit=0.25)]
        got = summarise(rows, DEFAULTS.replay)
        self.assertEqual((got.n, got.themes, got.blocks), (3, 2, 2))
        self.assertAlmostEqual(got.hit_rate, 2 / 3)
        self.assertAlmostEqual(got.base_hit_rate, 1.25 / 3)
        self.assertAlmostEqual(got.mean_excess, 0.07 / 3)
        self.assertAlmostEqual(got.mean_baseline, 0.02 / 3)
        self.assertAlmostEqual(got.mean_lift, 0.05 / 3)
        self.assertIsNone(summarise([], DEFAULTS.replay))


def summary(n, low, blocks=DEFAULTS.replay.min_suggest_blocks):
    return Summary(n=n, themes=1, blocks=blocks, hit_rate=0.5, base_hit_rate=0.5, mean_excess=0.0, mean_baseline=0.0,
                   mean_lift=low + 0.01, hit_ci=Interval(0, 1), lift_ci=Interval(low, low + 0.02))


class ReportPartsTest(unittest.TestCase):
    def test_periods(self):
        plan = plan_with([a_theme()])
        self.assertEqual([period_of(d, plan) for d in ('20231231', '20240101', '20240201', '20240229', '20240301')],
                         [WARMUP, SELECT, CHECK, CHECK, BREAK])

    def test_thresholds_change_one_direction(self):
        rise = with_thresholds(DEFAULTS, 'rise', 2.5, 0.7)
        self.assertEqual((rise.lifecycle.emerging_min_ratio, rise.calls.rise_min_score), (2.5, 0.7))
        self.assertEqual((rise.lifecycle.fading_max_ratio, rise.calls.fade_min_score),
                         (DEFAULTS.lifecycle.fading_max_ratio, DEFAULTS.calls.fade_min_score))
        fade = with_thresholds(DEFAULTS, 'fade', 0.6, 0.4)
        self.assertEqual((fade.lifecycle.fading_max_ratio, fade.calls.fade_min_score), (0.6, 0.4))
        self.assertEqual(fade.lifecycle.emerging_min_ratio, DEFAULTS.lifecycle.emerging_min_ratio)

    def test_the_suggestion_is_the_best_lower_bound_with_enough_selection_calls(self):
        horizon, enough = DEFAULTS.replay.suggest_horizon, DEFAULTS.replay.min_suggest_calls

        def point(direction, ratio, n, low, **kw):
            return SweepPoint(direction, ratio, 0.5, {SELECT: {5: None, horizon: summary(n, low, **kw)}})
        points = [point('rise', 1.5, enough, 0.01), point('rise', 2.0, enough - 1, 0.05),
                  point('rise', 2.5, enough + 5, 0.02), point('fade', 0.8, enough, -0.01),
                  SweepPoint('fade', 0.7, 0.5, {SELECT: {5: None, horizon: None}})]
        got = suggest(points, DEFAULTS)
        self.assertEqual((got['rise'].ratio, got['fade'].ratio), (2.5, 0.8))
        self.assertEqual(suggest(points[1:2], DEFAULTS), {'rise': None, 'fade': None})
        self.assertIsNone(suggest([point('rise', 1.5, enough, -math.inf)], DEFAULTS)['rise'])
        tie = [point('rise', 1.5, enough, 0.02), point('rise', 2.0, enough, 0.02)]
        self.assertEqual(suggest(tie, DEFAULTS)['rise'].ratio, 1.5)
        few = DEFAULTS.replay.min_suggest_blocks - 1
        self.assertIsNone(suggest([point('rise', 1.5, enough, 0.05, blocks=few)], DEFAULTS)['rise'])

    def test_calls_on_two_neighbouring_days_suggest_nothing_however_good_they_look(self):
        horizon = DEFAULTS.replay.suggest_horizon
        rows = [graded('20240223', 0.05 + i / 1000, key=f't{i}', horizon=horizon) for i in range(16)] + \
               [graded('20240226', 0.05 + i / 1000, key=f't{i}', horizon=horizon) for i in range(14)]
        got = summarise(rows, DEFAULTS.replay)
        self.assertEqual((got.n, got.blocks), (30, 2))
        self.assertGreater(got.lift_ci.low, 0)
        self.assertIsNone(suggest([SweepPoint('rise', 1.5, 0.5, {SELECT: {horizon: got}})], DEFAULTS)['rise'])

    def test_attrition_gives_every_start_one_outcome(self):
        plan = plan_with([a_theme()])
        dates = [ymd(d) for d in weekdays(date(2023, 12, 1), 120)]
        last_select = [d for d in dates if d < '20240201']
        table = {('full', '20240105', 5): priced(0.01), ('part', '20240105', 5): priced(0.01, used=4, AAA='stale'),
                 ('few', '20240105', 5): priced(None, used=1, AAA='stale', BBB='no_bars', CCC='stale', DDD='missing_end'),
                 ('open', '20240105', 5): UNFINISHED, ('edge', last_select[-5], 5): priced(0.02)}
        starts = [a_call(day, key=key) for key, day, _ in table] + [a_call('20240205'), a_call('20231229')]
        got = replay_report.attrition(starts, table, plan, (5,), {'select': ((SELECT,), plan.check_start)}, dates)
        self.assertEqual(got, {'select': {5: replay_report.Attrition(
            starts=5, embargoed=1, unfinished=1, unpriced=1, partial=1, complete=1,
            members={'missing_end': 1, 'no_bars': 1, 'stale': 3})}})
        free = replay_report.attrition(starts, table, plan, (5,), {'select': ((SELECT,), None)}, dates)
        self.assertEqual((free['select'][5].embargoed, free['select'][5].complete), (0, 2))

    def test_quiet_themes_are_named_with_what_they_cannot_show(self):
        plan = plan_with([a_theme()], fit_start='2024-01-01', check_start='2024-01-15', break_start='2024-03-01',
                         end='2024-06-01')
        gate = DEFAULTS.lifecycle.fading_min_peak_mentions
        days = {'loud': [a_day(i, ratio=1.0, mentions=gate, peak=gate) for i in range(4)],
                'half': [a_day(i, ratio=1.0 if i < 2 else None, mentions=1.0, peak=gate if i == 3 else 1.0)
                         for i in range(4)],
                'faint': [a_day(i, ratio=1.0 if i < 1 else None, mentions=1.0, peak=gate - 1) for i in range(4)],
                'gated': [a_day(i, ratio=None, mentions=None, peak=None) for i in range(4)],
                'late': [a_day(i, ratio=1.0, mentions=gate, peak=gate, dates=weekdays(date(2024, 4, 1), 4))
                         for i in range(4)]}
        got = replay_report.theme_levels(days, plan, DEFAULTS)
        self.assertEqual(got['faint'], replay_report.ThemeLevel(days=4, no_share=0, ratio_days=1, max_peak=gate - 1))
        self.assertEqual(got['gated'], replay_report.ThemeLevel(days=4, no_share=4, ratio_days=0, max_peak=0.0))
        self.assertEqual(got['late'].days, 0)
        self.assertEqual(replay_report.quiet_themes(got, DEFAULTS),
                         {'rise': ['faint', 'gated', 'late'], 'fade': ['faint', 'gated', 'late']})

    def test_an_unbounded_interval_is_written_as_null(self):
        written = json.dumps(_jsonable({'lift_ci': Interval(-math.inf, math.inf), 'n': 3, 'mean': 0.5}), allow_nan=False)
        self.assertEqual(json.loads(written), {'lift_ci': {'low': None, 'high': None}, 'n': 3, 'mean': 0.5})

    def test_windows_split_by_horizon(self):
        plan = plan_with([a_theme()])
        dates = [ymd(d) for d in weekdays(date(2023, 12, 1), 120)]
        rows = [graded('20240105', 0.01), graded('20240105', 0.03, horizon=20), graded('20240212', 0.05),
                graded('20231229', 0.07)]
        got = replay_report.by_window(rows, plan, DEFAULTS, {'all': ((SELECT, CHECK), plan.break_start)}, dates)
        self.assertEqual((got['all'][5].n, got['all'][20].n), (2, 1))
        self.assertAlmostEqual(got['all'][5].mean_excess, 0.03)

    def test_a_call_whose_forward_window_reaches_the_next_window_is_left_out(self):
        plan = plan_with([a_theme()])
        dates = [ymd(d) for d in weekdays(date(2023, 12, 1), 120)]
        last_select = [d for d in dates if d < '20240201']
        clean, edge = last_select[-6], last_select[-5]
        rows = [graded(clean, 0.01), graded(edge, 0.02), graded(clean, 0.03, horizon=20), graded('20240201', 0.04)]
        got = replay_report.by_window(rows, plan, DEFAULTS, replay_report.sweep_windows(plan), dates)
        self.assertEqual((got[SELECT][5].n, got[SELECT][5].mean_excess), (1, 0.01))
        self.assertIsNone(got[SELECT][20])
        self.assertEqual((got[CHECK][5].n, got[CHECK][5].mean_excess), (1, 0.04))
        self.assertEqual(replay_report.horizon_end(clean, 5, dates), last_select[-1])
        self.assertIsNone(replay_report.horizon_end(dates[-3], 5, dates))
        self.assertIsNone(replay_report.horizon_end(dates[-5], 5, dates))
        self.assertEqual(replay_report.horizon_end(dates[-6], 5, dates), dates[-1])

    def test_weekday_profile_and_monthly_norm(self):
        plan = plan_with([a_theme()])
        days = {'alpha': [a_day(i, ratio=1.0 + i % 5 * 0.1, dates=weekdays(date(2024, 1, 1), 20)) for i in range(20)]}
        calls = [a_call('20240101'), a_call('20240108'), a_call('20231229')]
        got = weekday_profile(days, calls, plan)
        self.assertEqual(got['Mon'], {'theme_days': 4, 'mean_attn_ratio': 1.0, 'calls_per_100': 50.0})
        self.assertAlmostEqual(got['Fri']['mean_attn_ratio'], 1.4)
        points = {'a': [VolumePoint(datetime(2024, 1, 1), 1, 100), VolumePoint(datetime(2024, 1, 2), 1, 300)],
                  'b': [VolumePoint(datetime(2024, 1, 1), 1, 200), VolumePoint(datetime(2024, 2, 1), 1, 50)]}
        self.assertEqual(monthly_norm(points), {'2024-01': 200, '2024-02': 50})


def scenario_plan():
    return plan_with([a_theme(), a_theme(key='beta', basket=('FFF', 'GGG', 'HHH', 'III', 'JJJ'),
                                         keywords=('beta boom',), polarity=-1)],
                     fetch_start='2024-01-01', fit_start='2024-03-01', check_start='2024-04-01',
                     break_start='2024-05-01', end='2024-06-01')


def scenario_share(day):
    return 0.004 if datetime(2024, 3, 10) <= day < datetime(2024, 3, 20) else 0.001


def small(settings=DEFAULTS) -> IntelSettings:
    raw = settings.model_dump()
    raw['replay'].update(suggest_horizon=5, sweep_emerging_min_ratio=[1.5, 2.0], sweep_rise_min_score=[0.5],
                         sweep_fading_max_ratio=[0.8], sweep_fade_min_score=[0.5], min_suggest_calls=1)
    return IntelSettings.model_validate(raw)


class RunReplayTest(unittest.TestCase):
    def test_a_news_surge_gives_a_graded_emerging_call_and_a_later_fade(self):
        plan = scenario_plan()
        symbols = ('SPY', *BASKET5, 'FFF', 'GGG', 'HHH', 'III', 'JJJ')
        surge = ymd(date(2024, 3, 11))
        bars = BarIndex(bars_for(symbols, weekdays(date(2023, 9, 1), 250),
                                 step=lambda s, i: 1.004 if s in BASKET5 else 1.0))
        points = {'alpha': points_from(scenario_share), 'beta': points_from(lambda d: 0.001)}
        got = run_replay(plan, points, bars, small())
        self.assertEqual((got.themes, got.missing), (['alpha', 'beta'], []))
        gdelt = got.calls[GDELT]
        first = [c for c in gdelt if c.direction == 'rise'][0]
        self.assertEqual((first.key, first.trade_date, first.stage, first.trigger),
                         ('alpha', surge, 'emerging', 'stage'))
        self.assertTrue(any(c.direction == 'fade' and c.key == 'alpha' for c in gdelt))
        self.assertFalse(any(c.key == 'beta' for c in gdelt))
        fit = got.rules[GDELT]['fit'][('rise', 5)]
        self.assertGreater(fit.mean_excess, 0)
        self.assertGreater(fit.mean_lift, 0)
        self.assertEqual(got.calls[PRODUCTION], [c for c in got.calls[PRODUCTION] if c.direction == 'fade'])
        self.assertEqual(len(got.sweep), 3)
        self.assertEqual(got.grid_points, {'rise': 2, 'fade': 1})
        rises = [p.windows[SELECT][5] for p in got.sweep if p.direction == 'rise' and p.windows[SELECT][5]]
        self.assertEqual({r.blocks for r in rises}, {1})
        self.assertIsNone(got.suggested['rise'])              # one surge is one observation: nothing to suggest
        self.assertEqual(set(got.norm_by_month), {f'2023-{m:02d}' for m in range(9, 13)} |
                         {f'2024-{m:02d}' for m in range(1, 10)})

    def test_counts_and_windows_split_by_direction_and_period(self):
        plan = scenario_plan()
        bars = BarIndex(bars_for(('SPY', *BASKET5, 'FFF', 'GGG', 'HHH', 'III', 'JJJ'), weekdays(date(2023, 9, 1), 250),
                                 step=lambda s, i: 1.004 if s in BASKET5 else 1.0))
        points = {'alpha': points_from(lambda d: 0.004 if d.day in (3, 4, 5) or (d.month, d.day) == (3, 20) else 0.001),
                  'beta': points_from(lambda d: 0.001)}
        settings = small()
        got = run_replay(plan, points, bars, settings)
        calls = replay_report.all_calls(plan, replay_report.prepare(
            plan, points, bars, replay_report.replay_dates(bars, plan, settings), settings), settings, GDELT)
        fit = [c for c in calls if period_of(c.trade_date, plan) in (SELECT, CHECK)]
        self.assertEqual(got.raw_calls[GDELT], {d: sum(1 for c in fit if c.direction == d) for d in ('rise', 'fade')})
        starts = got.calls[GDELT]
        late = [c for c in starts if period_of(c.trade_date, plan) == BREAK and c.direction == 'rise']
        self.assertGreater(len(late), 0)
        self.assertEqual(got.rules[GDELT]['break'][('rise', 5)].n, len(late))
        dates = replay_report.replay_dates(bars, plan, settings)

        def in_fit(direction):
            return [c for c in starts if c.direction == direction and period_of(c.trade_date, plan) in (SELECT, CHECK)]

        def clean_fit(direction):
            return [c for c in in_fit(direction) if replay_report.horizon_end(c.trade_date, 5, dates) < '20240501']
        default_rise = next(p for p in got.sweep if p.direction == 'rise' and p.ratio == 1.5)
        fade_point = next(p for p in got.sweep if p.direction == 'fade')
        self.assertNotEqual(len(clean_fit('fade')), len(clean_fit('rise')))
        self.assertEqual(default_rise.windows['fit'][5].n, len(clean_fit('rise')))
        lost = default_rise.attrition['fit'][5]
        self.assertEqual((lost.starts, lost.starts - lost.embargoed, lost.complete),
                         (len(in_fit('rise')), len(clean_fit('rise')), len(clean_fit('rise'))))
        self.assertEqual(got.attrition[GDELT]['rise']['break'][5].complete, len(late))
        self.assertEqual(got.attrition[GDELT]['fade']['fit'][5].embargoed, 0)
        self.assertEqual(got.attrition[GDELT]['fade']['fit'][5].starts, len(in_fit('fade')))
        self.assertEqual(got.quiet['rise'], [])
        self.assertEqual(fade_point.windows['fit'][5].n, len(clean_fit('fade')))

    def test_replay_dates_and_graded_dates_follow_the_plan_bounds(self):
        plan = scenario_plan().model_copy(update={'end': date(2024, 6, 3)})
        bars = BarIndex(bars_for(('SPY', *BASKET5), weekdays(date(2023, 9, 1), 250)))
        dates = replay_report.replay_dates(bars, plan, DEFAULTS)
        self.assertEqual((dates[0], dates[-1]), ('20240101', '20240531'))
        table = replay_report.excess_table(plan, ['alpha'], bars, dates, DEFAULTS)
        self.assertIn(('alpha', '20240301', 5), table)
        self.assertNotIn(('alpha', '20240229', 5), table)
        self.assertNotIn(('beta', '20240301', 5), table)

    def test_outputs_go_to_a_new_nested_directory_and_can_be_rewritten(self):
        plan = scenario_plan()
        bars = BarIndex(bars_for(('SPY', *BASKET5), weekdays(date(2023, 9, 1), 250)))
        got = run_replay(plan, {'alpha': points_from(scenario_share)}, bars, small())
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / 'a' / 'b'
            write_outputs(out, got, 'api')
            write_outputs(out, got, 'api')
            summary = json.loads((out / 'summary.json').read_text())
            self.assertEqual(summary['missing'], ['beta'])
            self.assertEqual(summary['quiet'], {'rise': [], 'fade': []})
            self.assertEqual(summary['theme_levels']['alpha']['days'], got.levels['theme_days'])
            lost = summary['sweep'][0]['attrition']['select']['5']
            self.assertEqual(lost['starts'], sum(lost[k] for k in ('embargoed', 'unfinished', 'unpriced', 'partial',
                                                                   'complete')))

    def test_a_theme_without_points_is_reported_missing(self):
        plan = scenario_plan()
        bars = BarIndex(bars_for(('SPY', *BASKET5), weekdays(date(2023, 9, 1), 250)))
        got = run_replay(plan, {'alpha': points_from(lambda d: 0.001)}, bars, small())
        self.assertEqual((got.themes, got.missing), (['alpha'], ['beta']))


class ReplayCliTest(IntelDbTestCase):
    def test_fetch_writes_points_and_run_writes_the_results_from_mongo_bars(self):
        plan = scenario_plan()
        days = weekdays(date(2023, 9, 1), 250)
        for sym in ('SPY', *BASKET5, 'FFF', 'GGG', 'HHH', 'III', 'JJJ'):
            insert_bars(self.db, sym, days, [100.0 * (1.004 if sym in BASKET5 else 1.0) ** i for i in range(250)])
        with tempfile.TemporaryDirectory() as tmp:
            themes, points, out = Path(tmp) / 'themes.json', Path(tmp) / 'points.json', Path(tmp) / 'out'
            themes.write_text(plan.model_dump_json())
            with patch.object(replay, 'GdeltClient', return_value=FakeTimeline(share=scenario_share)):
                self.assertEqual(replay.main(['fetch', '--themes', str(themes), '--cache', tmp,
                                              '--out', str(points)]), 0)
            self.assertEqual(sorted(read_points(points).points), ['alpha', 'beta'])
            with patch.object(replay, 'DEFAULTS', small()):
                code = replay.main(['run', '--themes', str(themes), '--points', str(points),
                                    '--bars-uri', test_mongo_uri(), '--bars-db', self.db.name, '--out', str(out)])
            self.assertEqual(code, 0)
            summary = json.loads((out / 'summary.json').read_text())
            rows = list(csv.DictReader((out / 'calls.csv').open()))
        self.assertEqual((summary['themes'], summary['source']), (['alpha', 'beta'], 'api'))
        self.assertIn('rise|5', summary['rules'][GDELT]['fit'])
        self.assertIn({'rules': GDELT, 'key': 'alpha', 'trade_date': '20240311', 'direction': 'rise',
                       'stage': 'emerging', 'trigger': 'stage'},
                      [{k: v for k, v in r.items() if k != 'score'} for r in rows])

    def test_bars_span_the_price_history_before_and_the_horizons_after_the_plan(self):
        plan = scenario_plan()
        days = weekdays(date(2023, 8, 1), 300)
        insert_bars(self.db, 'SPY', days, [100.0] * 300)
        got = replay.replay_bars(self.db, plan, DEFAULTS).dates('SPY')
        self.assertEqual((got[0], got[-1]), (ymd(min(d for d in days if d >= date(2023, 9, 3))),
                                             ymd(max(d for d in days if d <= date(2024, 7, 31)))))

    def test_run_writes_nothing_to_the_bars_database(self):
        plan = scenario_plan()
        insert_bars(self.db, 'SPY', weekdays(date(2023, 9, 1), 250), [100.0] * 250)
        before = {name: self.db[name].count_documents({}) for name in self.db.list_collection_names()}
        replay.replay_bars(self.db, plan, DEFAULTS)
        self.assertEqual({name: self.db[name].count_documents({}) for name in self.db.list_collection_names()},
                         before)


if __name__ == '__main__':
    unittest.main()
