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
from intel.evaluate.replay_data import Fetched, ReplayTheme, theme_id, write_points
from intel.evaluate.replay_report import (BREAK, CHECK, SELECT, SweepPoint, period_of,
                                          run_replay, suggest, _jsonable)
from intel.evaluate.replay_run import (GDELT, PRODUCTION, BarIndex, Day, ReplayCall, attention_on, forward_on, prepare_days, replay_calls)
from intel.evaluate.replay_stats import (Graded, Interval, Summary, block_interval, grade, t_quantile)
from intel.ingest.gdelt import VolumePoint
from intel.scoring.daily import close_as_of
from intel.scoring.lifecycle import StageInputs
from intel.scoring.price import Bar, ForwardExcess, forward_excess, load_bars, load_span
from intel.scoring.scores import Score

from _intel_testdb import IntelDbTestCase, test_mongo_uri
from test_price import insert_bars, weekdays, ymd
from test_replay import a_theme, plan_with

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


def a_call(trade_date, key='alpha', direction='rise'):
    return ReplayCall(key, trade_date, direction, 'emerging', 0.6, 'score')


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


def summary(n, low, blocks=DEFAULTS.replay.min_suggest_blocks):
    return Summary(n=n, themes=1, blocks=blocks, hit_rate=0.5, base_hit_rate=0.5, mean_excess=0.0, mean_baseline=0.0,
                   mean_lift=low + 0.01, hit_ci=Interval(0, 1), lift_ci=Interval(low, low + 0.02))


class ReportPartsTest(unittest.TestCase):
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

    def test_an_unbounded_interval_is_written_as_null(self):
        written = json.dumps(_jsonable({'lift_ci': Interval(-math.inf, math.inf), 'n': 3, 'mean': 0.5}), allow_nan=False)
        self.assertEqual(json.loads(written), {'lift_ci': {'low': None, 'high': None}, 'n': 3, 'mean': 0.5})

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
        self.assertIsNone(got.suggested['rise'])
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

    def test_a_theme_without_points_is_reported_missing(self):
        plan = scenario_plan()
        bars = BarIndex(bars_for(('SPY', *BASKET5), weekdays(date(2023, 9, 1), 250)))
        got = run_replay(plan, {'alpha': points_from(lambda d: 0.001)}, bars, small())
        self.assertEqual((got.themes, got.missing), (['alpha'], ['beta']))


class ReplayCliTest(IntelDbTestCase):
    def test_run_writes_the_results_from_points_and_mongo_bars(self):
        plan = scenario_plan()
        days = weekdays(date(2023, 9, 1), 250)
        for sym in ('SPY', *BASKET5, 'FFF', 'GGG', 'HHH', 'III', 'JJJ'):
            insert_bars(self.db, sym, days, [100.0 * (1.004 if sym in BASKET5 else 1.0) ** i for i in range(250)])
        with tempfile.TemporaryDirectory() as tmp:
            themes, points, out = Path(tmp) / 'themes.json', Path(tmp) / 'points.json', Path(tmp) / 'out'
            themes.write_text(plan.model_dump_json())
            write_points(points, Fetched({key: points_from(scenario_share) for key in ('alpha', 'beta')}))
            with patch.object(replay, 'DEFAULTS', small()):
                code = replay.main(['run', '--themes', str(themes), '--points', str(points),
                                    '--bars-uri', test_mongo_uri(), '--bars-db', self.db.name, '--out', str(out)])
            self.assertEqual(code, 0)
            summary = json.loads((out / 'summary.json').read_text())
            rows = list(csv.DictReader((out / 'calls.csv').open()))
        self.assertEqual((summary['themes'], summary['source']), (['alpha', 'beta'], 'articles'))
        self.assertIn('rise|5', summary['rules'][GDELT]['fit'])
        self.assertIn({'rules': GDELT, 'key': 'alpha', 'trade_date': '20240311', 'direction': 'rise',
                       'stage': 'emerging', 'trigger': 'stage'},
                      [{k: v for k, v in r.items() if k != 'score'} for r in rows])

    def test_run_writes_nothing_to_the_bars_database(self):
        plan = scenario_plan()
        insert_bars(self.db, 'SPY', weekdays(date(2023, 9, 1), 250), [100.0] * 250)
        before = {name: self.db[name].count_documents({}) for name in self.db.list_collection_names()}
        replay.replay_bars(self.db, plan, DEFAULTS)
        self.assertEqual({name: self.db[name].count_documents({}) for name in self.db.list_collection_names()},
                         before)


if __name__ == '__main__':
    unittest.main()
