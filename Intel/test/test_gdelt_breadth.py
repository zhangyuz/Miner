"""WP5.1 GDELT daily breadth: the norm rule and the daily round (fake client, no network)."""
import unittest
from datetime import datetime, timedelta

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import StageState, ThemeMetric
from intel.ingest.gdelt import (GdeltBlocked, GdeltCoarseResolution, GdeltError, GdeltQueryError, GdeltRateLimited,
                                VolumePoint)
from intel.scoring.gdelt_breadth import STATE_NAME, gated_share, run_gdelt_breadth_round
from intel.store import find, get, upsert

from _intel_testdb import IntelDbTestCase
from _scoring_kit import hexid, store, theme

CFG = DEFAULTS.attention
DAY = datetime(2026, 12, 9)
NOW = datetime(2026, 12, 10, 6, 0)


def history(norm=1000, days=90, last_norm=1000, last_value=10):
    points = [VolumePoint(DAY - timedelta(days=d), 5, norm) for d in range(days, 0, -1)]
    return points + [VolumePoint(DAY, last_value, last_norm)]


class GatedShareTest(unittest.TestCase):
    def test_valid_day_gives_the_share(self):
        self.assertEqual(gated_share(history(), DAY, CFG), 0.01)

    def test_true_zero_matches_on_a_valid_day_is_zero(self):
        self.assertEqual(gated_share(history(last_value=0), DAY, CFG), 0.0)

    def test_norm_below_half_the_median_is_none(self):
        self.assertIsNone(gated_share(history(last_norm=499), DAY, CFG))
        self.assertEqual(gated_share(history(last_norm=500), DAY, CFG), 10 / 500)

    def test_a_quiet_weekend_is_measured_against_other_weekends(self):
        def weekly(last_day, weekend_norm, last_norm):
            points = [VolumePoint(day, 5, weekend_norm if day.weekday() >= 5 else 1000)
                      for day in (last_day - timedelta(days=d) for d in range(90, 0, -1))]
            return points + [VolumePoint(last_day, 10, last_norm)]
        for weekend_day in (datetime(2026, 12, 5), datetime(2026, 12, 6)):
            with self.subTest(day=weekend_day):
                self.assertEqual(gated_share(weekly(weekend_day, 400, 400), weekend_day, CFG), 10 / 400)
                self.assertEqual(gated_share(weekly(weekend_day, 400, 200), weekend_day, CFG), 10 / 200)
                self.assertIsNone(gated_share(weekly(weekend_day, 400, 199), weekend_day, CFG))
        self.assertIsNone(gated_share(weekly(DAY, 400, 499), DAY, CFG))

    def test_a_weekend_without_an_earlier_weekend_is_none(self):
        saturday = datetime(2026, 12, 5)
        points = [p for p in (VolumePoint(saturday - timedelta(days=d), 5, 1000) for d in range(60, 0, -1))
                  if p.ts.weekday() < 5]
        self.assertGreater(len(points), CFG.gdelt_min_baseline_days)
        self.assertIsNone(gated_share([*points, VolumePoint(saturday, 10, 1000)], saturday, CFG))

    def test_missing_day_is_none(self):
        self.assertIsNone(gated_share(history()[:-1], DAY, CFG))

    def test_too_short_baseline_is_none(self):
        days = CFG.gdelt_min_baseline_days
        self.assertIsNone(gated_share(history(days=days - 1), DAY, CFG))
        self.assertIsNotNone(gated_share(history(days=days), DAY, CFG))

    def test_unit_norms_are_valid(self):
        self.assertEqual(gated_share(history(norm=1, last_norm=1, last_value=1), DAY, CFG), 1.0)

    def test_zero_norm_day_is_none_even_without_the_ratio_rule(self):
        no_ratio = CFG.model_copy(update={'gdelt_min_norm_ratio': 0.0})
        self.assertIsNone(gated_share(history(last_norm=0), DAY, no_ratio))

    def test_zero_norm_days_do_not_count_as_baseline(self):
        points = history(days=CFG.gdelt_min_baseline_days)
        points[0] = VolumePoint(points[0].ts, 0, 0)
        self.assertIsNone(gated_share(points, DAY, CFG))

    def test_baseline_window_includes_its_first_day(self):
        tight = CFG.model_copy(update={'gdelt_baseline_days': 30, 'gdelt_min_baseline_days': 30})
        self.assertEqual(gated_share(history(days=30), DAY, tight), 0.01)

    def test_baseline_ignores_points_outside_its_window(self):
        points = [VolumePoint(DAY - timedelta(days=CFG.gdelt_baseline_days + 1), 1, 10 ** 9),
                  *history(days=CFG.gdelt_min_baseline_days)]
        self.assertEqual(gated_share(points, DAY, CFG), 0.01)


class FakeGdelt:
    def __init__(self, points=None, fail=None):
        self.points, self.fail, self.queries = points or history(), fail or {}, []

    def timeline(self, query, start, end, resolution='day', *, deadline=None):
        self.queries.append((query, start, end, resolution))
        if query in self.fail:
            raise self.fail[query]
        return [p for p in self.points if start <= p.ts < end]


def stored(db):
    state = get(db, StageState, name=STATE_NAME)
    return state.data['days'] if state else {}


class GdeltRoundTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        t0 = datetime(2026, 11, 1)
        a, b, c = theme(1, t0), theme(2, t0), theme(3, t0, status='dormant')
        store(self.db, themes=[a.model_copy(update={'keywords': ['nuclear', 'SMR']}),
                               b.model_copy(update={'keywords': ['核电']}),
                               c.model_copy(update={'keywords': ['uranium']})])

    def test_writes_the_previous_utc_day_for_active_themes(self):
        client = FakeGdelt()
        result = run_gdelt_breadth_round(self.db, DEFAULTS, client, now=NOW)
        self.assertTrue(result.ok)
        self.assertEqual(result.saved, 1)
        self.assertEqual(stored(self.db)['20261209'], {hexid('th', 1): 0.01, hexid('th', 2): None})
        (query, start, end, resolution), = client.queries
        oldest = DAY - timedelta(days=CFG.gdelt_catch_up_days - 1)
        self.assertEqual((start, end, resolution),
                         (oldest - timedelta(days=CFG.gdelt_baseline_days), DAY + timedelta(days=1), 'day'))
        self.assertIn('nuclear', query)

    def test_rerun_skips_themes_already_done(self):
        run_gdelt_breadth_round(self.db, DEFAULTS, FakeGdelt(), now=NOW)
        client = FakeGdelt()
        run_gdelt_breadth_round(self.db, DEFAULTS, client, now=NOW)
        self.assertEqual(client.queries, [])

    def test_a_rate_limit_or_block_stops_the_run_and_keeps_nothing_for_the_rest(self):
        for error in (GdeltRateLimited('429'), GdeltBlocked('403')):
            with self.subTest(error=error):
                client = FakeGdelt(fail={'(nuclear OR SMR) sourcelang:english': error})
                result = run_gdelt_breadth_round(self.db, DEFAULTS, client, now=NOW)
                self.assertFalse(result.ok)
                self.assertEqual(stored(self.db), {})
                self.assertEqual(len(client.queries), 1)

    def test_days_a_stopped_run_missed_are_caught_up_with_one_request_per_theme(self):
        upsert(self.db, StageState(name=STATE_NAME, data={'days': {
            '20261208': {hexid('th', 1): 0.5, hexid('th', 2): None}}}))
        client = FakeGdelt()
        run_gdelt_breadth_round(self.db, DEFAULTS, client, now=NOW)
        days = stored(self.db)
        self.assertEqual(days['20261208'][hexid('th', 1)], 0.5)
        self.assertEqual(days['20261209'][hexid('th', 1)], 0.01)
        self.assertEqual(days['20261207'][hexid('th', 1)], 0.005)
        self.assertEqual(len(client.queries), 1)
        again = FakeGdelt()
        run_gdelt_breadth_round(self.db, DEFAULTS, again, now=NOW)
        self.assertEqual(again.queries, [])

    def test_a_failure_that_may_pass_is_asked_again_and_the_run_goes_on(self):
        down = FakeGdelt(fail={'(nuclear OR SMR) sourcelang:english': GdeltError('HTTP 503 after 4 attempts')})
        result = run_gdelt_breadth_round(self.db, DEFAULTS, down, now=NOW)
        self.assertEqual((result.ok, result.skipped), (True, ['gdelt_breadth: a theme query failed; see the log']))
        self.assertEqual(stored(self.db)['20261209'], {hexid('th', 2): None})
        run_gdelt_breadth_round(self.db, DEFAULTS, FakeGdelt(), now=NOW)
        self.assertEqual(stored(self.db)['20261209'], {hexid('th', 1): 0.01, hexid('th', 2): None})

    def test_a_query_that_fails_day_after_day_is_noted_for_a_few_days_and_still_asked(self):
        down = FakeGdelt(fail={'(nuclear OR SMR) sourcelang:english': GdeltError('timed out after 4 attempts')})
        limit = CFG.gdelt_failed_runs_noted
        noted = [run_gdelt_breadth_round(self.db, DEFAULTS, down, now=NOW + timedelta(days=d)).skipped
                 for d in range(limit + 2)]
        note = ['gdelt_breadth: a theme query failed; see the log']
        self.assertEqual(noted, [note] * limit + [[], []])
        self.assertEqual(len(down.queries), limit + 2)
        later = NOW + timedelta(days=limit + 2)
        run_gdelt_breadth_round(self.db, DEFAULTS, FakeGdelt(), now=later)
        again = run_gdelt_breadth_round(self.db, DEFAULTS, down, now=later + timedelta(days=1))
        self.assertEqual(again.skipped, note)

    def test_a_run_without_any_answer_fails_every_time(self):
        store(self.db, themes=[theme(9, DAY).model_copy(update={'keywords': ['chips']})])
        queries = ('(nuclear OR SMR) sourcelang:english', 'chips sourcelang:english')
        down = FakeGdelt(fail=dict.fromkeys(queries, GdeltError('HTTP 503 after 4 attempts')))
        for day in range(CFG.gdelt_failed_runs_noted + 2):
            result = run_gdelt_breadth_round(self.db, DEFAULTS, down, now=NOW + timedelta(days=day))
            self.assertFalse(result.ok)
            self.assertEqual(result.errors, ['gdelt_breadth: GDELT answered no query; see the log'])
        self.assertEqual({q[0] for q in down.queries}, set(queries))
        one_down = FakeGdelt(fail={queries[0]: GdeltError('HTTP 503 after 4 attempts')})
        self.assertTrue(run_gdelt_breadth_round(self.db, DEFAULTS, one_down, now=NOW + timedelta(days=20)).ok)

    def test_an_answer_too_coarse_is_none_for_good(self):
        client = FakeGdelt(fail={'(nuclear OR SMR) sourcelang:english': GdeltCoarseResolution('weekly')})
        run_gdelt_breadth_round(self.db, DEFAULTS, client, now=NOW)
        self.assertIsNone(stored(self.db)['20261209'][hexid('th', 1)])

    def test_a_rejected_query_is_none_for_good_and_the_run_goes_on(self):
        client = FakeGdelt(fail={'(nuclear OR SMR) sourcelang:english': GdeltQueryError('bad')})
        result = run_gdelt_breadth_round(self.db, DEFAULTS, client, now=NOW)
        self.assertTrue(result.ok)
        self.assertEqual(result.skipped, ['gdelt_breadth: a theme query failed; see the log'])
        self.assertEqual(stored(self.db)['20261209'], {hexid('th', 1): None, hexid('th', 2): None})

    def test_old_days_are_pruned(self):
        old = {f'202611{d:02d}': {} for d in range(1, 30)}
        upsert(self.db, StageState(name=STATE_NAME, data={'days': old}))
        settings = IntelSettings.model_validate({'attention': {'gdelt_keep_days': 2, 'gdelt_catch_up_days': 1}})
        run_gdelt_breadth_round(self.db, settings, FakeGdelt(), now=NOW)
        self.assertEqual(sorted(stored(self.db)), ['20261129', '20261209'])


class FillRowsTest(IntelDbTestCase):
    def test_rows_reading_the_day_get_its_share_and_set_values_stay(self):
        t1 = hexid('th', 1)
        store(self.db, themes=[theme(1, datetime(2026, 11, 1)).model_copy(update={'keywords': ['nuclear']})])
        rows = {datetime(2026, 12, 9, 23): None, datetime(2026, 12, 10, 5): 0.5, datetime(2026, 12, 10, 4): None,
                datetime(2026, 12, 10, 23): None}
        for ts, value in rows.items():
            upsert(self.db, ThemeMetric(theme_id=t1, period='hour', ts=ts, gdelt_volume=value))
        upsert(self.db, ThemeMetric(theme_id=t1, period='day', ts=datetime(2026, 12, 10)))
        upsert(self.db, ThemeMetric(theme_id=t1, period='day', ts=datetime(2026, 12, 9)))
        run_gdelt_breadth_round(self.db, DEFAULTS, FakeGdelt(), now=datetime(2026, 12, 11, 6))
        got = {(r.period, r.ts): r.gdelt_volume for r in find(self.db, ThemeMetric, {})}
        self.assertEqual(got[('hour', datetime(2026, 12, 9, 23))], 0.01)
        self.assertEqual(got[('hour', datetime(2026, 12, 10, 4))], 0.01)
        self.assertEqual(got[('hour', datetime(2026, 12, 10, 5))], 0.5)
        self.assertIsNone(got[('hour', datetime(2026, 12, 10, 23))])
        self.assertEqual(got[('day', datetime(2026, 12, 10))], 0.01)
        self.assertEqual(got[('day', datetime(2026, 12, 9))], 0.005)


if __name__ == '__main__':
    unittest.main()
