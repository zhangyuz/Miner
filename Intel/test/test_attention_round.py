"""WP5.1 hourly theme metrics round against the test Mongo."""
import math
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from celery.exceptions import SoftTimeLimitExceeded

from intel.config import DEFAULTS, IntelSettings
from intel.contracts import Period, StageState, ThemeMetric
from intel.scoring import gdelt_breadth
from intel.scoring.attention import (RoundContext, ThemeData, attention_trend, due_hours, hourly_series, quiet_dates,
                                     quiet_hours, run_theme_metrics_round, theme_families, trend_start)
from intel.store import find, upsert

from _intel_testdb import IntelDbTestCase
from _scoring_kit import hexid, insert_bars, item, source, store, story, theme, weekdays, x_author

CFG = DEFAULTS.attention
NOW = datetime(2026, 12, 10, 15, 20)
END = datetime(2026, 12, 10, 15)
T1 = hexid('th', 1)


def weekend_hours(start, end):
    """The quiet hours of a test without benchmark bars: New York weekends."""
    days = quiet_dates(start.date() - timedelta(days=1), end.date() + timedelta(days=1), ())
    return quiet_hours(start, end, days, DEFAULTS.lifecycle.market_tz)


def hourly(db, theme_id=T1):
    return {r.ts: r for r in find(db, ThemeMetric, {'theme_id': theme_id, 'period': Period.HOUR.value})}


class DueHoursTest(unittest.TestCase):
    def test_backfill_missing_and_refresh_newest(self):
        first = END - timedelta(hours=6)
        stored = [END - timedelta(hours=h) for h in (6, 5, 4, 2, 1)]
        got = due_hours(stored, first, END, CFG)
        self.assertEqual(got, [END - timedelta(hours=3), END - timedelta(hours=2), END - timedelta(hours=1)])

    def test_never_before_the_first_hour(self):
        got = due_hours([], END - timedelta(hours=2, minutes=30), END, CFG)
        self.assertEqual(got[0], END - timedelta(hours=3))

    def test_every_missing_hour_of_the_known_window_is_due_however_old(self):
        window = (CFG.baseline_days + 1) * 24
        stored = [END - timedelta(hours=h) for h in range(1, window + 1) if not 100 <= h < 110]
        got = due_hours(stored, END - timedelta(days=90), END, CFG)
        self.assertEqual(got, [*(END - timedelta(hours=h) for h in range(109, 99, -1)),
                               *(END - timedelta(hours=h) for h in range(CFG.refresh_hours, 0, -1))])

    def test_a_theme_without_rows_is_filled_over_its_known_window(self):
        old_theme = END - timedelta(days=300)
        got = due_hours([], old_theme, END, CFG)
        self.assertEqual((got[0], len(got)), (END - timedelta(days=CFG.baseline_days + 1),
                                              (CFG.baseline_days + 1) * 24))
        got = due_hours([], old_theme, END, CFG, covered_from=END - timedelta(days=5, minutes=30))
        self.assertEqual(got[0], END - timedelta(days=5, hours=1))


class TrendWindowTest(unittest.TestCase):
    def test_the_series_covers_the_baseline_plus_one_day(self):
        self.assertEqual(trend_start(END + timedelta(minutes=20), CFG), END - timedelta(days=CFG.baseline_days + 1))
        series = hourly_series({}, END - timedelta(days=90), END, CFG)
        self.assertEqual(len(series), (CFG.baseline_days + 1) * 24)


def hourly_items(story_id, start, end, author='syn_steady'):
    out, at = [], start
    while at < end:
        out.append(item(story_id, at + timedelta(minutes=5), author))
        at += timedelta(hours=1)
    return out


class NothingDueTest(IntelDbTestCase):
    def test_a_theme_born_this_hour_has_no_row_yet(self):
        store(self.db, themes=[theme(1, END + timedelta(minutes=10))])
        self.assertEqual(run_theme_metrics_round(self.db, DEFAULTS, now=NOW).saved, 0)


class TimeLimitTest(IntelDbTestCase):
    def test_a_soft_time_limit_is_not_swallowed_as_a_theme_failure(self):
        store(self.db, themes=[theme(1, END - timedelta(days=2)), theme(2, END - timedelta(days=2))])
        with patch('intel.scoring.attention.update_hourly', side_effect=SoftTimeLimitExceeded()) as update, \
                self.assertRaises(SoftTimeLimitExceeded):
            run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(update.call_count, 1)


class ColdStartTest(IntelDbTestCase):
    def test_old_theme_right_after_collection_start_has_no_trend(self):
        collection = END - timedelta(days=3)
        st = story(1, collection, END, primary=T1)
        store(self.db, themes=[theme(1, END - timedelta(days=200))], stories=[st],
              items=hourly_items(st.story_id, collection, END))
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        last = hourly(self.db)[END - timedelta(hours=1)]
        self.assertEqual(last.mentions_w, 1.0)
        self.assertEqual((last.attn_ratio, last.attn_accel, last.attn_z30), (None, None, None))

    def test_new_theme_with_ten_day_old_stories_is_backfilled_whole_after_warm_up(self):
        collection = END - timedelta(days=20)
        born = END - timedelta(days=10)
        other = story(9, collection, collection)
        st = story(1, born, END, primary=T1)
        store(self.db, themes=[theme(1, born)], stories=[other, st],
              items=[item(other.story_id, collection, 'syn_first'), *hourly_items(st.story_id, born, END)])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        rows = hourly(self.db)
        self.assertEqual(min(rows), born)
        self.assertEqual(len(rows), 10 * 24)
        steady = {ts: 1.0 for ts in rows}
        expected = attention_trend(steady, born, END, CFG, covered_from=collection,
                                   quiet=weekend_hours(collection, END))
        last = rows[END - timedelta(hours=1)]
        self.assertAlmostEqual(last.attn_ratio, expected.attn_ratio)
        self.assertLess(last.attn_ratio, 2.0)


class BackfillTrendTest(IntelDbTestCase):
    def test_a_backfilled_hour_reads_its_whole_trend_window(self):
        first = END - timedelta(days=40)
        store(self.db, themes=[theme(1, first)])
        gap = END - timedelta(hours=72)
        seeded = {first + timedelta(hours=h): 10.0 for h in range(int((gap - first).total_seconds() // 3600))}
        for ts, value in seeded.items():
            upsert(self.db, ThemeMetric(theme_id=T1, period='hour', ts=ts, mentions_w=value))
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        expected = attention_trend(seeded, first, gap + timedelta(hours=1), CFG, covered_from=None)
        got = hourly(self.db)[gap]
        self.assertEqual((got.attn_ratio, got.attn_accel, got.attn_z30),
                         (expected.attn_ratio, expected.attn_accel, expected.attn_z30))


class OldGapTest(IntelDbTestCase):
    def test_a_gap_older_than_three_days_is_filled_from_the_items(self):
        first = END - timedelta(days=40)
        st = story(1, first, END, primary=T1)
        store(self.db, themes=[theme(1, first)], stories=[st], items=hourly_items(st.story_id, first, END))
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        hole = [END - timedelta(hours=h) for h in range(100, 110)]
        self.db['intel_theme_metric'].delete_many({'ts': {'$in': hole}})
        result = run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        rows = hourly(self.db)
        self.assertEqual(result.saved, len(hole) + CFG.refresh_hours)
        self.assertEqual([rows[h].mentions_w for h in hole], [1.0] * len(hole))
        self.assertAlmostEqual(rows[END - timedelta(hours=1)].attn_ratio, 1.0)


class QuietHoursRoundTest(IntelDbTestCase):
    def test_a_weekday_without_a_benchmark_bar_is_quiet_once_a_later_session_exists(self):
        days = [d for d in weekdays(date(2026, 11, 2), 22) if d != date(2026, 11, 26)]
        insert_bars(self.db, 'SPY', days, [100.0] * len(days))
        quiet = RoundContext(self.db, DEFAULTS).quiet(datetime(2026, 11, 25), datetime(2026, 12, 1))
        self.assertIn(datetime(2026, 11, 26, 5), quiet)
        self.assertIn(datetime(2026, 11, 28, 12), quiet)
        self.assertNotIn(datetime(2026, 11, 25, 15), quiet)
        self.assertNotIn(datetime(2026, 11, 27, 15), quiet)


class RetentionTest(IntelDbTestCase):
    def test_hourly_rows_older_than_the_keep_days_are_deleted_and_daily_rows_stay(self):
        keep = END - timedelta(days=CFG.hourly_keep_days)
        for ts in (keep - timedelta(hours=1), keep):
            upsert(self.db, ThemeMetric(theme_id=T1, period='hour', ts=ts, mentions_w=1.0))
        upsert(self.db, ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 1, 5), mentions_w=1.0))
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(sorted(hourly(self.db)), [keep])
        self.assertEqual(self.db['intel_theme_metric'].count_documents({'period': 'day'}), 1)

    def test_the_keep_days_must_outlast_a_rebuild_read(self):
        with self.assertRaises(ValueError):
            IntelSettings.model_validate({'attention': {'hourly_keep_days': 2 * (CFG.baseline_days + 1)}})


class FamiliesTest(unittest.TestCase):
    def test_merged_themes_follow_to_the_live_root(self):
        t0 = datetime(2026, 12, 1)
        a = theme(1, t0)
        b = theme(2, t0, status='merged', merged_into=a.theme_id)
        c = theme(3, t0, status='merged', merged_into=b.theme_id)
        d = theme(4, t0)
        self.assertEqual(theme_families([a, b, c, d]),
                         {a.theme_id: frozenset({a.theme_id, b.theme_id, c.theme_id}),
                          d.theme_id: frozenset({d.theme_id})})

    def test_dangling_merge_has_no_family(self):
        t0 = datetime(2026, 12, 1)
        lost = theme(5, t0, status='merged', merged_into=hexid('th', 99))
        self.assertEqual(theme_families([lost]), {})


class HourlyRoundTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.first = END - timedelta(hours=4)
        st = story(1, self.first, END, primary=T1)
        store(self.db, themes=[theme(1, self.first)], stories=[st], items=[
            item(st.story_id, END - timedelta(hours=3, minutes=50), 'syn_alice', stance='bullish'),
            item(st.story_id, END - timedelta(hours=3, minutes=40), 'syn_alice', stance='bullish'),
            item(st.story_id, END - timedelta(hours=1, minutes=10), 'syn_bob', stance='bearish'),
            item(st.story_id, END - timedelta(minutes=30), 'syn_carol')])

    def test_rows_for_every_hour_since_the_theme_appeared(self):
        result = run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        rows = hourly(self.db)
        self.assertEqual(sorted(rows), [self.first + timedelta(hours=h) for h in range(4)])
        self.assertEqual(result.saved, 4)
        self.assertEqual([rows[h].mentions_w for h in sorted(rows)], [1.0, 0.0, 1.0, 1.0])
        self.assertEqual(rows[self.first].authors, 1.0)
        self.assertEqual(rows[self.first].sentiment, 1.0)
        self.assertEqual(rows[self.first].new_authors, 1.0)

    def test_empty_hour_is_zero_with_none_ratios_and_no_nan(self):
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        empty = hourly(self.db)[self.first + timedelta(hours=1)]
        self.assertEqual((empty.mentions_w, empty.authors, empty.new_authors, empty.source_kinds),
                         (0.0, 0.0, 0.0, 0.0))
        self.assertIsNone(empty.diffusion)
        self.assertIsNone(empty.sentiment)
        raw = self.db['intel_theme_metric'].find_one({'ts': empty.ts})
        for name, value in raw.items():
            if isinstance(value, float):
                self.assertTrue(math.isfinite(value), name)

    def test_item_at_or_after_as_of_changes_nothing(self):
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        before = {ts: row.model_dump() for ts, row in hourly(self.db).items()}
        store(self.db, items=[item(hexid('st', 1), END, 'syn_late', stance='bearish'),
                              item(hexid('st', 1), END + timedelta(minutes=5), 'syn_later')])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual({ts: row.model_dump() for ts, row in hourly(self.db).items()}, before)

    def test_rerun_is_idempotent(self):
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        first = sorted(self.db['intel_theme_metric'].find({}, {'_id': 0}), key=lambda d: d['ts'])
        again = run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        second = sorted(self.db['intel_theme_metric'].find({}, {'_id': 0}), key=lambda d: d['ts'])
        self.assertEqual(first, second)
        self.assertEqual(again.saved, CFG.refresh_hours)

    def test_late_item_lands_in_a_refreshed_hour_only(self):
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        store(self.db, items=[item(hexid('st', 1), self.first + timedelta(minutes=5), 'syn_dave'),
                              item(hexid('st', 1), END - timedelta(minutes=5), 'syn_erin')])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        rows = hourly(self.db)
        self.assertEqual(rows[self.first].mentions_w, 1.0)
        self.assertEqual(rows[END - timedelta(hours=1)].mentions_w, 2.0)

    def test_trend_fields_follow_the_series(self):
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertIsNone(hourly(self.db)[END - timedelta(hours=1)].attn_ratio)
        settings = IntelSettings.model_validate({'attention': {'min_long_ewma': 0.001, 'min_history_days': 0}})
        run_theme_metrics_round(self.db, settings, now=NOW)
        last = hourly(self.db)[END - timedelta(hours=1)]
        self.assertGreater(last.attn_ratio, 1.0)
        self.assertIsNone(last.attn_z30)
        self.assertAlmostEqual(last.age_days, 4 / 24)
        self.assertFalse(last.reactivated)


class MembershipTest(IntelDbTestCase):
    def test_merged_theme_stories_count_for_the_survivor_and_the_loser_gets_no_rows(self):
        t0 = END - timedelta(hours=1)
        loser = theme(2, t0, status='merged', merged_into=T1)
        st = story(2, t0, primary=loser.theme_id)
        store(self.db, themes=[theme(1, t0), loser], stories=[st],
              items=[item(st.story_id, t0 + timedelta(minutes=1), 'syn_alice')])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(hourly(self.db)[t0].mentions_w, 1.0)
        self.assertEqual(hourly(self.db, loser.theme_id), {})

    def test_a_merge_restates_the_survivors_whole_window_once(self):
        first = END - timedelta(days=10)
        mine, theirs = story(1, first, END, primary=T1), story(2, first, END, primary=hexid('th', 2))
        store(self.db, themes=[theme(1, first), theme(2, first)], stories=[mine, theirs],
              items=[*hourly_items(mine.story_id, first, END, 'syn_mine'),
                     *hourly_items(theirs.story_id, first, END, 'syn_theirs')])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(hourly(self.db)[first].mentions_w, 1.0)
        upsert(self.db, theme(2, first, status='merged', merged_into=T1))
        merged = run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        rows = hourly(self.db)
        self.assertEqual({rows[h].mentions_w for h in rows}, {2.0})
        self.assertEqual(merged.saved, 10 * 24)
        steady = attention_trend({h: 2.0 for h in rows}, first, END, CFG, covered_from=first,
                                 quiet=weekend_hours(first, END))
        self.assertAlmostEqual(rows[END - timedelta(hours=1)].attn_ratio, steady.attn_ratio)
        self.assertEqual(run_theme_metrics_round(self.db, DEFAULTS, now=NOW).saved, CFG.refresh_hours)

    def test_a_catch_up_of_an_older_day_leaves_the_later_hours_to_the_next_round(self):
        first = END - timedelta(days=10)
        mine, theirs = story(1, first, END, primary=T1), story(2, first, END, primary=hexid('th', 2))
        store(self.db, themes=[theme(1, first), theme(2, first)], stories=[mine, theirs],
              items=[*hourly_items(mine.story_id, first, END, 'syn_mine'),
                     *hourly_items(theirs.story_id, first, END, 'syn_theirs')])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        upsert(self.db, theme(2, first, status='merged', merged_into=T1))
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW - timedelta(days=5))
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual({row.mentions_w for row in hourly(self.db).values()}, {2.0})

    def test_overlapping_rounds_keep_each_others_families(self):
        t0 = END - timedelta(hours=1)
        store(self.db, themes=[theme(1, t0), theme(2, t0, status='merged', merged_into=T1),
                               theme(3, t0), theme(4, t0, status='merged', merged_into=hexid('th', 3))])
        one, other = RoundContext(self.db, DEFAULTS), RoundContext(self.db, DEFAULTS)
        one.record_family(T1)
        other.record_family(hexid('th', 3))
        after = RoundContext(self.db, DEFAULTS)
        self.assertEqual([after.family_changed(t) for t in (T1, hexid('th', 3))], [False, False])

    def test_dormant_theme_gets_no_rows(self):
        t0 = END - timedelta(hours=2)
        store(self.db, themes=[theme(1, t0, status='dormant')])
        self.assertEqual(run_theme_metrics_round(self.db, DEFAULTS, now=NOW).saved, 0)
        self.assertEqual(hourly(self.db), {})

    def test_secondary_story_and_source_weight(self):
        t0 = END - timedelta(hours=1)
        st = story(3, t0, primary=hexid('th', 7), secondary=[T1])
        store(self.db, themes=[theme(1, t0), theme(7, t0)], stories=[st],
              sources=[source('xlist:9', 'x_list', weight=3.0)],
              items=[item(st.story_id, t0 + timedelta(minutes=1), 'syn_alice', source_key='xlist:9')])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(hourly(self.db)[t0].mentions_w, 3.0 * CFG.secondary_weight)
        self.assertEqual(hourly(self.db, hexid('th', 7))[t0].mentions_w, 3.0)

    def test_merged_story_items_are_not_counted_twice(self):
        t0 = END - timedelta(hours=1)
        live = story(4, t0, primary=T1)
        gone = story(5, t0, primary=T1, merged_into=live.story_id)
        store(self.db, themes=[theme(1, t0)], stories=[live, gone],
              items=[item(live.story_id, t0 + timedelta(minutes=1), 'syn_alice'),
                     item(gone.story_id, t0 + timedelta(minutes=2), 'syn_bob')])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(hourly(self.db)[t0].mentions_w, 1.0)


class DiffusionAndNewsTest(IntelDbTestCase):
    def test_big_accounts_news_share_and_tiers(self):
        t0 = END - timedelta(hours=1)
        st = story(6, t0, primary=T1)
        other = story(7, t0)
        store(self.db, themes=[theme(1, t0)], stories=[st, other],
              authors=[x_author('syn_big', 500_000), x_author('syn_small', 900)],
              items=[item(st.story_id, t0 + timedelta(minutes=1), 'syn_big'),
                     item(st.story_id, t0 + timedelta(minutes=2), 'syn_small'),
                     item(st.story_id, t0 + timedelta(minutes=3), '', kind='news', source_key='rss:wire'),
                     *(item(other.story_id, t0 + timedelta(minutes=4 + n), '', kind='news',
                            source_key='rss:wire') for n in range(3))])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        row = hourly(self.db)[t0]
        self.assertEqual(row.source_kinds, 3.0)
        self.assertAlmostEqual(row.diffusion, 2 / 3)
        self.assertEqual(row.news_share, 0.25)
        self.assertEqual(row.authors, 2.0)

    def test_big_account_threshold_is_inclusive_and_unknown_authors_are_niche(self):
        t0 = END - timedelta(hours=1)
        st = story(6, t0, primary=T1)
        store(self.db, themes=[theme(1, t0)], stories=[st],
              authors=[x_author('syn_edge', CFG.big_account_followers)],
              items=[item(st.story_id, t0 + timedelta(minutes=1), 'syn_edge'),
                     item(st.story_id, t0 + timedelta(minutes=2), 'syn_unknown')])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(hourly(self.db)[t0].diffusion, 0.5)
        low_bar = IntelSettings.model_validate({'attention': {'big_account_followers': 1}})
        run_theme_metrics_round(self.db, low_bar, now=NOW)
        self.assertEqual(hourly(self.db)[t0].diffusion, 0.5)

    def test_new_authors_use_the_thirty_day_lookback(self):
        t0 = END - timedelta(hours=1)
        old = story(8, t0 - timedelta(days=40), primary=T1)
        recent = story(9, t0 - timedelta(days=10), primary=T1)
        now_story = story(10, t0, primary=T1)
        store(self.db, themes=[theme(1, t0 - timedelta(days=45))], stories=[old, recent, now_story],
              items=[item(old.story_id, t0 - timedelta(days=40), 'syn_old'),
                     item(recent.story_id, t0 - timedelta(days=10), 'SYN_Recent '),
                     item(now_story.story_id, t0 + timedelta(minutes=1), 'syn_old'),
                     item(now_story.story_id, t0 + timedelta(minutes=2), 'syn_recent'),
                     item(now_story.story_id, t0 + timedelta(minutes=3), 'syn_new')])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        row = hourly(self.db)[t0]
        self.assertEqual((row.authors, row.new_authors), (3.0, 2.0))


    def test_a_non_ascii_byline_seen_before_in_other_case_is_not_new(self):
        t0 = END - timedelta(hours=1)
        before = story(11, t0 - timedelta(days=5), primary=T1)
        now_story = story(12, t0, primary=T1)
        store(self.db, themes=[theme(1, t0 - timedelta(days=6))], stories=[before, now_story],
              items=[item(before.story_id, t0 - timedelta(days=5), 'ÉLODIE DURAND', kind='news',
                          source_key='rss:wire'),
                     item(now_story.story_id, t0 + timedelta(minutes=1), 'Élodie Durand', kind='news',
                          source_key='rss:wire')])
        data = ThemeData(self.db, DEFAULTS, frozenset({T1}), t0, END, {})
        self.assertEqual(len(data.prior), 1)
        got = data.counts(t0, END, CFG)
        self.assertEqual((got.authors, got.new_authors), (1, 0))


class GdeltTest(IntelDbTestCase):
    def test_share_of_the_previous_utc_day_or_none(self):
        t0 = END - timedelta(hours=1)
        store(self.db, themes=[theme(1, t0)])
        upsert(self.db, StageState(name=gdelt_breadth.STATE_NAME, data={'days': {
            '20261209': {T1: 0.002}, '20261210': {T1: 0.9}}}))
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(hourly(self.db)[t0].gdelt_volume, 0.002)

    def test_missing_day_or_invalid_value_is_none_never_zero(self):
        t0 = END - timedelta(hours=1)
        store(self.db, themes=[theme(1, t0)])
        upsert(self.db, StageState(name=gdelt_breadth.STATE_NAME, data={'days': {'20261209': {T1: None}}}))
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertIsNone(hourly(self.db)[t0].gdelt_volume)


if __name__ == '__main__':
    unittest.main()
