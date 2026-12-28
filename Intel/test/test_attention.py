import unittest
from datetime import date, datetime, timedelta

from intel.config import DEFAULTS
from intel.scoring.attention import (MIN_BASELINE_DAYS, NEW_AUTHOR_DAYS, REACTIVATED_DAYS, Z_STD_FLOOR, Mention, Tier,
                                     age_days, attention_trend, ewma, hourly_series, is_reactivated, news_share,
                                     quiet_dates, quiet_hours, sentiment_measures, series_trend, window_counts)

CFG = DEFAULTS.attention
H0 = datetime(2026, 12, 10, 14)
AS_OF = H0 + timedelta(hours=1)


def m(author, minute=0, *, hour=H0, tier=Tier.X_NICHE, weight=1.0, stance=None, item=None, rss=False,
      person=True):
    at = hour + timedelta(minutes=minute)
    return Mention(item_id=item or f'x:{author}{hour:%d%H}{minute}', author=author, tier=tier, weight=weight,
                   published_at=at, stance=stance, rss=rss, person=person)


def counts(mentions, start=H0, as_of=AS_OF, seen=None):
    return window_counts(mentions, start, as_of, seen or {})


class WeightedMentionsTest(unittest.TestCase):
    def test_one_count_per_author_per_hour(self):
        got = counts([m('alice', 1), m('alice', 30), m('bob', 5)])
        self.assertEqual((got.mentions_w, got.authors), (2.0, 2))

    def test_window_is_half_open(self):
        got = counts([m('early', 0, hour=H0 - timedelta(hours=1)), m('edge', 0, hour=AS_OF), m('in', 59)])
        self.assertEqual((got.mentions_w, got.authors), (1.0, 1))


class NewAuthorsTest(unittest.TestCase):
    def test_author_unseen_for_the_whole_lookback_is_new(self):
        seen = {'old': H0 - timedelta(days=NEW_AUTHOR_DAYS, seconds=1),
                'recent': H0 - timedelta(days=NEW_AUTHOR_DAYS) + timedelta(seconds=1)}
        got = counts([m('old'), m('recent'), m('fresh')], seen=seen)
        self.assertEqual(got.new_authors, 2)


class DiffusionTest(unittest.TestCase):
    def test_tiers_counted_and_mainstream_share(self):
        got = counts([m('niche1'), m('niche2'), m('big', tier=Tier.X_BIG),
                      m('rss:wire', tier=Tier.NEWS, rss=True), m('chan', tier=Tier.YOUTUBE, weight=2.0)])
        self.assertEqual(got.source_kinds, 4)
        self.assertAlmostEqual(got.diffusion, 4 / 6)
        self.assertEqual(got.rss_items, 1)


class SentimentTest(unittest.TestCase):
    def test_measures_from_votes(self):
        sentiment, disagreement, extreme = sentiment_measures(3.0, 1.0, 0.0)
        self.assertAlmostEqual(sentiment, 0.75)
        self.assertAlmostEqual(disagreement, 0.5)
        self.assertAlmostEqual(extreme, 0.5)
        self.assertAlmostEqual(sentiment_measures(3.0, 1.0, 4.0)[2], 0.25)

    def test_too_little_directional_weight_is_none(self):
        self.assertEqual(sentiment_measures(0.5, 0.4, 5.0), (None, None, None))
        self.assertEqual(sentiment_measures(0.5, 0.5, 0.0)[0], 0.5)

    def test_author_hour_votes_once_with_its_weight(self):
        got = counts([m('alice', 1, stance='bullish'), m('alice', 2, stance='bullish'),
                      m('alice', 3, stance='bearish'), m('bob', 1, stance='bearish', weight=2.0),
                      m('carol', 1)])
        self.assertAlmostEqual(got.sentiment, (2 / 3) / (2 / 3 + 1 / 3 + 2.0))
        self.assertIsNotNone(got.disagreement)


class NewsShareTest(unittest.TestCase):
    def test_share_and_none_without_any_rss_item(self):
        self.assertEqual(news_share(2, 8), 0.25)
        self.assertEqual(news_share(0, 8), 0.0)
        self.assertIsNone(news_share(0, 0))
        self.assertEqual(news_share(1, 1), 1.0)


def series(values, end=AS_OF):
    return {end - timedelta(hours=len(values) - i): float(v) for i, v in enumerate(values)}


def weekday_only_rows(end, days=40):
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
        return quiet_hours(end - timedelta(days=70), end, days)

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
        self.assertAlmostEqual(got.attn_z30, (240 - 24) / Z_STD_FLOOR)

    def test_daily_steps_keep_the_half_lives_of_one_and_seven_days(self):
        def ratio(values):
            return ewma(values, 1) / ewma(values, 7)
        days = [1.0, 5.0] * 16 + [11.0]
        got = series_trend(days, seeded=False, cfg=CFG, steps_per_day=1)
        self.assertAlmostEqual(got.attn_ratio, ratio(days))
        self.assertAlmostEqual(got.attn_accel, ratio(days) - ratio(days[:-1]))
        self.assertAlmostEqual(got.attn_z30, (11 - 3) / 2)

    def test_the_last_day_is_compared_with_the_thirty_before_it(self):
        self.assertEqual(len(hourly_series({}, AS_OF - timedelta(days=60), AS_OF)), 31 * 24)

    def test_rows_at_or_after_as_of_are_ignored(self):
        rows = series([1] * 24 * 31)
        base = attention_trend(rows, first_hour=AS_OF - timedelta(days=60), as_of=AS_OF, cfg=CFG)
        rows[AS_OF] = 1000.0
        rows[AS_OF + timedelta(hours=5)] = 1000.0
        self.assertEqual(attention_trend(rows, first_hour=AS_OF - timedelta(days=60), as_of=AS_OF, cfg=CFG),
                         base)

    def test_young_theme_has_no_z_until_enough_baseline_days(self):
        days = MIN_BASELINE_DAYS
        first = AS_OF - timedelta(days=days)
        rows = series([1] * 24 * days)
        self.assertIsNone(attention_trend(rows, first_hour=first, as_of=AS_OF, cfg=CFG).attn_z30)
        first = AS_OF - timedelta(days=days + 1)
        rows = series([1] * 24 * (days + 1))
        self.assertIsNotNone(attention_trend(rows, first_hour=first, as_of=AS_OF, cfg=CFG).attn_z30)

    def test_a_theme_born_after_collection_start_starts_from_zero(self):
        collection = AS_OF - timedelta(days=20)
        born = AS_OF - timedelta(days=2)
        rows = series([10] * 48)
        got = attention_trend(rows, born, AS_OF, CFG, covered_from=collection)
        self.assertGreater(got.attn_ratio, 3.0)


class NoveltyTest(unittest.TestCase):
    def test_age_days(self):
        self.assertAlmostEqual(age_days(AS_OF - timedelta(hours=36), AS_OF), 1.5)
        self.assertEqual(age_days(AS_OF + timedelta(hours=1), AS_OF), 0.0)

    def test_reactivated_window(self):
        days = REACTIVATED_DAYS
        self.assertFalse(is_reactivated(None, AS_OF))
        self.assertTrue(is_reactivated(AS_OF - timedelta(days=days), AS_OF))
        self.assertTrue(is_reactivated(AS_OF, AS_OF))
        self.assertTrue(is_reactivated(AS_OF - timedelta(hours=1), AS_OF))
        self.assertFalse(is_reactivated(AS_OF - timedelta(days=days, seconds=1), AS_OF))
        self.assertFalse(is_reactivated(AS_OF + timedelta(seconds=1), AS_OF))


if __name__ == '__main__':
    unittest.main()
