import hashlib
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import requests
from celery.exceptions import SoftTimeLimitExceeded

from intel import sources
from intel.config import DEFAULTS
from intel.contracts import Item, Source
from intel.health import skip_note_key
from intel.ingest import news
from intel.store import find

from _intel_testdb import IntelDbTestCase

FIXTURES = Path(__file__).parent / 'fixtures' / 'wp1.2'
NOW = datetime(2026, 12, 13, 15, 0)
CFG = DEFAULTS.news


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def sha1(value: str) -> str:
    return hashlib.sha1(value.encode()).hexdigest()


def source(key='rss:example', name='Example Markets', **kwargs) -> Source:
    return Source(key=key, kind='rss', name=name, url='https://www.example.com/rss', added_at=NOW, **kwargs)


def items_of(name: str, cfg=CFG, now=NOW, src=None):
    return news.entries_to_items(news.parse_feed(fixture(name)), src or source(), cfg, now)


def feed(*entries: str, language: str = '') -> bytes:
    lang = f'<language>{language}</language>' if language else ''
    return (f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{lang}'
            + ''.join(f'<item>{e}</item>' for e in entries) + '</channel></rss>').encode()


class MappingTest(unittest.TestCase):
    def test_google_news_title_author_text(self):
        items = items_of('google_news.xml', src=source('rss:wire', 'Wire Markets'))
        self.assertEqual(len(items), 1)
        fed = items[0]
        self.assertEqual(fed.title, 'Fed holds rates steady, signals patience')
        self.assertEqual(fed.text, fed.title)
        self.assertEqual(fed.author, 'example-wire.com')
        self.assertEqual(fed.url, 'https://news.google.com/rss/articles/CBMiSyntheticFedArticle01?oc=5')
        self.assertEqual(fed.item_id, 'rss:' + sha1('CBMiSyntheticFedArticle01'))

    def test_entry_with_empty_title_and_text_skipped(self):
        date = '<pubDate>Sun, 13 Dec 2026 14:00:00 GMT</pubDate>'
        body = feed(f'<title></title><guid>e-1</guid><description><![CDATA[<p> </p>]]></description>{date}',
                    f'<guid>e-2</guid>{date}',
                    f'<title>Only a headline here</title><guid>e-3</guid>{date}')
        got = news.entries_to_items(news.parse_feed(body), source(), CFG, NOW)
        self.assertEqual([i.title for i in got], ['Only a headline here'])

    def test_excluded_titles_dropped(self):
        cfg = CFG.model_copy(update={'exclude_title_patterns': ['^Stocks ']})
        titles = {i.title for i in items_of('rss_basic.xml', cfg=cfg)}
        self.assertEqual(titles, {'Chipmaker shares jump after upbeat guidance',
                                  'Oil slips on weak demand'})
        cfg = CFG.model_copy(update={'exclude_title_patterns': []})
        self.assertEqual(len(items_of('google_news.xml', cfg=cfg)), 3)

    def test_dates_offset_undated_and_future(self):
        items = {i.title: i for i in items_of('undated_offsets.xml')}
        self.assertEqual(items['Offset dated'].published_at, datetime(2026, 12, 13, 15, 0))
        self.assertEqual(items['No date at all'].published_at, NOW)
        self.assertEqual(items['From the future'].published_at, NOW)
        self.assertIsNone(items['Offset dated'].published_at.tzinfo)
        self.assertEqual({t: i.date_estimated for t, i in items.items()},
                         {'Offset dated': False, 'No date at all': True, 'From the future': True})

    def test_entries_older_than_the_age_limit_are_left_out(self):
        limit = timedelta(days=CFG.max_entry_age_days)
        body = feed(*(f'<title>{title}</title><guid>{title}</guid>'
                      f'<pubDate>{NOW - limit - late:%a, %d %b %Y %H:%M:%S} GMT</pubDate>'
                      for title, late in (('Just in', timedelta(0)), ('Too old', timedelta(seconds=1)),
                                          ('Years old', timedelta(days=4000)))),
                    '<title>No date</title><guid>n</guid>')
        got = news.entries_to_items(news.parse_feed(body), source(stale_hours=1000), CFG, NOW)
        self.assertEqual({i.title for i in got}, {'Just in', 'No date'})

    def test_garbage_raises(self):
        for body in (b'<html><body>Access denied</body></html>', b'not xml at all {',
                     b'/etc/passwd', b'https://example.com/rss'):
            with self.subTest(body=body), self.assertRaises(ValueError):
                news.entries_to_items(news.parse_feed(body), source(), CFG, NOW)

    def test_stale_feed_fails_source(self):
        with self.assertRaisesRegex(ValueError, 'stale'):
            items_of('rss_basic.xml', now=datetime(2026, 12, 17, 14, 0))
        self.assertEqual(len(items_of('rss_basic.xml', now=datetime(2026, 12, 17, 13, 0))), 3)
        newest = max(i.published_at for i in items_of('rss_basic.xml'))
        self.assertEqual(len(items_of('rss_basic.xml', now=newest + timedelta(hours=CFG.stale_feed_hours))), 3)

    def _get(self, chunks):
        resp = mock.Mock()
        resp.raw.read1.side_effect = [*chunks, b'']
        return mock.patch.object(news.requests, 'get', return_value=resp), resp

    def test_fetch_feed_stops_over_max_bytes(self):
        cfg = CFG.model_copy(update={'max_body_bytes': 10})
        patcher, resp = self._get([b'x' * 6, b'x' * 6, b'never read'])
        with patcher, self.assertRaisesRegex(ValueError, 'over 10 bytes'):
            news.fetch_feed('https://www.example.com/rss', cfg)
        self.assertEqual(resp.raw.read1.call_count, 2)
        resp.close.assert_called_once_with()

    def test_fetch_feed_takes_a_body_of_just_max_bytes(self):
        patcher, _resp = self._get([b'x' * 6, b'x' * 4])
        with patcher:
            self.assertEqual(news.fetch_feed('https://www.example.com/rss',
                                             CFG.model_copy(update={'max_body_bytes': 10})), b'x' * 10)

    def test_fetch_feed_total_deadline_stops_a_trickle(self):
        cfg = CFG.model_copy(update={'total_timeout_s': 30})
        patcher, resp = self._get([b'a'] * 100)
        clock = iter(range(0, 1000, 10))
        with patcher, mock.patch.object(news.time, 'monotonic', side_effect=lambda: next(clock)), \
                self.assertRaisesRegex(TimeoutError, '30'):
            news.fetch_feed('https://www.example.com/rss', cfg)
        resp.close.assert_called_once_with()


class RoundTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.fetched = []
        self.bodies = {}

    def fetch(self, url):
        self.fetched.append(url)
        body = self.bodies[url]
        if isinstance(body, Exception):
            raise body
        return body

    def add(self, slug, body, **kwargs):
        url = f'https://feeds.example.com/{slug}.xml'
        self.bodies[url] = body
        return sources.add_source(self.db, 'rss', slug, url=url, **kwargs)

    def run_round(self):
        with mock.patch.object(news, 'utcnow', return_value=NOW):
            return news.run_news_round(self.db, DEFAULTS, fetch=self.fetch)

    def test_a_feed_that_keeps_failing_is_named_after_a_while(self):
        self.add('down', requests.ConnectionError('connection refused'))
        self.add('gone', b'<html><body>404</body></html>')
        self.add('basic', fixture('rss_basic.xml'))
        limit = CFG.failing_note_hours
        self.run_at(0)
        half_a_second = 0.5 / 3600
        self.assertEqual(self.run_at(limit - half_a_second).skipped, [])
        notes = self.run_at(limit).skipped
        named = [slug for slug in ('down', 'gone', 'basic') if f' {slug} ' in ' '.join(notes)]
        self.assertEqual(named, ['down', 'gone'])
        self.assertEqual(len({skip_note_key(note) for note in notes}), 2)
        self.assertNotIn('refused', ' '.join(notes))

    def refuse(self, *slugs):
        for slug in slugs:
            self.bodies[f'https://feeds.example.com/{slug}.xml'] = requests.ConnectionError('network unreachable')

    def test_feed_errors_logged_and_reported_without_query_strings(self):
        url = 'https://paid.example.com/rss?token=SECRET'
        self.bodies[url] = requests.HTTPError(f'403 Client Error: Forbidden for url: {url}')
        sources.add_source(self.db, 'rss', 'paid', url=url)
        with self.assertLogs(news.__name__, level='WARNING') as logs:
            result = self.run_round()
        self.assertFalse(result.ok)
        for text in (*result.errors, *logs.output):
            self.assertNotIn('SECRET', text)
        self.assertIn('https://paid.example.com/rss', result.errors[0])

    def run_at(self, hours):
        with mock.patch.object(news, 'utcnow', return_value=NOW + timedelta(hours=hours)):
            return news.run_news_round(self.db, DEFAULTS, fetch=self.fetch)

    def asked(self, slug):
        return self.fetched.count(f'https://feeds.example.com/{slug}.xml')

    def test_a_feed_is_asked_at_its_own_interval(self):
        self.add('slow', fixture('google_news.xml'))
        self.add('basic', fixture('rss_basic.xml'))
        sources.set_fetch_minutes(self.db, 'rss:slow', 15)
        for minutes in range(0, 35, 5):
            self.run_at(minutes / 60)
        self.assertEqual((self.asked('slow'), self.asked('basic')), (3, 7))

    def rounds(self, start, end):
        five_minutes = 1 / 12
        return [self.run_at(start + n * five_minutes) for n in range(round((end - start) / five_minutes))]

    def test_a_feed_without_entries_has_its_own_stale_limit(self):
        self.add('quiet', feed())
        sources.set_stale_hours(self.db, 'rss:quiet', 200)
        self.run_at(0)
        self.assertTrue(self.run_at(200).ok)
        self.assertIn('no entries since', self.run_at(201).errors[0])

    def test_soft_time_limit_is_not_swallowed(self):
        self.add('slow', SoftTimeLimitExceeded())
        self.add('basic', fixture('rss_basic.xml'))
        with self.assertRaises(SoftTimeLimitExceeded):
            self.run_round()
        self.assertEqual(self.fetched, ['https://feeds.example.com/slow.xml'])

    def test_round_twice_saves_nothing_new(self):
        self.add('basic', fixture('rss_basic.xml'))
        self.assertEqual(self.run_round().saved, 3)
        second = self.run_round()
        self.assertEqual((second.ok, second.saved), (True, 0))
        self.assertEqual(self.db.intel_item.count_documents({}), 3)

    def test_same_guid_in_two_feeds_is_one_item(self):
        self.add('first', fixture('rss_basic.xml'))
        self.add('second', fixture('rss_basic.xml'))
        self.assertEqual(self.run_round().saved, 3)
        self.assertEqual({i.source_key for i in find(self.db, Item, {})}, {'rss:first'})


class PartialOutageHealthTest(IntelDbTestCase):
    def test_partial_failure_stays_healthy_total_outage_alerts(self):
        from intel.contracts import StageState, utcnow
        from intel.health import check_stale
        from intel.store import get
        from intel.tasks._lease import LocalLeases
        from intel.tasks._stage import run_stage
        sources.add_source(self.db, 'rss', 'good', url='https://good.example/rss')
        sources.add_source(self.db, 'rss', 'bad', url='https://bad.example/rss')
        fresh = feed('<title>Fed holds rates steady</title><link>https://good.example/a</link>'
                     f'<guid>a1</guid><pubDate>{utcnow():%a, %d %b %Y %H:%M:%S} GMT</pubDate>')
        dead = {'bad'}

        def fetch(url):
            if any(name in url for name in dead):
                raise ConnectionError('403 Forbidden')
            return fresh

        def collect():
            with self.assertLogs(news.__name__, level='WARNING'), \
                    mock.patch('intel.health.mail_receivers', return_value=[]):
                return run_stage('news', lambda d, s: news.run_news_round(d, s, fetch=fetch),
                                 db=self.db, settings=DEFAULTS, leases=LocalLeases())

        sent = []

        def check(after):
            return check_stale(self.db, DEFAULTS, utcnow() + after, receivers=['me@example.com'],
                               send=lambda s, b, r: sent.append(s) or True)

        self.assertTrue(collect().ok)
        self.assertIsNotNone(get(self.db, StageState, name='news').last_ok_at)
        check(timedelta(minutes=10))
        self.assertEqual(sent, [])
        dead.add('good')
        self.assertFalse(collect().ok)
        check(timedelta(minutes=31))
        self.assertEqual(sent, ['Intel: news down'])


if __name__ == '__main__':
    unittest.main()
