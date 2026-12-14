"""WP5.1 attention metrics: pure functions (explicit as_of, no Mongo)."""
import math
import unittest
from statistics import fmean, pstdev
from datetime import date, datetime, timedelta

from intel.config import DEFAULTS
from intel.config.defaults import AttentionCfg
from intel.scoring.attention import (Mention, Tier, age_days, attention_trend, ewma, is_reactivated,
                                     latest_sightings, news_share, quiet_dates, quiet_hours,
                                     sentiment_measures, series_trend, window_counts)

CFG = DEFAULTS.attention
CFG_TZ = DEFAULTS.lifecycle.market_tz
H0 = datetime(2026, 12, 10, 14)
AS_OF = H0 + timedelta(hours=1)


def m(author, minute=0, *, hour=H0, tier=Tier.X_NICHE, weight=1.0, stance=None, item=None, rss=False,
      person=True):
    at = hour + timedelta(minutes=minute)
    return Mention(item_id=item or f'x:{author}{hour:%d%H}{minute}', author=author, tier=tier, weight=weight,
                   published_at=at, stance=stance, rss=rss, person=person)


def counts(mentions, start=H0, as_of=AS_OF, seen=None, cfg=CFG):
    return window_counts(mentions, start, as_of, seen or {}, cfg)


class WeightedMentionsTest(unittest.TestCase):
    def test_one_count_per_author_per_hour(self):
        got = counts([m('alice', 1), m('alice', 30), m('bob', 5)])
        self.assertEqual((got.mentions_w, got.authors), (2.0, 2))

    def test_author_hour_takes_its_heaviest_item(self):
        got = counts([m('alice', 1, weight=0.5), m('alice', 2, weight=2.0)])
        self.assertEqual(got.mentions_w, 2.0)

    def test_same_author_in_two_hours_counts_twice_in_a_day_window(self):
        day = [m('alice', 1), m('alice', 1, hour=H0 + timedelta(hours=1))]
        got = counts(day, start=H0, as_of=H0 + timedelta(hours=24))
        self.assertEqual((got.mentions_w, got.authors), (2.0, 1))

    def test_window_is_half_open(self):
        got = counts([m('early', 0, hour=H0 - timedelta(hours=1)), m('edge', 0, hour=AS_OF), m('in', 59)])
        self.assertEqual((got.mentions_w, got.authors), (1.0, 1))

    def test_empty_window_is_zero_and_none_safe(self):
        got = counts([])
        self.assertEqual((got.mentions_w, got.authors, got.new_authors, got.source_kinds, got.rss_items),
                         (0.0, 0, 0, 0, 0))
        self.assertIsNone(got.diffusion)
        self.assertIsNone(got.sentiment)
        self.assertIsNone(got.disagreement)
        self.assertIsNone(got.sentiment_extreme)


class FeedVoiceTest(unittest.TestCase):
    def test_a_feed_without_byline_counts_weight_but_is_no_author(self):
        got = counts([m('alice', 1), m('rss:wire', 2, tier=Tier.NEWS, person=False),
                      m('rss:wire', 3, tier=Tier.NEWS, person=False)])
        self.assertEqual((got.mentions_w, got.authors, got.new_authors), (2.0, 1, 1))
        self.assertEqual(got.diffusion, 0.5)


class NewAuthorsTest(unittest.TestCase):
    def test_author_unseen_for_the_whole_lookback_is_new(self):
        seen = {'old': H0 - timedelta(days=CFG.new_author_days, seconds=1),
                'recent': H0 - timedelta(days=CFG.new_author_days) + timedelta(seconds=1)}
        got = counts([m('old'), m('recent'), m('fresh')], seen=seen)
        self.assertEqual(got.new_authors, 2)

    def test_sighting_exactly_at_the_lookback_start_is_not_new(self):
        got = counts([m('edge')], seen={'edge': H0 - timedelta(days=CFG.new_author_days)})
        self.assertEqual(got.new_authors, 0)

    def test_latest_sightings_combines_prior_and_earlier_window_mentions(self):
        prior = {'alice': H0 - timedelta(days=40), 'bob': H0 - timedelta(days=2)}
        earlier = [m('alice', 5, hour=H0 - timedelta(hours=3)), m('carol', 0, hour=H0 - timedelta(hours=1))]
        later = [m('bob', 0, hour=H0)]
        got = latest_sightings(prior, earlier + later, before=H0)
        self.assertEqual(got, {'alice': H0 - timedelta(hours=3) + timedelta(minutes=5),
                               'bob': H0 - timedelta(days=2),
                               'carol': H0 - timedelta(hours=1)})


class DiffusionTest(unittest.TestCase):
    def test_tiers_counted_and_mainstream_share(self):
        got = counts([m('niche1'), m('niche2'), m('big', tier=Tier.X_BIG),
                      m('rss:wire', tier=Tier.NEWS, rss=True), m('chan', tier=Tier.YOUTUBE, weight=2.0)])
        self.assertEqual(got.source_kinds, 4)
        self.assertAlmostEqual(got.diffusion, 4 / 6)
        self.assertEqual(got.rss_items, 1)

    def test_only_niche_voices_have_zero_diffusion(self):
        got = counts([m('a'), m('b')])
        self.assertEqual((got.source_kinds, got.diffusion), (1, 0.0))

    def test_a_single_light_mention_has_a_diffusion(self):
        self.assertEqual(counts([m('big', tier=Tier.X_BIG, weight=0.5)]).diffusion, 1.0)

    def test_rss_items_count_distinct_items_not_authors(self):
        got = counts([m('rss:wire', 1, tier=Tier.NEWS, rss=True, item='rss:1'),
                      m('rss:wire', 2, tier=Tier.NEWS, rss=True, item='rss:2'),
                      m('rss:wire', 3, tier=Tier.NEWS, rss=True, item='rss:2')])
        self.assertEqual(got.rss_items, 2)


class SentimentTest(unittest.TestCase):
    def test_measures_from_votes(self):
        sentiment, disagreement, extreme = sentiment_measures(3.0, 1.0, 0.0, CFG)
        self.assertAlmostEqual(sentiment, 0.75)
        self.assertAlmostEqual(disagreement, 0.5)
        self.assertAlmostEqual(extreme, 0.5)

    def test_neutral_votes_dilute_extremeness_only(self):
        sentiment, disagreement, extreme = sentiment_measures(4.0, 0.0, 4.0, CFG)
        self.assertEqual((sentiment, disagreement), (1.0, 0.0))
        self.assertAlmostEqual(extreme, 0.5)

    def test_one_sided_bearish_is_negative_extreme(self):
        self.assertEqual(sentiment_measures(0.0, 2.0, 0.0, CFG), (0.0, 0.0, -1.0))

    def test_too_little_directional_weight_is_none(self):
        cfg = AttentionCfg(min_directional_weight=2.0)
        self.assertEqual(sentiment_measures(1.0, 0.5, 5.0, cfg), (None, None, None))
        self.assertIsNotNone(sentiment_measures(1.0, 1.0, 0.0, cfg)[0])

    def test_author_hour_votes_once_with_its_weight(self):
        got = counts([m('alice', 1, stance='bullish'), m('alice', 2, stance='bullish'),
                      m('alice', 3, stance='bearish'), m('bob', 1, stance='bearish', weight=2.0),
                      m('carol', 1)])
        self.assertAlmostEqual(got.sentiment, (2 / 3) / (2 / 3 + 1 / 3 + 2.0))
        self.assertIsNotNone(got.disagreement)

    def test_neutral_and_mixed_count_as_other(self):
        got = counts([m('a', stance='bullish'), m('b', stance='neutral'), m('c', stance='mixed')])
        self.assertEqual(got.sentiment, 1.0)
        self.assertAlmostEqual(got.sentiment_extreme, 1 / 3)


class NewsShareTest(unittest.TestCase):
    def test_share_and_none_without_any_rss_item(self):
        self.assertEqual(news_share(2, 8), 0.25)
        self.assertEqual(news_share(0, 8), 0.0)
        self.assertIsNone(news_share(0, 0))
        self.assertEqual(news_share(1, 1), 1.0)

    def test_share_capped_at_one(self):
        self.assertEqual(news_share(5, 3), 1.0)


def series(values, end=AS_OF):
    """Hourly rows ending at ``end`` (the last value is the hour before ``end``)."""
    return {end - timedelta(hours=len(values) - i): float(v) for i, v in enumerate(values)}


def weekday_only_rows(end, days=40):
    """1 mention every hour of a New York weekday, none on weekends."""
    out, hour = {}, end - timedelta(days=days)
    while hour < end:
        out[hour] = 1.0 if (hour - timedelta(hours=5)).weekday() < 5 else 0.0
        hour += timedelta(hours=1)
    return out


class SessionHoursTest(unittest.TestCase):
    MONDAY = datetime(2026, 12, 7, 22)
    FRIDAY = datetime(2026, 12, 4, 22)

    def quiet(self, end):
        days = quiet_dates(date(2026, 10, 1), date(2026, 12, 31), sessions=())
        return quiet_hours(end - timedelta(days=70), end, days, CFG_TZ)

    def test_monday_reads_like_friday_for_weekday_only_attention(self):
        rows = weekday_only_rows(self.MONDAY)
        monday = attention_trend(rows, self.MONDAY - timedelta(days=60), self.MONDAY, CFG,
                                 quiet=self.quiet(self.MONDAY))
        friday = attention_trend(rows, self.MONDAY - timedelta(days=60), self.FRIDAY, CFG,
                                 quiet=self.quiet(self.FRIDAY))
        self.assertAlmostEqual(monday.attn_ratio, 1.0, delta=0.02)
        self.assertAlmostEqual(monday.attn_ratio, friday.attn_ratio, delta=0.02)
        calendar = attention_trend(rows, self.MONDAY - timedelta(days=60), self.MONDAY, CFG)
        self.assertLess(calendar.attn_ratio, 0.9)

    def test_weekends_and_holidays_before_the_newest_session_are_quiet(self):
        sessions = {'20261123', '20261124', '20261125', '20261127', '20261130'}
        got = quiet_dates(date(2026, 11, 23), date(2026, 12, 1), sessions)
        self.assertEqual(got, {date(2026, 11, 26), date(2026, 11, 28), date(2026, 11, 29)})

    def test_quiet_hours_follow_the_market_zone(self):
        hours = quiet_hours(datetime(2026, 11, 27), datetime(2026, 12, 1), {date(2026, 11, 28)}, CFG_TZ)
        self.assertEqual(min(hours), datetime(2026, 11, 28, 5))
        self.assertEqual(max(hours), datetime(2026, 11, 29, 4))
        self.assertEqual(len(hours), 24)

    def test_quiet_bounds_are_inclusive_dates_and_a_half_open_hour_window(self):
        self.assertEqual(quiet_dates(date(2026, 11, 28), date(2026, 11, 28), set()), {date(2026, 11, 28)})
        start, end = datetime(2026, 11, 28, 5), datetime(2026, 11, 28, 9)
        hours = quiet_hours(start, end, {date(2026, 11, 28)}, CFG_TZ)
        self.assertEqual(sorted(hours), [start + timedelta(hours=h) for h in range(4)])

    def test_a_daily_accel_lag_shorter_than_a_day_is_one_day(self):
        cfg = CFG.model_copy(update={'accel_lag_hours': 6})
        values = [1.0] * 20 + [4.0] * 11
        self.assertEqual(series_trend(values, seeded=True, cfg=cfg, steps_per_day=1).attn_accel,
                         series_trend(values, seeded=True, cfg=CFG, steps_per_day=1).attn_accel)


class DailySeriesTrendTest(unittest.TestCase):
    def test_a_daily_series_uses_the_half_lives_in_days(self):
        values = [1.0] * 20 + [4.0] * 11
        got = series_trend(values, seeded=True, cfg=CFG, steps_per_day=1)
        short = ewma(values, CFG.short_half_life_hours / 24, seed=1.0)
        long = ewma(values, CFG.long_half_life_hours / 24, seed=1.0)
        self.assertAlmostEqual(got.attn_ratio, short / long)
        earlier = ewma(values[:-1], CFG.short_half_life_hours / 24, 1.0) / ewma(values[:-1], 7.0, 1.0)
        self.assertAlmostEqual(got.attn_accel, short / long - earlier)
        self.assertAlmostEqual(got.attn_z30, (4.0 - fmean(values[:-1])) / max(CFG.z_std_floor, pstdev(values[:-1])))

    def test_a_flat_daily_series_reads_flat(self):
        got = series_trend([3.0] * 31, seeded=True, cfg=CFG, steps_per_day=1)
        self.assertEqual((got.attn_ratio, got.attn_accel, got.attn_z30), (1.0, 0.0, 0.0))

    def test_the_minimum_long_level_scales_to_a_day(self):
        low = 0.04 * 24
        self.assertIsNone(series_trend([low] * 31, seeded=True, cfg=CFG, steps_per_day=1).attn_ratio)
        self.assertIsNotNone(series_trend([0.06 * 24] * 31, seeded=True, cfg=CFG, steps_per_day=1).attn_ratio)

    def test_the_hourly_trend_is_the_series_trend_of_its_hours(self):
        rows = series([1] * 24 * 30 + [10] * 24)
        got = attention_trend(rows, first_hour=AS_OF - timedelta(days=60), as_of=AS_OF, cfg=CFG)
        values = [rows.get(AS_OF - timedelta(hours=h), 0.0) for h in range(24 * 31, 0, -1)]
        self.assertEqual(got, series_trend(values, seeded=True, cfg=CFG))


class TrendTest(unittest.TestCase):
    def test_ewma_known_values(self):
        self.assertEqual(ewma([], 24), 0.0)
        alpha = 1 - 0.5 ** (1 / 2)
        self.assertAlmostEqual(ewma([4.0, 0.0], 2), alpha * 4 * (1 - alpha))

    def test_flat_series_ratio_near_one(self):
        rows = series([2] * 24 * 31)
        got = attention_trend(rows, first_hour=AS_OF - timedelta(days=60), as_of=AS_OF, cfg=CFG)
        self.assertAlmostEqual(got.attn_ratio, 1.0, delta=0.06)
        self.assertAlmostEqual(got.attn_accel, 0.0, delta=0.02)
        self.assertAlmostEqual(got.attn_z30, 0.0)

    def test_recent_burst_raises_ratio_accel_and_z(self):
        rows = series([1] * 24 * 30 + [10] * 24)
        got = attention_trend(rows, first_hour=AS_OF - timedelta(days=60), as_of=AS_OF, cfg=CFG)
        self.assertGreater(got.attn_ratio, 2.0)
        self.assertGreater(got.attn_accel, 0.5)
        self.assertAlmostEqual(got.attn_z30, (240 - 24) / CFG.z_std_floor)

    def test_missing_hours_read_as_zero(self):
        rows = {AS_OF - timedelta(hours=1): 50.0}
        got = attention_trend(rows, first_hour=AS_OF - timedelta(hours=48), as_of=AS_OF, cfg=CFG)
        self.assertGreater(got.attn_ratio, 1.0)

    def test_rows_at_or_after_as_of_are_ignored(self):
        rows = series([1] * 24 * 31)
        base = attention_trend(rows, first_hour=AS_OF - timedelta(days=60), as_of=AS_OF, cfg=CFG)
        rows[AS_OF] = 1000.0
        rows[AS_OF + timedelta(hours=5)] = 1000.0
        self.assertEqual(attention_trend(rows, first_hour=AS_OF - timedelta(days=60), as_of=AS_OF, cfg=CFG),
                         base)

    def test_silent_theme_has_no_ratio(self):
        got = attention_trend({}, first_hour=AS_OF - timedelta(days=60), as_of=AS_OF, cfg=CFG)
        self.assertIsNone(got.attn_ratio)
        self.assertIsNone(got.attn_accel)
        self.assertEqual(got.attn_z30, 0.0)

    def test_young_theme_has_no_z_until_enough_baseline_days(self):
        days = CFG.min_baseline_days
        first = AS_OF - timedelta(days=days)
        rows = series([1] * 24 * days)
        self.assertIsNone(attention_trend(rows, first_hour=first, as_of=AS_OF, cfg=CFG).attn_z30)
        first = AS_OF - timedelta(days=days + 1)
        rows = series([1] * 24 * (days + 1))
        self.assertIsNotNone(attention_trend(rows, first_hour=first, as_of=AS_OF, cfg=CFG).attn_z30)

    def test_hours_before_the_first_hour_are_not_part_of_the_series(self):
        first = AS_OF - timedelta(hours=2)
        rows = series([50] * 48 + [1, 1])
        got = attention_trend(rows, first_hour=first, as_of=AS_OF, cfg=CFG)
        flat = attention_trend(series([1, 1]), first_hour=first, as_of=AS_OF, cfg=CFG)
        self.assertEqual(got, flat)

    def test_z_uses_the_std_when_above_the_floor(self):
        values = []
        for day in range(30):
            values += [0] * 23 + [6 if day % 2 else 2]
        values += [0] * 23 + [10]
        got = attention_trend(series(values), first_hour=AS_OF - timedelta(days=60), as_of=AS_OF,
                              cfg=AttentionCfg(z_std_floor=0.1))
        self.assertAlmostEqual(got.attn_z30, (10 - 4) / 2.0)

    def test_long_ewma_exactly_at_the_minimum_has_a_ratio(self):
        values = [0.0] * 40 + [3.0] * 8
        cfg = CFG.model_copy(update={'min_long_ewma': ewma(values, CFG.long_half_life_hours)})
        got = attention_trend(series(values), first_hour=AS_OF - timedelta(hours=48), as_of=AS_OF, cfg=cfg)
        self.assertIsNotNone(got.attn_ratio)

    def test_steady_attention_after_collection_start_warms_up_then_reads_flat(self):
        collection = AS_OF - timedelta(days=12)
        rows = series([10] * 24 * 12)
        theme_born = AS_OF - timedelta(days=200)
        for days in (1, 3, CFG.min_history_days - 1):
            with self.subTest(days=days):
                early = attention_trend(rows, theme_born, collection + timedelta(days=days), CFG,
                                        covered_from=collection)
                self.assertEqual((early.attn_ratio, early.attn_accel, early.attn_z30), (None, None, None))
        for days in (CFG.min_history_days, 12):
            with self.subTest(days=days):
                got = attention_trend(rows, theme_born, collection + timedelta(days=days), CFG,
                                      covered_from=collection)
                self.assertAlmostEqual(got.attn_ratio, 1.0, places=6)
                self.assertAlmostEqual(got.attn_accel, 0.0, places=6)
        got = attention_trend(rows, theme_born, AS_OF, CFG, covered_from=collection)
        self.assertAlmostEqual(got.attn_z30, 0.0)

    def test_a_theme_born_after_collection_start_starts_from_zero(self):
        collection = AS_OF - timedelta(days=20)
        born = AS_OF - timedelta(days=2)
        rows = series([10] * 48)
        got = attention_trend(rows, born, AS_OF, CFG, covered_from=collection)
        self.assertGreater(got.attn_ratio, 3.0)

    def test_a_theme_born_at_collection_start_is_not_seeded(self):
        collection = AS_OF - timedelta(days=8)
        got = attention_trend(series([10] * 24 * 8), collection, AS_OF, CFG, covered_from=collection)
        self.assertGreater(got.attn_ratio, 1.1)

    def test_acceleration_compares_with_the_ratio_a_lag_earlier(self):
        values = [float(v) for v in range(1, 24 * 10 + 1)]
        collection = AS_OF - timedelta(days=10)
        got = attention_trend(series(values), AS_OF - timedelta(days=100), AS_OF, CFG, covered_from=collection)
        seed = sum(values[:24]) / 24

        def ratio(vals):
            return ewma(vals, CFG.short_half_life_hours, seed) / ewma(vals, CFG.long_half_life_hours, seed)
        self.assertAlmostEqual(got.attn_ratio, ratio(values))
        self.assertAlmostEqual(got.attn_accel, ratio(values) - ratio(values[:-CFG.accel_lag_hours]))

    def test_no_acceleration_without_a_full_lag_of_history(self):
        cfg = CFG.model_copy(update={'min_history_days': 0})
        got = attention_trend(series([5] * 24), AS_OF - timedelta(days=100), AS_OF, cfg,
                              covered_from=AS_OF - timedelta(hours=CFG.accel_lag_hours))
        self.assertAlmostEqual(got.attn_ratio, 1.0)
        self.assertIsNone(got.attn_accel)

    def test_seeded_ewma(self):
        self.assertEqual(ewma([], 24, seed=5.0), 5.0)
        self.assertAlmostEqual(ewma([5.0, 5.0], 24, seed=5.0), 5.0)

    def test_no_nan_anywhere(self):
        got = attention_trend(series([0] * 24 * 31), first_hour=AS_OF - timedelta(days=60), as_of=AS_OF,
                              cfg=CFG)
        for value in (got.attn_ratio, got.attn_accel, got.attn_z30):
            self.assertTrue(value is None or math.isfinite(value))


class NoveltyTest(unittest.TestCase):
    def test_age_days(self):
        self.assertAlmostEqual(age_days(AS_OF - timedelta(hours=36), AS_OF), 1.5)
        self.assertEqual(age_days(AS_OF + timedelta(hours=1), AS_OF), 0.0)

    def test_reactivated_window(self):
        days = CFG.reactivated_days
        self.assertFalse(is_reactivated(None, AS_OF, CFG))
        self.assertTrue(is_reactivated(AS_OF - timedelta(days=days), AS_OF, CFG))
        self.assertTrue(is_reactivated(AS_OF, AS_OF, CFG))
        self.assertTrue(is_reactivated(AS_OF - timedelta(hours=1), AS_OF, CFG))
        self.assertFalse(is_reactivated(AS_OF - timedelta(days=days, seconds=1), AS_OF, CFG))
        self.assertFalse(is_reactivated(AS_OF + timedelta(seconds=1), AS_OF, CFG))


if __name__ == '__main__':
    unittest.main()
