from __future__ import annotations

import hashlib
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import requests
from celery.exceptions import SoftTimeLimitExceeded

from intel import fetch as fetching
from intel import sources
from intel.config import DEFAULTS
from intel.contracts import Item, Source
from intel.ingest import news
from intel.ingest._archive import NOT_KEPT_NOTE
from intel.ingest.news import FAILING_NOTE_HOURS, MAX_ENTRY_AGE_DAYS, entries_to_items, parse_feed, run_news_round
from intel.originals import Original, Reading
from intel.store import find

from _intel_testdb import IntelDbTestCase

FIXTURES = Path(__file__).parent / 'fixtures' / 'wp1.2'
NOW = datetime(2026, 12, 13, 15, 0)


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def feed(*entries: str) -> bytes:
    return ('<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>'
            + ''.join(f'<item>{e}</item>' for e in entries) + '</channel></rss>').encode()


def entry(title: str, at: datetime = NOW) -> str:
    return f'<title>{title}</title><guid>{title}</guid><pubDate>{at:%a, %d %b %Y %H:%M:%S} GMT</pubDate>'


def items_of(body: bytes, now=NOW, **fields) -> list[Item]:
    source = Source(key='rss:example', kind='rss', name='Example Markets', url='https://www.example.com/rss',
                    added_at=NOW, **fields)
    return entries_to_items(parse_feed(body), source, now)


class EntryTest(unittest.TestCase):
    def test_an_entry_of_an_aggregator_names_its_publisher(self):
        fed, = items_of(fixture('google_news.xml'))
        self.assertEqual((fed.title, fed.text, fed.author, fed.url), (
            'Fed holds rates steady, signals patience', fed.title, 'example-wire.com',
            'https://news.google.com/rss/articles/CBMiSyntheticFedArticle01?oc=5'))
        self.assertEqual(fed.item_id, 'rss:' + hashlib.sha1(b'CBMiSyntheticFedArticle01').hexdigest())

    def test_dates_are_utc_and_estimated_where_missing_or_in_the_future(self):
        self.assertEqual({i.title: (i.published_at, i.date_estimated)
                          for i in items_of(fixture('undated_offsets.xml'))},
                         {'Offset dated': (NOW, False), 'No date at all': (NOW, True), 'From the future': (NOW, True)})

    def test_empty_and_old_entries_are_left_out(self):
        limit = NOW - timedelta(days=MAX_ENTRY_AGE_DAYS)
        body = feed(entry('Just in', limit), entry('Too old', limit - timedelta(seconds=1)), '<guid>empty</guid>',
                    '<title>No date</title><guid>n</guid>')
        self.assertEqual({i.title for i in items_of(body, stale_hours=1000)}, {'Just in', 'No date'})

    def test_of_a_long_feed_the_newest_entries_are_kept(self):
        body = feed(*(entry(f'{n} minutes ago', NOW - timedelta(minutes=n)) for n in (3, 1, 2)))
        with mock.patch.object(news, 'MAX_ENTRIES_PER_FEED', 2):
            self.assertEqual([i.title for i in items_of(body)], ['1 minutes ago', '2 minutes ago'])

    def test_a_character_that_cannot_be_does_not_stop_the_feed(self):
        for half in ('&#xD83D;', '&#x0dfff;', '&#55296;', '&#57343;', '&#x110000;', '&#1114112;'):
            body = feed(entry(f'Half {half} here &#x1F600; &#55295;'), entry('Good news'))
            self.assertEqual([i.title for i in items_of(body)], ['Half \ufffd here \U0001f600 \ud7ff', 'Good news'], half)

    def test_a_malformed_entry_is_skipped_unless_all_are(self):
        self.assertEqual([i.title for i in items_of(feed('<title>no id</title>', entry('Good news')))], ['Good news'])
        with self.assertRaisesRegex(ValueError, 'none of its 1'):
            items_of(feed('<title>no id</title>'))

    def test_what_is_not_a_feed_or_a_stale_one_fails(self):
        for body in (b'<html><body>Access denied</body></html>', b'not xml at all {', b'/etc/passwd'):
            with self.assertRaisesRegex(ValueError, 'not a feed'):
                items_of(body)
        for hours, stale in ((news.STALE_FEED_HOURS, False), (news.STALE_FEED_HOURS + 1, True)):
            body = feed(entry('Old news', NOW - timedelta(hours=hours)))
            if stale:
                with self.assertRaisesRegex(ValueError, 'stale'):
                    items_of(body)
            self.assertEqual(len(items_of(body, stale_hours=200)), 1)


class FetchTest(unittest.TestCase):
    def fetch(self, *chunks, clock=lambda: 0):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.raw.read1.side_effect = [*chunks, b'']
        with mock.patch.object(fetching.requests, 'get', return_value=response) as get, \
                mock.patch.object(fetching.time, 'monotonic', clock):
            body = fetching.fetch('https://www.example.com/rss', max_bytes=10)
        self.assertTrue(get.call_args.kwargs['stream'])
        self.assertTrue(response.raw.read1.call_args.kwargs['decode_content'])
        return body

    def test_a_response_has_a_size_and_a_time_limit(self):
        self.assertEqual(self.fetch(b'x' * 6, b'x' * 4), b'x' * 10)
        with self.assertRaisesRegex(ValueError, 'over 10 bytes'):
            self.fetch(b'x' * 6, b'x' * 5)
        with self.assertRaises(TimeoutError):
            self.fetch(*[b'a'] * 9, clock=iter(range(0, 1000, 25)).__next__)


OLD_NEWS = feed(entry('Old', NOW - timedelta(days=60)))


class RoundTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.asked, self.bodies = [], {}

    def fetch(self, url):
        slug = url.removeprefix('https://feeds.example.com/')
        self.asked.append(slug)
        if isinstance(self.bodies[slug], Exception):
            raise self.bodies[slug]
        return self.bodies[slug]

    def add(self, slug, body):
        self.bodies[slug] = body
        sources.add_source(self.db, 'rss', slug, url=f'https://feeds.example.com/{slug}')

    def run_at(self, hours=0.0):
        now = NOW + timedelta(hours=hours)
        return run_news_round(self.db, DEFAULTS, self.fetch, lambda: now)

    def test_an_entry_is_saved_once(self):
        self.add('first', fixture('rss_basic.xml'))
        self.add('second', fixture('rss_basic.xml'))
        self.assertEqual([self.run_at().saved for _ in range(2)], [3, 0])
        self.assertEqual({i.source_key for i in find(self.db, Item, {})}, {'rss:first'})

    def test_the_archive_keeps_every_entry_in_full(self):
        long = '长' * 3000
        self.add('first', feed(entry('Old', NOW - timedelta(days=60)), entry('ACME Stock Price & Latest News'),
                               f'{entry("Long news")}<description>&lt;p&gt;{long}&lt;/p&gt;</description>'
                               '<author>Jane Doe</author><link>https://www.example.com/a</link>',
                               '<title>No id</title>', '<title>From the future</title><guid>f</guid>'
                               '<pubDate>Fri, 01 Jan 2027 00:00:00 GMT</pubDate>'))
        self.run_at()
        kept = {o.title: o for o in find(self.db, Original, {})}
        self.assertEqual(set(kept), {'Old', 'ACME Stock Price & Latest News', 'Long news', 'No id', 'From the future'})
        got, item = kept['Long news'], find(self.db, Item, {'title': 'Long news'})[0]
        self.assertEqual((got.item_id, got.text, got.author, got.author_name, got.url, got.published_at,
                          got.fetched_at),
                         (item.item_id, long, 'example.com', 'Jane Doe', 'https://www.example.com/a', NOW, NOW))
        self.assertEqual((got.raw['summary'], got.raw['published']),
                         (f'<p>{long}</p>', 'Sun, 13 Dec 2026 15:00:00 GMT'))
        self.assertEqual((kept['No id'].published_at, kept['From the future'].published_at),
                         (None, datetime(2027, 1, 1)))

    def test_an_entry_is_known_from_the_moment_its_own_feed_was_read(self):
        for slug in ('first', 'second'):
            self.add(slug, feed(entry(f'The {slug}', NOW + timedelta(minutes=2))))
        times = iter(NOW + timedelta(minutes=m) for m in (0, 1, 3))
        run_news_round(self.db, DEFAULTS, self.fetch, lambda: next(times))
        for model in (Original, Item):
            self.assertEqual({o.title: o.fetched_at for o in find(self.db, model, {})},
                             {'The first': NOW + timedelta(minutes=1), 'The second': NOW + timedelta(minutes=3)})
        self.assertEqual({r.source_key: r.until for r in find(self.db, Reading, {})},
                         {'rss:first': NOW + timedelta(minutes=1), 'rss:second': NOW + timedelta(minutes=3)})

    def test_an_entry_that_cannot_be_archived_does_not_stop_the_feed(self):
        self.add('first', feed(entry('Odd news'), entry('Good news')))
        keep = news.entry_original

        def refuse_the_odd_one(read, *args):
            if read.title == 'Odd news':
                raise ValueError('synthetic')
            return keep(read, *args)
        with mock.patch.object(news, 'entry_original', refuse_the_odd_one):
            result = self.run_at()
        self.assertEqual((result.ok, result.saved, result.skipped), (True, 2, [NOT_KEPT_NOTE]))
        self.assertEqual([o.title for o in find(self.db, Original, {})], ['Good news'])

    def test_a_publisher_address_that_is_none_does_not_stop_the_feed(self):
        self.add('first', feed(entry('Odd news') + '<source url="http://[x">Wire</source>', entry('Good news')))
        self.assertEqual((self.run_at().errors, self.db.intel_original.count_documents({})), ([], 2))

    def test_a_corrected_headline_is_kept_beside_the_first_one(self):
        for hours, title in ((0, 'Fed cuts'), (1, 'Fed cuts'), (2, 'Fed holds')):
            self.add('first', feed(entry('x').replace('<title>x', f'<title>{title}'))) if not hours else \
                self.bodies.update(first=feed(entry('x').replace('<title>x', f'<title>{title}')))
            self.run_at(hours)
        self.assertEqual([(o.title, o.fetched_at) for o in find(self.db, Original, {}, sort=[('fetched_at', 1)])],
                         [('Fed cuts', NOW), ('Fed holds', NOW + timedelta(hours=2))])

    def test_only_a_successful_reading_counts_as_one(self):
        self.add('first', feed(entry('news')))
        self.run_at()
        self.bodies['first'] = ConnectionError('down')
        self.run_at(0.5)
        self.assertEqual([(r.source_key, r.since, r.until) for r in find(self.db, Reading, {})],
                         [('rss:first', NOW, NOW)])

    def test_a_feed_is_asked_at_its_own_interval(self):
        self.add('slow', feed())
        self.add('basic', feed())
        sources.set_fetch_minutes(self.db, 'rss:slow', 15)
        for minutes in range(0, 35, 5):
            self.run_at(minutes / 60)
        self.assertEqual((self.asked.count('slow'), self.asked.count('basic')), (3, 7))

    def asked_at(self, slugs, minutes):
        times = []
        for minute in minutes:
            self.asked.clear()
            self.run_at(minute / 60)
            times += [(minute, slug) for slug in self.asked if slug in slugs]
        return times

    def test_feeds_with_an_interval_of_their_own_take_turns_at_one_site(self):
        elsewhere = 'https://other.example.org/rss'
        self.bodies[elsewhere] = feed()
        sources.add_source(self.db, 'rss', 'elsewhere', url=elsewhere)
        for slug in ('one', 'two'):
            self.add(slug, feed())
        for slug in ('one', 'two', 'elsewhere'):
            sources.set_fetch_minutes(self.db, f'rss:{slug}', 5)
        asked = self.asked_at(('one', 'two', elsewhere), (0, 5.1, 10, 15))
        self.assertEqual([minute for minute, slug in asked if slug == elsewhere], [0, 5.1, 10, 15])
        self.assertEqual([slug for _, slug in asked if slug != elsewhere], ['one', 'two', 'one', 'two'])

    def test_a_feed_that_keeps_refusing_is_asked_less_and_less_often_until_it_answers(self):
        self.add('slow', requests.HTTPError('429 Client Error: Too Many Requests'))
        for slug in ('basic', 'fine'):
            self.add(slug, feed())
        sources.set_fetch_minutes(self.db, 'rss:slow', 15)
        self.assertEqual([minute for minute, _ in self.asked_at(('slow',), range(0, 300, 5))],
                         [0, 15, 30, 60, 120, 180, 240])
        self.bodies['slow'] = OLD_NEWS
        self.assertEqual([minute for minute, _ in self.asked_at(('slow',), range(300, 335, 5))], [300, 315, 330])

    def test_a_feed_that_fails_without_a_refusal_keeps_its_interval(self):
        failing = {'quiet': OLD_NEWS, 'down': requests.ConnectionError('reset')}
        for slug, body in {**failing, 'basic': feed(), 'fine': feed(), 'good': feed()}.items():
            self.add(slug, body)
        for slug in failing:
            sources.set_fetch_minutes(self.db, f'rss:{slug}', 15)
        asked = self.asked_at(failing, range(0, 80, 5))
        self.assertEqual({slug: [minute for minute, name in asked if name == slug] for slug in failing},
                         {'quiet': [0, 15, 30, 45, 60, 75], 'down': [5, 20, 35, 50, 65]})

    def test_some_failing_feeds_are_named_after_a_while(self):
        self.add('down', requests.ConnectionError('connection refused'))
        self.add('gone', b'<html>404</html>')
        self.add('good', feed())
        self.add('fine', feed())
        for hours in (0, FAILING_NOTE_HOURS - 0.001):
            self.assertEqual((self.run_at(hours).skipped, self.run_at(hours).ok), ([], True))
        self.assertEqual([note.split()[3] for note in self.run_at(FAILING_NOTE_HOURS).skipped], ['down', 'gone'])
        self.bodies['down'] = feed()
        self.assertEqual(len(self.run_at(FAILING_NOTE_HOURS + 0.1).skipped), 1)
        self.bodies['down'] = requests.ConnectionError('again')
        self.assertEqual(len(self.run_at(FAILING_NOTE_HOURS + 0.2).skipped), 1)

    def test_a_round_fails_when_most_feeds_fail_without_telling_their_keys(self):
        secret = 'https://paid.example.com/rss?token=SECRET'
        self.add('paid', requests.HTTPError(f'403 Client Error: Forbidden for url: {secret}'))
        with self.assertLogs(news.__name__, 'WARNING') as logs:
            errors = self.run_at().errors
        self.assertIn('https://paid.example.com/rss', errors[0])
        self.assertNotIn('SECRET', ' '.join([*errors, *logs.output]))

    def test_a_feed_that_stays_empty_fails_after_its_own_limit(self):
        self.add('quiet', feed())
        sources.set_stale_hours(self.db, 'rss:quiet', 200)
        self.assertEqual([self.run_at(hours).ok for hours in (0, 200)], [True, True])
        self.assertIn('no entries since', self.run_at(201).errors[0])

    def test_the_time_limit_stops_the_round(self):
        self.add('first', SoftTimeLimitExceeded())
        self.add('second', feed())
        with self.assertRaises(SoftTimeLimitExceeded):
            self.run_at()
        self.assertEqual(self.asked, ['first'])


if __name__ == '__main__':
    unittest.main()
