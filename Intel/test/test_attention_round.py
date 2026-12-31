import math
import unittest
from datetime import datetime, timedelta

from intel.config import DEFAULTS
from intel.contracts import Period, StageState, Theme, ThemeMetric
from intel.scoring import gdelt_breadth
from intel.scoring.attention import NEW_AUTHOR_DAYS
from intel.scoring.hourly import (HOURLY_KEEP_DAYS, REFRESH_HOURS, RoundContext, run_theme_metrics_round,
                                  theme_families)
from intel.store import find, set_fields, upsert

from _intel_testdb import IntelDbTestCase
from _scoring_kit import hexid, item, source, store, story, theme, x_author

NOW = datetime(2026, 12, 10, 15, 20)
END = datetime(2026, 12, 10, 15)
T1 = hexid('th', 1)


def hourly(db, theme_id=T1):
    return {r.ts: r for r in find(db, ThemeMetric, {'theme_id': theme_id, 'period': Period.HOUR.value})}


def hourly_items(story_id, start, end, author='syn_steady'):
    out, at = [], start
    while at < end:
        out.append(item(story_id, at + timedelta(minutes=5), author))
        at += timedelta(hours=1)
    return out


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


class RetentionTest(IntelDbTestCase):
    def test_hourly_rows_older_than_the_keep_days_are_deleted_and_daily_rows_stay(self):
        keep = END - timedelta(days=HOURLY_KEEP_DAYS)
        for ts in (keep - timedelta(hours=1), keep):
            upsert(self.db, ThemeMetric(theme_id=T1, period='hour', ts=ts, mentions_w=1.0))
        upsert(self.db, ThemeMetric(theme_id=T1, period='day', ts=datetime(2026, 1, 5), mentions_w=1.0))
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(sorted(hourly(self.db)), [keep])
        self.assertEqual(self.db['intel_theme_metric'].count_documents({'period': 'day'}), 1)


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

    def test_only_authors_unseen_for_a_month_are_new(self):
        t0 = END - timedelta(hours=1)
        st = story(8, t0 - timedelta(days=40), END, primary=hexid('th', 8))
        month_ago = t0 - timedelta(days=NEW_AUTHOR_DAYS)
        store(self.db, themes=[theme(8, t0)], stories=[st], items=[
            item(st.story_id, month_ago - timedelta(minutes=1), 'syn_gone'),
            item(st.story_id, month_ago + timedelta(minutes=1), 'syn_known', stance='bullish'),
            *(item(st.story_id, t0 + timedelta(minutes=1), author) for author in ('syn_gone', 'syn_known', 'syn_new'))])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        row = hourly(self.db, hexid('th', 8))[t0]
        self.assertEqual((row.authors, row.new_authors), (3.0, 2.0))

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
        self.assertEqual(again.saved, REFRESH_HOURS)


    def test_a_post_that_arrives_within_three_hours_is_still_counted(self):
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        store(self.db, items=[item(hexid('st', 1), END - timedelta(hours=ago) + timedelta(minutes=5), f'syn_late{ago}')
                              for ago in (3, 4)])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        rows = hourly(self.db)
        self.assertEqual([rows[END - timedelta(hours=ago)].mentions_w for ago in (3, 4)], [1.0, 1.0])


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

    def test_a_merge_counts_all_hours_again_once(self):
        t0 = END - timedelta(hours=10)
        store(self.db, themes=[theme(1, t0), theme(2, t0)])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        set_fields(self.db, Theme, {'theme_id': hexid('th', 2)}, status='merged', merged_into=T1)
        self.assertEqual([run_theme_metrics_round(self.db, DEFAULTS, now=NOW).saved for _ in range(2)],
                         [10, REFRESH_HOURS])

    def test_overlapping_rounds_keep_each_others_families(self):
        t0 = END - timedelta(hours=1)
        store(self.db, themes=[theme(1, t0), theme(2, t0, status='merged', merged_into=T1),
                               theme(3, t0), theme(4, t0, status='merged', merged_into=hexid('th', 3))])
        one, other = RoundContext(self.db, DEFAULTS), RoundContext(self.db, DEFAULTS)
        one.record_family(T1)
        other.record_family(hexid('th', 3))
        after = RoundContext(self.db, DEFAULTS)
        self.assertEqual([after.family_changed(t) for t in (T1, hexid('th', 3))], [False, False])

    def test_secondary_story_and_source_weight(self):
        t0 = END - timedelta(hours=1)
        st = story(3, t0, primary=hexid('th', 7), secondary=[T1])
        store(self.db, themes=[theme(1, t0), theme(7, t0)], stories=[st],
              sources=[source('xlist:9', 'x_list', weight=3.0)],
              items=[item(st.story_id, t0 + timedelta(minutes=1), 'syn_alice', source_key='xlist:9')])
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertEqual(hourly(self.db)[t0].mentions_w, 3.0 * DEFAULTS.attention.secondary_weight)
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


class GdeltTest(IntelDbTestCase):
    def test_missing_day_or_invalid_value_is_none_never_zero(self):
        t0 = END - timedelta(hours=1)
        store(self.db, themes=[theme(1, t0)])
        upsert(self.db, StageState(name=gdelt_breadth.STATE_NAME, data={'days': {'20261209': {T1: None}}}))
        run_theme_metrics_round(self.db, DEFAULTS, now=NOW)
        self.assertIsNone(hourly(self.db)[t0].gdelt_volume)


if __name__ == '__main__':
    unittest.main()
