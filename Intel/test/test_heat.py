from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from intel.deliver.heat import Level, hot_events, joined, level, outlet
from intel.originals import Reach
from intel.store import insert_new

from _mail_kit import add_lists, annotation, item
from test_summary import NewsTestCase

NOW = datetime(2026, 12, 9, 16)
SINCE = NOW - timedelta(hours=1)
MINUTE = timedelta(minutes=1)


class OutletTest(unittest.TestCase):
    def test_the_website_and_the_accounts_of_a_publisher_are_one_outlet(self):
        for one, other, same in (('bloomberg.com', 'Business', True), ('ft.com', 'ftchina', True),
                                 ('federalreserve.gov', 'federalreserve', True), ('wsj', 'marketwatch', False),
                                 ('somebody', 'SomeBody', True), ('somebody', 'nobody', False)):
            with self.subTest(one=one, other=other):
                self.assertEqual(outlet(item('rss:1', author=one)) == outlet(item('x:2', author=other)), same)

    def test_a_post_without_an_author_belongs_to_its_source(self):
        self.assertEqual(outlet(item('rss:1', author='')), 'rss:feed')


class LevelTest(unittest.TestCase):
    def test_four_outlets_in_an_hour_or_three_in_half_an_hour_are_hot(self):
        for heat, speed, expected in ((1, 1, Level.LOW), (2, 2, Level.RISING), (3, 2, Level.RISING), (3, 3, Level.HOT),
                                      (4, 1, Level.HOT)):
            self.assertEqual(level(heat, speed), expected, (heat, speed))


class HotEventsTest(NewsTestCase):
    def reported(self, *reports, story='st_00000000000a', **fields) -> None:
        """Each report is an author, the minutes since NOW - 2 hours of its publication and those of its fetch."""
        start = NOW - timedelta(hours=2)
        for author, published, fetched in reports:
            known = {name: start + fetched * MINUTE for name in ('fetched_at', 'clustered_at')}
            self.news(author, author, at=start + published * MINUTE, story_id=story, **known, **fields)

    def measured(self) -> list[tuple]:
        return [(e.heat, e.speed, e.spread, e.level) for e in hot_events(self.db, SINCE, NOW)]

    def test_heat_and_speed_go_by_the_time_of_publication(self):
        for name, reports, expected in (
                ('one', [('a', 70, 72)], (1, 1, 1, Level.LOW)),
                ('across the full hour', [('a', 55, 57), ('b', 55, 57), ('c', 65, 67), ('d', 65, 67)],
                 (4, 4, 4, Level.HOT)),
                ('three within half an hour', [('a', 70, 72), ('b', 80, 82), ('c', 99, 100)], (3, 3, 3, Level.HOT)),
                ('three within an hour', [('a', 61, 62), ('b', 80, 82), ('c', 91, 92)], (3, 2, 3, Level.RISING)),
                ('more than an hour apart', [('a', 5, 6), ('b', 65, 67)], (1, 1, 2, Level.LOW)),
                ('fetched late', [('a', 55, 57), ('b', 50, 80)], (2, 2, 2, Level.RISING)),
                ('one outlet twice', [('business', 70, 72), ('bloomberg.com', 75, 90)], (1, 1, 1, Level.LOW))):
            with self.subTest(name):
                self.db.intel_item.delete_many({})
                self.reported(*reports)
                self.assertEqual(self.measured(), [expected])

    def test_only_the_posts_of_news_lists_and_websites_make_heat(self):
        add_lists(self.db, _1='news', _2='traders')
        for author, lists in (('a', ['1']), ('b', ['2']), ('c', ['1', '2']), ('d', []), ('e', ['2'])):
            self.reported((author, 70, 72), list_ids=lists)
        self.assertEqual(self.measured(), [(3, 3, 3, Level.HOT)])

    def test_an_event_without_a_new_post_is_not_listed(self):
        self.reported(('a', 50, 55), ('b', 40, 60))
        self.assertEqual(self.measured(), [])

    def test_a_post_that_was_old_when_it_was_fetched_does_not_make_an_event_hotter(self):
        self.reported(*((who, -60, 72) for who in 'abcd'), ('e', 70, 71))
        self.assertEqual(self.measured(), [(1, 1, 5, Level.LOW)])
        event, = hot_events(self.db, SINCE, NOW)
        self.assertEqual(([p.author for p in event.new], [p.author for p in event.in_time]), ([*'abcde'], ['e']))

    def test_an_event_of_which_only_old_posts_are_new_is_late_and_never_hot(self):
        for name, reports, expected in (
                ('two hours', [('a', -48, 72)], (False, 1)), ('a minute more', [('a', -49, 72)], (True, 1)),
                ('many at once', [(who, -60, 72) for who in 'abcd'], (True, 4)),
                ('the first was told before', [('a', -62, 11), ('b', -60, 72)], (True, 2))):
            self.db.intel_item.delete_many({})
            self.reported(*reports)
            event, = hot_events(self.db, SINCE, NOW)
            self.assertEqual(((event.late, event.heat), event.level), (expected, Level.LOW), name)

    def test_late_reports_reach_back_three_days_before_the_last_mail(self):
        self.reported(('a', -72 * 60, 72), story='st_000000000001')
        self.reported(('b', -70 * 60, 72), story='st_000000000002')
        self.assertEqual([[p.author for e in hot_events(self.db, since, NOW) for p in e.new]
                          for since in (SINCE, SINCE - timedelta(hours=8))], [['b'], ['b', 'a']])

    def test_what_is_known_later_is_not_told_yet(self):
        self.reported(('a', 100, 130))
        self.assertEqual(self.measured(), [])

    def test_only_reports_of_facts_with_a_market_angle_count(self):
        self.reported(('a', 70, 71))
        for fields in ({'ann': {'is_fact': False}}, {'ann': {'market_relevant': False}}, {'kind': 'yt'},
                       {'retweeted_id': 'x:1'}):
            self.reported(('b', 70, 71), **fields)
        self.assertEqual(self.measured(), [(1, 1, 1, Level.LOW)])

    def test_a_post_is_told_once_when_it_is_annotated_or_has_waited_for_an_hour(self):
        self.reported(('a', 0, 5))
        for name, clustered, annotated, told in (
                ('annotated after the last mail', -5, 1, 1), ('waits', 1, None, 0), ('waited for an hour', -1, None, 1),
                ('told without its annotation', -61, None, 0), ('annotated after that', -61, 30, 0)):
            ann = annotated and annotation('降息', SINCE + annotated * MINUTE).model_dump()
            self.db.intel_item.update_many({}, {'$set': {'clustered_at': SINCE + clustered * MINUTE, 'ann': ann}})
            self.assertEqual(len(hot_events(self.db, SINCE, NOW)), told, name)

    def test_spread_counts_a_day_and_the_first_new_report_is_named(self):
        self.reported(('a', -20 * 60, -20 * 60 + 5), ('b', -23 * 60, -23 * 60 + 5), ('c', 70, 71), ('d', 80, 81))
        event, = hot_events(self.db, SINCE, NOW)
        self.assertEqual((event.spread, event.first), (3, NOW - timedelta(minutes=50)))
        self.assertEqual([p.author for p in event.new], ['c', 'd'])

    def test_after_a_gap_of_a_day_the_event_counts_as_on_its_own_day(self):
        self.reported(('a', -29.5 * 60, -28 * 60 + 10), ('b', -29 * 60, -28 * 60 + 10))
        event, = hot_events(self.db, NOW - timedelta(hours=30), NOW)
        self.assertEqual((event.first, event.heat, event.spread), (NOW - timedelta(hours=31.5), 2, 2))
        self.reported(('c', 70, 71))
        event, = hot_events(self.db, NOW - timedelta(hours=30), NOW)
        self.assertEqual((event.heat, event.spread), (2, 1))

    def test_the_hottest_comes_first(self):
        for n, reports in enumerate((
                [('a', 70, 71)], [('a', 62, 63), ('b', 99, 100)], [('a', 70, 71), ('b', 72, 73)],
                [(who, 70, 71) for who in 'abcd'], [('a', 70, 71), ('b', -300, -299)], [(who, 70, 71) for who in 'abc'],
                [('a', 80, 81)])):
            self.reported(*reports, story=f'st_{n:0>12}')
        self.assertEqual([e.story_ids[0][-1] for e in hot_events(self.db, SINCE, NOW)],
                         ['3', '5', '2', '1', '4', '6', '0'])

    def numbers(self, post: int, minutes: int, reposts: int, likes=0, views=None) -> None:
        insert_new(self.db, [Reach(item_id=f'x:{post}', read_at=NOW - minutes * MINUTE, likes=likes, reposts=reposts,
                                   replies=0, quotes=0, views=views)])

    def test_the_numbers_of_an_event_are_those_of_the_last_reading_before_the_mail(self):
        self.reported(('a', 10, 11), ('b', 70, 71), ('c', 75, 76))
        for read in ((1, 65, 5, 50, 500), (1, 5, 9, 90, 900), (2, 5, 1, 10), (1, -5, 99, 99, 99), (7, 5, 8, 8, 8)):
            self.numbers(*read)
        event, = hot_events(self.db, SINCE, NOW)
        self.assertEqual([event.total(name) for name in ('likes', 'reposts', 'views')], [100, 10, 900])

    def test_reposts_per_hour_order_the_events_of_one_heat_and_speed(self):
        for n, (published, reposts) in enumerate(((105, 4), (10, 7), (75, 5), (80, 0))):
            self.reported(('a', published, 106), story=f'st_{n:0>12}')
            self.numbers(n + 1, 10, reposts)
        self.reported(('a', 60, 61), ('b', 90, 91), story='st_000000000009')
        self.assertEqual([e.story_ids[0][-1] for e in hot_events(self.db, SINCE, NOW)], ['9', '2', '1', '0', '3'])
        for post in (1, 2, 3):
            self.numbers(post, 1, 10 ** 6)
        self.assertEqual({e.level for e in hot_events(self.db, SINCE, NOW)}, {Level.LOW, Level.RISING})

    def test_joined_events_count_an_outlet_once(self):
        self.reported(('business', 70, 71), ('b', 75, 76), story='st_000000000001')
        self.reported(('bloomberg.com', 72, 73), ('c', 74, 75), story='st_000000000002')
        event = joined(hot_events(self.db, SINCE, NOW))
        self.assertEqual((event.heat, event.speed, event.spread, event.level), (3, 3, 3, Level.HOT))
        self.assertEqual([p.author for p in event.new], ['business', 'bloomberg.com', 'c', 'b'])
        self.assertCountEqual(event.story_ids, ['st_000000000001', 'st_000000000002'])


if __name__ == '__main__':
    unittest.main()
