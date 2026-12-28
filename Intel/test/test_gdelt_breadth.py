import unittest
from datetime import datetime, timedelta

from intel.config import DEFAULTS
from intel.contracts import StageState, ThemeMetric
from intel.ingest.gdelt import GdeltError, GdeltQueryError, GdeltRefused, VolumePoint
from intel.scoring.gdelt_breadth import (BASELINE_DAYS, CATCH_UP_DAYS, FAILED_RUNS_NOTED, MIN_BASELINE_DAYS, STATE_NAME,
                                         gated_share, run_gdelt_breadth_round)
from intel.store import find, get, upsert

from _intel_testdb import IntelDbTestCase
from _scoring_kit import hexid, store, theme

DAY = datetime(2026, 12, 9)
NOW = datetime(2026, 12, 10, 6, 0)


def history(norm=1000, days=90, last_norm=1000, last_value=10):
    points = [VolumePoint(DAY - timedelta(days=d), 5, norm) for d in range(days, 0, -1)]
    return points + [VolumePoint(DAY, last_value, last_norm)]


class GatedShareTest(unittest.TestCase):
    def test_valid_day_gives_the_share(self):
        self.assertEqual(gated_share(history(), DAY), 0.01)

    def test_norm_below_half_the_median_is_none(self):
        self.assertIsNone(gated_share(history(last_norm=499), DAY))
        self.assertEqual(gated_share(history(last_norm=500), DAY), 10 / 500)

    def test_a_quiet_weekend_is_measured_against_other_weekends(self):
        def weekly(last_day, weekend_norm, last_norm):
            points = [VolumePoint(day, 5, weekend_norm if day.weekday() >= 5 else 1000)
                      for day in (last_day - timedelta(days=d) for d in range(90, 0, -1))]
            return points + [VolumePoint(last_day, 10, last_norm)]
        for weekend_day in (datetime(2026, 12, 5), datetime(2026, 12, 6)):
            with self.subTest(day=weekend_day):
                self.assertEqual(gated_share(weekly(weekend_day, 400, 400), weekend_day), 10 / 400)
                self.assertEqual(gated_share(weekly(weekend_day, 400, 200), weekend_day), 10 / 200)
                self.assertIsNone(gated_share(weekly(weekend_day, 400, 199), weekend_day))
        self.assertIsNone(gated_share(weekly(DAY, 400, 499), DAY))

    def test_too_short_baseline_is_none(self):
        days = MIN_BASELINE_DAYS
        self.assertIsNone(gated_share(history(days=days - 1), DAY))
        self.assertIsNotNone(gated_share(history(days=days), DAY))


class FakeGdelt:
    def __init__(self, points=None, fail=None):
        self.points, self.fail, self.queries = points or history(), fail or {}, []

    def daily(self, query, start, end):
        self.queries.append((query, start, end))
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
        (query, start, end), = client.queries
        oldest = DAY - timedelta(days=CATCH_UP_DAYS - 1)
        self.assertEqual((start, end), (oldest - timedelta(days=BASELINE_DAYS), DAY + timedelta(days=1)))
        self.assertIn('nuclear', query)

    def test_a_refusal_stops_the_run_and_keeps_nothing_for_the_rest(self):
        client = FakeGdelt(fail={'(nuclear OR SMR) sourcelang:english': GdeltRefused('429')})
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

    def test_a_run_without_any_answer_fails_every_time(self):
        store(self.db, themes=[theme(9, DAY).model_copy(update={'keywords': ['chips']})])
        queries = ('(nuclear OR SMR) sourcelang:english', 'chips sourcelang:english')
        down = FakeGdelt(fail=dict.fromkeys(queries, GdeltError('HTTP 503 after 4 attempts')))
        for day in range(FAILED_RUNS_NOTED + 2):
            result = run_gdelt_breadth_round(self.db, DEFAULTS, down, now=NOW + timedelta(days=day))
            self.assertFalse(result.ok)
            self.assertEqual(result.errors, ['gdelt_breadth: GDELT answered no query; see the log'])
        self.assertEqual({q[0] for q in down.queries}, set(queries))
        one_down = FakeGdelt(fail={queries[0]: GdeltError('HTTP 503 after 4 attempts')})
        self.assertTrue(run_gdelt_breadth_round(self.db, DEFAULTS, one_down, now=NOW + timedelta(days=20)).ok)

    def test_a_rejected_query_is_none_for_good_and_the_run_goes_on(self):
        client = FakeGdelt(fail={'(nuclear OR SMR) sourcelang:english': GdeltQueryError('bad')})
        result = run_gdelt_breadth_round(self.db, DEFAULTS, client, now=NOW)
        self.assertTrue(result.ok)
        self.assertEqual(result.skipped, ['gdelt_breadth: a theme query failed; see the log'])
        self.assertEqual(stored(self.db)['20261209'], {hexid('th', 1): None, hexid('th', 2): None})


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
