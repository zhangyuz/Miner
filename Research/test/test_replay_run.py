from __future__ import annotations

import csv
import json
import math
import random
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

from intel.config import DEFAULTS
from intel.contracts import BasketMember, Period, ThemeMetric
from research.intel_replay import replay, replay_report
from research.intel_replay.replay_data import Fetched, ReplayTheme, theme_id, write_points
from research.intel_replay.replay_report import (BREAK, CHECK, HORIZONS, MIN_SUGGEST_BLOCKS, MIN_SUGGEST_CALLS, SELECT,
                                          SUGGEST_HORIZON, Attrition, SweepPoint, ThemeLevel, attrition,
                                          quiet_themes, run_replay, suggest)
from research.intel_replay.replay_run import (GDELT, PRODUCTION, BarIndex, Day, ReplayCall, attention_on, forward_on,
                                       prepare_days, replay_calls)
from research.intel_replay.replay_stats import Graded, Interval, Summary, block_interval, grade, t_quantile
from intel.ingest.gdelt import VolumePoint
from intel.scoring.daily import close_as_of
from intel.scoring.lifecycle import StageInputs
from intel.scoring.price import Bar, ForwardExcess, forward_excess, load_bars, load_span
from intel.scoring.scores import Score

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'Intel' / 'test'))
from _intel_testdb import IntelDbTestCase, test_mongo_uri  # noqa: E402
from _scoring_kit import insert_bars, weekdays
from test_replay import a_theme, plan_with

RISING, FLAT = ('AAA', 'BBB', 'CCC', 'DDD', 'EEE'), ('FFF', 'GGG', 'HHH', 'III', 'JJJ')
THEME = ReplayTheme.model_validate(a_theme(key='alpha', basket=RISING))
UNFINISHED = ForwardExcess(value=None, members=5)


def ymd(day: date) -> str:
    return day.strftime('%Y%m%d')


SESSIONS = weekdays(date(2024, 1, 1), 60)


class PointInTimeTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        for symbol, growth in (('SPY', 1.002), ('AAA', 1.01), ('BBB', 1.0)):
            insert_bars(self.db, symbol, SESSIONS[:60], [50.0 * growth ** i for i in range(60)])
        self.bars = load_span(self.db, ['SPY', 'AAA', 'BBB'], '20230101', '20251231')
        self.index = BarIndex(self.bars)
        self.basket = [BasketMember(symbol='AAA', weight=0.25), BasketMember(symbol='BBB', weight=0.25)]

    def until(self, last: date, growth=0.0) -> BarIndex:
        return BarIndex({symbol: [b if b.date <= ymd(last) else replace(b, close=b.close * growth) for b in bars
                                  if growth or b.date <= ymd(last)] for symbol, bars in self.bars.items()})

    def test_bars_and_grades_are_those_of_production(self):
        symbols = ['SPY', 'AAA', 'ZZZ']
        for as_of, count in ((ymd(SESSIONS[3]), 5), (ymd(SESSIONS[35]), 1), (ymd(SESSIONS[20]), 60), ('20231231', 5)):
            self.assertEqual(self.index.upto(symbols, as_of, count), load_bars(self.db, symbols, as_of, count))
        first, last = ymd(SESSIONS[2]), ymd(SESSIONS[8])
        self.assertEqual(self.index.span(symbols, first, last), load_span(self.db, symbols, first, last))
        for i, horizon in ((10, 5), (30, 20), (54, 5)):
            self.assertEqual(forward_on(self.basket, self.index, ymd(SESSIONS[i]), horizon),
                             forward_excess(self.db, self.basket, ymd(SESSIONS[i]), horizon))

    def test_nothing_later_than_needed_is_read(self):
        as_of = close_as_of('20240415', DEFAULTS)
        shares = {datetime(2024, 1, 1) + timedelta(days=n): 0.001 for n in range(105)}
        later = {datetime(2024, 4, day): 0.05 for day in (15, 16, 20)}
        self.assertEqual(attention_on(shares | later, as_of, DEFAULTS), attention_on(shares, as_of, DEFAULTS))
        dates = [ymd(d) for d in SESSIONS[30:41]]
        self.assertEqual(prepare_days(THEME, shares, self.index, dates, DEFAULTS),
                         prepare_days(THEME, shares, self.until(SESSIONS[40]), dates, DEFAULTS))
        day = ymd(SESSIONS[10])
        self.assertEqual(forward_on(self.basket, self.until(SESSIONS[15], growth=3), day, 5),
                         forward_on(self.basket, self.index, day, 5))
        self.assertIsNone(forward_on(self.basket, self.index, ymd(SESSIONS[55]), 5).end_date)


class CallTest(unittest.TestCase):
    def test_a_stage_change_calls_once_and_the_cooldown_holds_repeats(self):
        nothing, days = Score(0.0, {'attn_ratio': 0, 'attn_accel': 0, 'rs_turn': 0}), []
        no_fade = Score(0.0, {'decel_from_high': 0, 'rs_weakening': 0})
        for i, ratio in enumerate((1, 2, 2, 1, 0.5, 2, 1, 1, 1, 1, 1, 0.5, 2)):
            trade_date = ymd(SESSIONS[i])
            inputs = StageInputs(status='active', age_days=None, mentions_w=50, authors=None, diffusion=None,
                                 sentiment_extreme=None, attn_ratio=ratio, peak_mentions=200 if ratio == 0.5 else 50,
                                 previous=None)
            row = ThemeMetric(theme_id=theme_id('alpha'), period=Period.DAY, ts=datetime.strptime(trade_date, '%Y%m%d'))
            days.append(Day(trade_date, close_as_of(trade_date, DEFAULTS), inputs, nothing, no_fade, nothing, no_fade,
                            row))
        calls, stages = replay_calls(THEME, days, DEFAULTS, GDELT, datetime(2023, 10, 1))
        self.assertEqual(stages[:6], ['nascent', 'emerging', 'emerging', 'emerging', 'fading', 'emerging'])
        self.assertEqual([(c.trade_date, c.direction, c.stage, c.trigger) for c in calls],
                         [(days[1].trade_date, 'rise', 'emerging', 'stage'),
                          (days[4].trade_date, 'fade', 'fading', 'stage'),
                          (days[11].trade_date, 'fade', 'fading', 'stage'),
                          (days[12].trade_date, 'rise', 'emerging', 'stage')])


def call(trade_date: str, key='alpha', direction='rise') -> ReplayCall:
    return ReplayCall(key, trade_date, direction, 'emerging', 0.6, 'score')


def priced(value, used=5, **excluded) -> ForwardExcess:
    return ForwardExcess(value=value, members=5, used=used, excluded=excluded, base_date='20240405',
                         end_date='20240412')


class StatisticsTest(unittest.TestCase):
    def test_a_call_is_graded_in_its_direction_against_all_themes_of_the_day(self):
        table = {('alpha', '20240405', 5): priced(0.04), ('beta', '20240405', 5): priced(-0.02),
                 ('gamma', '20240405', 5): priced(None, used=1), ('alpha', '20240405', 20): UNFINISHED}
        calls = [call('20240405'), call('20240405', 'beta', 'fade'), call('20240405', 'gamma')]
        rise, fade = grade(calls, table, ['alpha', 'beta', 'gamma'], 5)
        for got, excess, baseline in ((rise, 0.04, 0.01), (fade, 0.02, -0.01)):
            self.assertAlmostEqual(got.excess, excess)
            self.assertAlmostEqual(got.lift, excess - baseline)
            self.assertEqual((got.hit, got.base_hit), (True, 0.5))
        self.assertEqual(grade(calls, table, ['alpha', 'beta'], 20), [])

    def test_the_interval_is_the_t_interval_over_blocks_of_two_horizons(self):
        values, dates = [0.03, 0.01, -0.01, 0.05], ['20240101', '20240102', '20240115', '20240129']
        got = block_interval(values, dates, 5)
        half = t_quantile(0.975, 2) * math.sqrt(3 / 2 * (0.0 ** 2 + 0.03 ** 2 + 0.03 ** 2)) / 4
        self.assertAlmostEqual(got.low, 0.02 - half)
        self.assertAlmostEqual(got.high, 0.02 + half)
        self.assertEqual(block_interval([0.1], ['20240101'], 5), Interval(-math.inf, math.inf))

    def test_the_interval_covers_the_truth_despite_overlapping_windows(self):
        days = [ymd(d) for d in weekdays(date(2024, 1, 1), 400)]
        for horizon in HORIZONS:
            covered = 0
            for seed in range(100):
                noise = random.Random(seed)
                daily = [noise.gauss(0, 0.01) for _ in range(400 + horizon)]
                got = block_interval([sum(daily[i + 1:i + 1 + horizon]) for i in range(400)], days, horizon)
                covered += got.low <= 0 <= got.high
            self.assertGreaterEqual(covered, 88, horizon)

    def test_the_suggestion_has_the_best_lower_bound_among_points_with_enough_calls(self):
        def point(direction, ratio, n, low, blocks=MIN_SUGGEST_BLOCKS):
            summary = Summary(n=n, themes=1, blocks=blocks, hit_rate=0.5, base_hit_rate=0.5, mean_excess=0,
                              mean_baseline=0,
                              mean_lift=low + 0.01, hit_ci=Interval(0, 1), lift_ci=Interval(low, low + 0.02))
            return SweepPoint(direction, ratio, 0.5, {SELECT: {SUGGEST_HORIZON: summary}})
        enough = MIN_SUGGEST_CALLS
        got = suggest([point('rise', 1.5, enough, 0.01), point('rise', 2.0, enough - 1, 0.05),
                       point('rise', 2.5, enough, 0.02), point('rise', 3.0, enough, 0.02),
                       point('rise', 3.5, enough, 0.05, MIN_SUGGEST_BLOCKS - 1), point('fade', 0.8, enough, -math.inf)])
        self.assertEqual((got['rise'].ratio, got['fade']), (2.5, None))


class WindowTest(unittest.TestCase):
    def setUp(self):
        self.plan = plan_with([a_theme()])
        self.dates = [ymd(d) for d in weekdays(date(2023, 12, 1), 120)]
        self.clean, self.edge = [d for d in self.dates if d < '20240201'][-6:-4]

    def test_a_call_whose_forward_window_reaches_the_next_window_is_left_out(self):
        graded = [Graded(call(day), horizon, excess, 0.0, 0.5) for day, horizon, excess in (
            (self.clean, 5, 0.01), (self.edge, 5, 0.02), (self.clean, 20, 0.03), ('20240201', 5, 0.04))]
        got = replay_report.by_window(graded, self.plan, replay_report.sweep_windows(self.plan), self.dates)
        self.assertEqual([(got[w][5].n, got[w][5].mean_excess) for w in (SELECT, CHECK)], [(1, 0.01), (1, 0.04)])
        self.assertIsNone(got[SELECT][20])

    def test_every_call_is_accounted_for(self):
        table = {('full', '20240105', 5): priced(0.01), ('part', '20240105', 5): priced(0.01, used=4, AAA='stale'),
                 ('few', '20240105', 5): priced(None, used=1, AAA='stale', BBB='no_bars'),
                 ('open', '20240105', 5): UNFINISHED, ('edge', self.edge, 5): priced(0.02)}
        starts = [call(day, key) for key, day, _ in table] + [call('20240205'), call('20231229')]
        got = attrition(starts, table, self.plan, (5,), {'select': ((SELECT,), self.plan.check_start)}, self.dates)
        self.assertEqual(got['select'][5],
                         Attrition(starts=5, embargoed=1, unfinished=1, unpriced=1, partial=1, complete=1,
                                   members={'no_bars': 1, 'stale': 2}))


class ReplayTest(IntelDbTestCase):
    """The first theme has two weeks of news from 2024-03-10 on and a rising basket, the second one neither."""

    def setUp(self):
        super().setUp()
        self.plan = plan_with([a_theme(), a_theme(key='beta', basket=FLAT, keywords=('beta boom',), polarity=-1)],
                              fetch_start='2024-01-01', fit_start='2024-03-01', check_start='2024-04-01',
                              break_start='2024-05-01', end='2024-06-01')
        days = [datetime(2023, 9, 1) + timedelta(days=n) for n in range(396)]
        self.points = {key: [VolumePoint(day, 400 if key == 'alpha'
                                         and datetime(2024, 3, 10) <= day < datetime(2024, 3, 20)
                                         else 100, 100_000) for day in days] for key in ('alpha', 'beta')}
        self.sessions = weekdays(date(2023, 9, 1), 250)
        self.closes = {symbol: [100.0 * (1.004 if symbol in RISING else 1.0) ** i for i in range(250)]
                       for symbol in ('SPY', *RISING, *FLAT)}

    def replay(self):
        bars = {s: [Bar(ymd(d), c, 1e6) for d, c in zip(self.sessions, closes)] for s, closes in self.closes.items()}
        return run_replay(self.plan, self.points, BarIndex(bars), DEFAULTS)

    def test_a_surge_of_news_gives_a_rise_and_later_a_fade(self):
        got = self.replay()
        calls = got.calls[GDELT]
        self.assertEqual((calls[0].key, calls[0].trade_date, calls[0].direction, calls[0].stage),
                         ('alpha', '20240311', 'rise', 'emerging'))
        self.assertEqual({(c.key, c.direction) for c in calls}, {('alpha', 'rise'), ('alpha', 'fade')})
        self.assertEqual({c.direction for c in got.calls[PRODUCTION]} - {'fade'}, set())
        fit = got.rules[GDELT]['fit'][('rise', 5)]
        self.assertGreater(fit.mean_lift, 0)
        self.assertEqual((got.grid_points, got.suggested), ({'rise': 30, 'fade': 24}, {'rise': None, 'fade': None}))
        self.assertEqual(got.attrition[GDELT]['rise']['fit'][5].complete, fit.n)
        self.assertNotIn(('rise', 5), got.rules[GDELT][BREAK])
        self.assertEqual((got.raw_calls[GDELT], got.sweep[0].windows['fit'][5].n), ({'rise': 1, 'fade': 13}, 1))
        self.assertEqual(got.theme_levels['alpha'], ThemeLevel(days=43, no_share=0, ratio_days=43, max_peak=400.0))

    def test_themes_without_enough_news_for_a_call_are_named(self):
        gate = DEFAULTS.lifecycle.fading_min_peak_mentions
        levels = {'loud': ThemeLevel(days=10, no_share=0, ratio_days=5, max_peak=gate),
                  'rare': ThemeLevel(days=10, no_share=6, ratio_days=4, max_peak=gate - 1),
                  'none': ThemeLevel(days=0, no_share=0, ratio_days=0, max_peak=0.0)}
        self.assertEqual(quiet_themes(levels, DEFAULTS), {'rise': ['none', 'rare'], 'fade': ['none', 'rare']})

    def test_a_theme_without_points_is_reported_missing(self):
        del self.points['beta']
        got = self.replay()
        self.assertEqual((got.themes, got.missing), (['alpha'], ['beta']))

    def test_the_command_reads_points_and_bars_and_writes_the_results(self):
        for symbol, closes in self.closes.items():
            insert_bars(self.db, symbol, self.sessions, closes)
        with tempfile.TemporaryDirectory() as folder:
            themes, points, out = (Path(folder) / name for name in ('themes.json', 'points.json', 'out'))
            themes.write_text(self.plan.model_dump_json())
            write_points(points, Fetched(self.points))
            self.assertEqual(replay.main(['run', '--themes', str(themes), '--points', str(points), '--out', str(out),
                                          '--bars-uri', test_mongo_uri(), '--bars-db', self.db.name]), 0)
            summary = json.loads((out / 'summary.json').read_text())
            with (out / 'calls.csv').open() as file:
                first = next(row for row in csv.DictReader(file) if row['rules'] == GDELT)
        self.assertEqual((summary['themes'], summary['source']), (['alpha', 'beta'], 'articles'))
        self.assertIsNone(summary['rules'][GDELT]['fit']['rise|5']['lift_ci']['low'])
        self.assertEqual((first['key'], first['trade_date'], first['direction']), ('alpha', '20240311', 'rise'))


if __name__ == '__main__':
    unittest.main()
