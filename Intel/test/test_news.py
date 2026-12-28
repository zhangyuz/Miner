"""News RSS collector: feed -> news items, per-source isolation, idempotent rounds."""
import contextlib
import gzip
import hashlib
import threading
import time
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
    def test_rss_item_fields(self):
        items = {i.title: i for i in items_of('rss_basic.xml')}
        self.assertEqual(len(items), 3)
        first = items['Chipmaker shares jump after upbeat guidance']
        self.assertEqual(first.item_id, 'rss:' + sha1('a-1'))
        self.assertEqual(first.kind, 'news')
        self.assertEqual(first.source_key, 'rss:example')
        self.assertEqual(first.text, 'Body & more Second line.')
        self.assertEqual(first.url, 'https://www.example.com/news/a-1?mod=rss')
        self.assertEqual(first.author, 'example.com')
        self.assertEqual(first.lang, 'en')
        self.assertEqual(first.published_at, datetime(2026, 12, 13, 13, 41))
        self.assertEqual(first.fetched_at, NOW)
        self.assertEqual(items['Stocks rise into the close'].text, 'Stocks rise into the close')

    def test_entry_without_guid_uses_link_and_without_both_skipped(self):
        items = {i.title: i for i in items_of('rss_basic.xml')}
        self.assertEqual(items['Oil slips on weak demand'].item_id,
                         'rss:' + sha1('https://www.example.com/news/a-3'))
        self.assertEqual(items['Oil slips on weak demand'].text, 'Plain dek')
        body = feed('<title>Orphan entry</title><pubDate>Sun, 13 Dec 2026 14:00:00 GMT</pubDate>',
                    '<title>Kept entry</title><guid>k-1</guid>'
                    '<pubDate>Sun, 13 Dec 2026 14:00:00 GMT</pubDate>')
        got = news.entries_to_items(news.parse_feed(body), source(), CFG, NOW)
        self.assertEqual([i.title for i in got], ['Kept entry'])
        self.assertEqual(got[0].author, 'Example Markets')    # no link host -> source name
        self.assertEqual(got[0].lang, '')

    def test_google_news_title_author_text(self):
        items = items_of('google_news.xml', src=source('rss:wire', 'Wire Markets'))
        self.assertEqual(len(items), 1)          # quote page and bare RIC dropped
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

    def test_title_unescaped_stripped_and_capped(self):
        date = '<pubDate>Sun, 13 Dec 2026 14:00:00 GMT</pubDate>'
        body = feed(f'<title><![CDATA[<b>Fed</b> &amp; markets &#8212; S&P 500 < 5000]]></title>'
                    f'<guid>t-1</guid>{date}',
                    f'<title>{"Long headline " * 50}</title><guid>t-2</guid>{date}')
        cfg = CFG.model_copy(update={'max_title_chars': 40})
        got = {i.item_id: i for i in news.entries_to_items(news.parse_feed(body), source(), cfg, NOW)}
        self.assertEqual(got['rss:' + sha1('t-1')].title, 'Fed & markets \u2014 S&P 500 < 5000')
        self.assertEqual(got['rss:' + sha1('t-2')].title, ('Long headline ' * 3)[:40])
        self.assertEqual(len(got), 2)
        self.assertEqual(CFG.max_title_chars, 500)

    def test_section_and_quote_pages_dropped(self):
        date = '<pubDate>Sun, 13 Dec 2026 14:00:00 GMT</pubDate>'
        src = '<source url="https://www.example-wire.com">Example Wire</source>'
        body = feed(f'<title>Commodities Market Headlines | Breaking Stock Market News - Example Wire'
                    f'</title><guid>s-1</guid>{date}{src}',
                    f'<title>2419.HK Stock Analysis: Prediction, Earnings, Dividend - Example Wire'
                    f'</title><guid>s-2</guid>{date}{src}',
                    f'<title>Gold slides as dollar firms - Example Wire</title><guid>s-3</guid>'
                    f'{date}{src}')
        got = news.entries_to_items(news.parse_feed(body), source(), CFG, NOW)
        self.assertEqual([i.title for i in got], ['Gold slides as dollar firms'])

    def test_bare_ticker_title_dropped_but_unspaced_chinese_kept(self):
        date = '<pubDate>Sun, 13 Dec 2026 14:00:00 GMT</pubDate>'
        body = feed(f'<title>NVDA</title><guid>b-1</guid>{date}',
                    f'<title>美联储紧急降息50个基点</title><guid>b-2</guid>{date}')
        got = news.entries_to_items(news.parse_feed(body), source(), CFG, NOW)
        self.assertEqual([i.title for i in got], ['美联储紧急降息50个基点'])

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
        # fetch time stands in for the missing or future date: marked estimated
        self.assertEqual({t: i.date_estimated for t, i in items.items()},
                         {'Offset dated': False, 'No date at all': True, 'From the future': True})

    def test_slightly_future_date_is_clock_skew_not_estimated(self):
        """A feed clock a few minutes ahead keeps its date (clamped to fetch time), not estimated."""
        tol = CFG.future_tolerance_minutes
        future = datetime(2026, 12, 14, 12, 0)                  # 'From the future' in the fixture
        for now, estimated in ((future - timedelta(minutes=tol), False),
                               (future - timedelta(minutes=tol, seconds=1), True)):
            items = {i.title: i for i in items_of('undated_offsets.xml', now=now)}
            self.assertEqual(items['From the future'].date_estimated, estimated, now)
            self.assertEqual(items['From the future'].published_at, now)

    def test_max_entries_keeps_newest(self):
        cfg = CFG.model_copy(update={'max_entries_per_feed': 2})
        self.assertEqual([i.title for i in items_of('rss_basic.xml', cfg=cfg)],
                         ['Chipmaker shares jump after upbeat guidance', 'Stocks rise into the close'])

    def test_text_capped(self):
        cfg = CFG.model_copy(update={'max_text_chars': 8})
        first = items_of('rss_basic.xml', cfg=cfg)[0]
        self.assertEqual(first.text, 'Body & m')

    def test_a_feeds_own_stale_limit_replaces_the_usual_one(self):
        newest = max(i.published_at for i in items_of('rss_basic.xml'))
        for own in (336, 24):
            slow = source(stale_hours=own)
            with self.subTest(own=own):
                limit = newest + timedelta(hours=own)
                self.assertTrue(items_of('rss_basic.xml', now=limit, src=slow))
                with self.assertRaisesRegex(ValueError, 'stale'):
                    items_of('rss_basic.xml', now=limit + timedelta(seconds=1), src=slow)

    def test_entries_older_than_the_age_limit_are_left_out(self):
        limit = timedelta(days=CFG.max_entry_age_days)
        body = feed(*(f'<title>{title}</title><guid>{title}</guid>'
                      f'<pubDate>{NOW - limit - late:%a, %d %b %Y %H:%M:%S} GMT</pubDate>'
                      for title, late in (('Just in', timedelta(0)), ('Too old', timedelta(seconds=1)),
                                          ('Years old', timedelta(days=4000)))),
                    '<title>No date</title><guid>n</guid>')
        got = news.entries_to_items(news.parse_feed(body), source(stale_hours=1000), CFG, NOW)
        self.assertEqual({i.title for i in got}, {'Just in', 'No date'})

    def test_a_feed_whose_entries_cannot_be_read_fails(self):
        nameless = '<title>Neither id nor link</title>'
        with self.assertLogs(news.__name__, level='WARNING'), self.assertRaisesRegex(ValueError, 'can be read'):
            news.entries_to_items(news.parse_feed(feed(nameless)), source(), CFG, NOW)
        with self.assertLogs(news.__name__, level='WARNING'):
            body = feed(nameless, '<title>Good news</title><guid>g</guid>')
            got = news.entries_to_items(news.parse_feed(body), source(), CFG, NOW)
        self.assertEqual([i.title for i in got], ['Good news'])

    def test_garbage_raises(self):
        for body in (b'<html><body>Access denied</body></html>', b'not xml at all {',
                     b'/etc/passwd', b'https://example.com/rss'):
            with self.subTest(body=body), self.assertRaises(ValueError):
                news.entries_to_items(news.parse_feed(body), source(), CFG, NOW)

    def test_a_feed_without_entries_gives_no_items(self):
        self.assertEqual(news.entries_to_items(news.parse_feed(feed()), source(), CFG, NOW), [])

    def test_a_feed_cut_off_before_its_first_entry_raises(self):
        with self.assertRaisesRegex(ValueError, 'not a feed'):
            news.parse_feed(feed()[:-20], 'https://feeds.example.com/cut.xml')

    def test_a_well_formed_page_that_is_no_feed_raises(self):
        with self.assertRaisesRegex(ValueError, 'not a feed'):
            news.parse_feed(b'<html><body><p>Access denied</p></body></html>', 'https://feeds.example.com/wall.xml')

    def test_stale_feed_fails_source(self):
        with self.assertRaisesRegex(ValueError, 'stale'):
            items_of('rss_basic.xml', now=datetime(2026, 12, 17, 14, 0))   # 96 h 19 min later
        self.assertEqual(len(items_of('rss_basic.xml', now=datetime(2026, 12, 17, 13, 0))), 3)
        newest = max(i.published_at for i in items_of('rss_basic.xml'))
        self.assertEqual(len(items_of('rss_basic.xml', now=newest + timedelta(hours=CFG.stale_feed_hours))), 3)

    def _get(self, chunks):
        resp = mock.Mock()
        resp.raw.read1.side_effect = [*chunks, b'']
        return mock.patch.object(news.requests, 'get', return_value=resp), resp

    def test_fetch_feed_sends_ua_timeout_and_streams(self):
        patcher, resp = self._get([b'<rss', b'/>'])
        with patcher as get:
            self.assertEqual(news.fetch_feed('https://www.example.com/rss', CFG), b'<rss/>')
        get.assert_called_once_with('https://www.example.com/rss', timeout=CFG.timeout_s,
                                    headers={'User-Agent': CFG.user_agent}, stream=True)
        resp.raise_for_status.assert_called_once_with()
        resp.close.assert_called_once_with()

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

    def _serve(self, body: bytes, *headers: tuple[str, str], pause_s: float = 0.0,
               step: int = 1 << 20) -> tuple[str, list[int]]:
        served = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                for name, value in headers:
                    self.send_header(name, value)
                self.end_headers()
                with contextlib.suppress(OSError):
                    for start in range(0, len(body), step):
                        self.wfile.write(body[start:start + step])
                        served.append(start)
                        time.sleep(pause_s)

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return f'http://127.0.0.1:{server.server_port}/rss', served

    def test_fetch_feed_reads_plain_compressed_and_chunked_bodies(self):
        body = feed() * 40
        packed = gzip.compress(body)
        chunked = b''.join(b'%x\r\n%s\r\n' % (len(part), part) for part in (body[:700], body[700:], b''))
        for name, sent, *headers in (
                ('plain', body, ('Content-Length', str(len(body)))),
                ('gzip', packed, ('Content-Encoding', 'gzip'), ('Content-Length', str(len(packed)))),
                ('chunked', chunked, ('Transfer-Encoding', 'chunked'))):
            with self.subTest(name):
                self.assertEqual(news.fetch_feed(self._serve(sent, *headers)[0], CFG), body)

    def test_fetch_feed_leaves_a_server_that_trickles_bytes(self):
        cfg = CFG.model_copy(update={'total_timeout_s': 0.2})
        url, served = self._serve(b'a' * 1000, ('Content-Length', '1000'), pause_s=0.01, step=1)
        with self.assertRaisesRegex(TimeoutError, '0.2'):
            news.fetch_feed(url, cfg)
        self.assertLess(len(served), 1000)

    def test_fetch_feed_total_deadline_stops_a_trickle(self):
        cfg = CFG.model_copy(update={'total_timeout_s': 30})
        patcher, resp = self._get([b'a'] * 100)
        clock = iter(range(0, 1000, 10))          # every read takes 10 s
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

    def test_round_saves_enabled_rss_only(self):
        self.add('basic', fixture('rss_basic.xml'))
        self.add('off', fixture('google_news.xml'))
        sources.set_enabled(self.db, 'rss:off', False)
        sources.add_source(self.db, 'youtube', 'UC' + 'x' * 22)
        result = self.run_round()
        self.assertEqual((result.ok, result.saved, result.errors), (True, 3, []))
        self.assertEqual(self.fetched, ['https://feeds.example.com/basic.xml'])
        stored = find(self.db, Item, {})
        self.assertEqual({i.source_key for i in stored}, {'rss:basic'})

    def test_a_failing_feed_is_a_fixed_note_while_others_work(self):
        """One dead feed must not mark news down (review A I2); its key goes to the log."""
        self.add('down', requests.ConnectionError('connection refused'))
        self.add('basic', fixture('rss_basic.xml'))
        with self.assertLogs(news.__name__, level='WARNING') as logs:
            result = self.run_round()
        self.assertEqual((result.ok, result.errors, result.skipped), (True, [], []))
        self.assertEqual(result.saved, 3)
        self.assertIn('rss:down', '\n'.join(logs.output))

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

    def test_a_feed_that_works_again_is_not_named(self):
        self.add('shaky', requests.ConnectionError('connection refused'))
        self.add('basic', fixture('rss_basic.xml'))
        url = 'https://feeds.example.com/shaky.xml'
        self.run_at(0)
        self.bodies[url] = fixture('google_news.xml')
        self.run_at(1)
        self.bodies[url] = requests.ConnectionError('connection refused')
        self.run_at(2)
        self.assertEqual(self.run_at(CFG.failing_note_hours).skipped, [])
        self.assertIn('shaky', self.run_at(CFG.failing_note_hours + 2).skipped[0])

    def refuse(self, *slugs):
        for slug in slugs:
            self.bodies[f'https://feeds.example.com/{slug}.xml'] = requests.ConnectionError('network unreachable')

    def recover(self, *slugs):
        for slug in slugs:
            self.bodies[f'https://feeds.example.com/{slug}.xml'] = fixture('rss_basic.xml')

    def test_after_an_outage_of_every_feed_none_is_named(self):
        self.add('basic', fixture('rss_basic.xml'))
        self.add('slow', fixture('rss_basic.xml'))
        sources.set_fetch_minutes(self.db, 'rss:slow', 30)
        hours = CFG.failing_note_hours + 1
        self.refuse('slow')
        self.run_at(0)
        self.refuse('basic')
        for half_hour in range(1, 2 * hours):
            self.assertEqual(self.run_at(half_hour / 2).skipped, [])
        self.recover('basic')
        self.assertEqual(self.run_at(hours).skipped, [])
        self.recover('slow')
        self.assertEqual([self.run_at(hours + late).skipped for late in (0.1, 0.5, 0.6)], [[], [], []])

    def test_the_time_of_an_outage_does_not_count_for_a_slow_feed_that_failed_before_it(self):
        hours = CFG.failing_note_hours + 1
        self.add_every(60 * hours, 'slow')
        self.add_every(5, 'basic')
        self.refuse('slow')
        self.run_at(0)
        self.refuse('basic')
        self.run_at(5 / 60)
        self.run_at(hours)
        self.recover('basic')
        self.assertEqual(self.run_at(hours + 5 / 60).skipped, [])

    def test_one_failed_request_is_not_a_failing_feed(self):
        self.add('daily', requests.ConnectionError('connection refused'))
        self.add('basic', fixture('rss_basic.xml'))
        sources.set_fetch_minutes(self.db, 'rss:daily', 1440)
        self.run_at(0)
        self.assertEqual(self.run_at(23).skipped, [])
        self.assertIn('daily', self.run_at(24).skipped[0])

    def test_the_note_of_failing_feeds_stays_while_a_slow_one_is_not_asked(self):
        self.add('slow', requests.ConnectionError('connection refused'))
        self.add('basic', fixture('rss_basic.xml'))
        sources.set_fetch_minutes(self.db, 'rss:slow', 60)
        self.run_at(0)
        notes = self.run_at(CFG.failing_note_hours).skipped
        self.assertEqual(self.run_at(CFG.failing_note_hours + 0.5).skipped, notes)
        self.assertEqual(self.fetched.count('https://feeds.example.com/slow.xml'), 2)

    def test_html_body_fails_source(self):
        self.add('wall', b'<!DOCTYPE html><html><body><h1>Are you a robot?</h1></body></html>')
        self.add('basic', fixture('rss_basic.xml'))
        with self.assertLogs(news.__name__, level='WARNING') as logs:
            result = self.run_round()
        self.assertEqual((result.ok, result.skipped), (True, []))
        self.assertIn('rss:wall', '\n'.join(logs.output))
        self.assertEqual(result.saved, 3)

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

    def test_a_feed_without_entries_is_no_failure(self):
        self.add('quiet', feed())
        self.add('basic', fixture('rss_basic.xml'))
        with self.assertLogs(news.__name__, level='INFO') as logs:
            result = self.run_round()
        self.assertEqual((result.ok, result.saved, result.skipped), (True, 3, []))
        self.assertEqual([line.split(':', 2)[2] for line in logs.output], ['rss:quiet: the feed has no entries'])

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

    def test_a_round_that_starts_a_little_early_still_asks(self):
        self.add('slow', fixture('rss_basic.xml'))
        sources.set_fetch_minutes(self.db, 'rss:slow', 15)
        self.run_at(0)
        half_a_round_early = 12.5
        self.run_at((half_a_round_early - 0.1) / 60)
        self.assertEqual(self.asked('slow'), 1)
        self.run_at(half_a_round_early / 60)
        self.assertEqual(self.asked('slow'), 2)

    def test_a_failed_feed_waits_for_its_interval_too(self):
        self.add('refusing', requests.HTTPError('429 Client Error: Too Many Requests'))
        self.add('basic', fixture('rss_basic.xml'))
        sources.set_fetch_minutes(self.db, 'rss:refusing', 60)
        for minutes in (0, 5, 55, 60):
            self.run_at(minutes / 60)
        self.assertEqual(self.asked('refusing'), 2)

    def test_a_round_ended_by_its_time_limit_remembers_which_feeds_it_asked(self):
        self.add('slow', requests.HTTPError('429 Client Error: Too Many Requests'))
        self.add('hanging', SoftTimeLimitExceeded())
        sources.set_fetch_minutes(self.db, 'rss:slow', 60)
        for minutes in (0, 5):
            with self.assertRaises(SoftTimeLimitExceeded):
                self.run_at(minutes / 60)
        self.assertEqual((self.asked('slow'), self.asked('hanging')), (1, 2))

    def test_a_round_in_which_no_feed_is_due_is_as_good_as_the_last_one(self):
        self.add('slow', fixture('rss_basic.xml'))
        sources.set_fetch_minutes(self.db, 'rss:slow', 60)
        self.run_at(0)
        result = self.run_at(5 / 60)
        self.assertEqual((result.ok, result.saved, result.skipped), (True, 0, []))
        self.refuse('slow')
        self.assertFalse(self.run_at(1).ok)
        since_15_utc = ['no feed has worked since 2026-12-13 15:00 UTC']
        self.assertEqual(self.run_at(65 / 60).errors, since_15_utc)
        self.assertIn('unreachable', self.run_at(2).errors[0])
        self.assertEqual(self.run_at(125 / 60).errors, since_15_utc)
        self.recover('slow')
        self.assertTrue(self.run_at(3).ok)
        self.assertTrue(self.run_at(185 / 60).ok)

    def test_a_dead_feed_asked_alone_does_not_fail_the_round_while_slower_ones_work(self):
        self.add('dead', requests.ConnectionError('connection refused'))
        self.add('slow', fixture('rss_basic.xml'))
        sources.set_fetch_minutes(self.db, 'rss:slow', 60)
        self.run_at(0)
        self.assertTrue(self.run_at(5 / 60).ok)
        self.refuse('slow')
        self.assertFalse(self.run_at(1).ok)
        self.assertFalse(self.run_at(65 / 60).ok)

    def test_no_feed_has_ever_worked(self):
        self.add('dead', requests.ConnectionError('connection refused'))
        sources.set_fetch_minutes(self.db, 'rss:dead', 60)
        self.run_at(0)
        self.assertEqual(self.run_at(5 / 60).errors, ['no feed has worked yet'])

    def add_every(self, minutes, *slugs):
        for slug in slugs:
            self.add(slug, fixture('rss_basic.xml'))
            sources.set_fetch_minutes(self.db, f'rss:{slug}', minutes)

    def rounds(self, start, end):
        five_minutes = 1 / 12
        return [self.run_at(start + n * five_minutes) for n in range(round((end - start) / five_minutes))]

    def test_a_dead_feed_is_named_although_all_fail_now_and_then(self):
        self.add_every(5, 'dead', 'one', 'two')
        self.refuse('dead')
        notes = []
        for hour in range(0, 10, 2):
            self.recover('one', 'two')
            notes += self.rounds(hour, hour + 23 / 12)
            self.refuse('one', 'two')
            self.assertFalse(self.run_at(hour + 23 / 12).ok)
        named = {note for result in notes for note in result.skipped}
        self.assertEqual([('dead' in note) for note in named], [True])

    def test_a_dead_feed_is_named_although_the_others_are_asked_in_other_rounds(self):
        self.add_every(30, 'dead')
        self.refuse('dead')
        self.run_at(0)
        self.add_every(30, 'good')
        results = self.rounds(0.25, CFG.failing_note_hours + 1)
        self.assertEqual(self.asked('good'), self.asked('dead'))
        self.assertTrue(all(result.ok for result in results[1:]))
        self.assertIn('dead', results[-1].skipped[0])

    def test_one_failed_request_is_no_outage_while_another_feed_worked_lately(self):
        self.add_every(60, 'first')
        self.run_at(0)
        self.add_every(60, 'second')
        self.run_at(0.75)
        self.refuse('first')
        self.assertTrue(all(result.ok for result in self.rounds(1, 1.75)))
        self.refuse('second')
        self.assertFalse(self.run_at(1.75).ok)

    def test_an_outage_that_begins_inside_a_round_is_seen_in_the_next_one(self):
        self.add_every(1440, 'slow')
        self.add_every(5, 'one', 'two')
        self.refuse('one', 'two')
        self.assertTrue(self.run_at(0).ok)
        self.assertFalse(self.run_at(5 / 60).ok)

    def test_known_dead_feeds_asked_alone_are_no_outage(self):
        self.add_every(5, 'dead', 'gone')
        self.add_every(60, 'slow')
        self.run_at(0)
        self.refuse('dead', 'gone')
        self.rounds(5 / 60, 1)
        self.assertTrue(all(result.ok for result in self.rounds(1, 3)))

    def test_an_outage_ends_with_the_last_failing_feed_switched_off(self):
        self.add('dead', requests.ConnectionError('connection refused'))
        self.assertFalse(self.run_at(0).ok)
        sources.set_enabled(self.db, 'rss:dead', False)
        self.assertTrue(self.run_at(1).ok)

    def test_a_feed_without_entries_has_its_own_stale_limit(self):
        self.add('quiet', feed())
        sources.set_stale_hours(self.db, 'rss:quiet', 200)
        self.run_at(0)
        self.assertTrue(self.run_at(200).ok)
        self.assertIn('no entries since', self.run_at(201).errors[0])

    def test_a_feed_switched_off_starts_anew(self):
        self.add('quiet', feed())
        self.run_at(0)
        sources.set_enabled(self.db, 'rss:quiet', False)
        self.run_at(1)
        sources.set_enabled(self.db, 'rss:quiet', True)
        self.assertTrue(self.run_at(CFG.stale_feed_hours + 2).ok)

    def test_a_feed_without_entries_for_as_long_as_a_stale_one_counts_as_failed(self):
        self.add('quiet', feed())
        self.add('second', fixture('rss_basic.xml'))
        limit = CFG.stale_feed_hours
        self.bodies['https://feeds.example.com/second.xml'] = requests.ConnectionError('refused')
        self.assertEqual(self.run_at(0).errors[0].split(':')[1], 'second')
        self.assertEqual(len(self.run_at(limit).errors), 1)
        with self.assertLogs(news.__name__, level='WARNING') as logs:
            result = self.run_at(limit + 1)
        self.assertEqual([e.split(':')[1] for e in result.errors], ['quiet', 'second'])
        self.assertIn(f'no entries since {NOW:%Y-%m-%d %H:%M}', '\n'.join(logs.output))

    def test_a_feed_that_has_entries_again_starts_anew(self):
        url = 'https://feeds.example.com/quiet.xml'
        self.add('quiet', feed())
        self.run_at(0)
        self.bodies[url] = fixture('rss_basic.xml')
        self.assertEqual(self.run_at(1).saved, 3)
        self.bodies[url] = feed()
        self.assertTrue(self.run_at(2).ok)
        self.assertTrue(self.run_at(CFG.stale_feed_hours + 1).ok)
        self.assertFalse(self.run_at(CFG.stale_feed_hours + 3).ok)

    def test_a_failed_fetch_does_not_hide_how_long_a_feed_has_been_empty(self):
        self.add('quiet', feed())
        self.run_at(0)
        self.bodies['https://feeds.example.com/quiet.xml'] = requests.ConnectionError('refused')
        self.run_at(1)
        self.bodies['https://feeds.example.com/quiet.xml'] = feed()
        self.assertIn('no entries since', self.run_at(CFG.stale_feed_hours + 1).errors[0])

    def test_a_feed_without_entries_does_not_hide_that_every_other_one_fails(self):
        self.add('quiet', feed())
        self.add('down', requests.ConnectionError('connection refused'))
        with self.assertLogs(news.__name__, level='WARNING'):
            result = self.run_round()
        self.assertEqual((result.ok, len(result.errors)), (False, 1))

    def test_every_feed_failing_fails_the_round(self):
        self.add('down', requests.ConnectionError('connection refused'))
        self.add('wall', b'<!DOCTYPE html><html><body>robot?</body></html>')
        with self.assertLogs(news.__name__, level='WARNING'):
            result = self.run_round()
        self.assertFalse(result.ok)
        self.assertEqual([e.split(':', 2)[1] for e in result.errors], ['down', 'wall'])
        self.assertEqual(result.skipped, [])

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
    """probe_health.py: one of two feeds down must not alert, and the later total outage must."""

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
