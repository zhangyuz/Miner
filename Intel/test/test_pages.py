from __future__ import annotations

import gzip
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import requests

from intel.contracts import Download, DownloadKind, Item, ItemKind
from intel.ingest import _public_web as web
from intel.ingest import pages
from intel.ingest._downloads import Refused
from intel.ingest._robots import Rules
from intel.ingest.pages import run_pages_round
from intel.originals import Original, OriginalPart, page_id
from intel.store import find, get, save_items, upsert

from _intel_testdb import IntelDbTestCase

NOW = datetime(2026, 12, 28, 15, 0)
ARTICLE = '<html><head><title>Fed holds rates</title></head><body><article>' + ''.join(
    f'<p>Paragraph {n}: the committee left the target range unchanged and said that inflation eased.</p>'
    for n in range(6)) + '</article></body></html>'
PAYWALLED = ARTICLE.replace(
    '</head>', '<script type="application/ld+json">{"isAccessibleForFree": "False"}</script></head>')


SLOW = {'/header': b'', '/chunk': b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n',
        '/moved': b'HTTP/1.1 302 Found\r\nLocation: /a\r\nTransfer-Encoding: chunked\r\n\r\n'}


class Site(BaseHTTPRequestHandler):
    answers: dict[str, tuple[int, dict, bytes]] = {}
    asked: list[tuple[str, dict]] = []
    waited_out: list[str] = []

    def do_GET(self):
        self.asked.append((self.path, dict(self.headers)))
        if self.path in SLOW:
            self.drip(SLOW[self.path])
            return
        status, headers, body = self.answers.get(self.path, (404, {}, b''))
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def drip(self, begin):
        try:
            self.wfile.write(begin)
            for _ in range(400):
                self.wfile.write(b'0')
                time.sleep(0.05)
        except OSError:
            return
        self.waited_out.append(self.path)

    def log_message(self, *_):
        pass


class SiteTestCase:
    def start_site(self):
        Site.answers, Site.asked, Site.waited_out = {}, [], []
        server = ThreadingHTTPServer(('127.0.0.1', 0), Site)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.site = f'http://news.example:{server.server_port}'
        patched = mock.patch.object(web, 'public_address', return_value='127.0.0.1')
        self.public_address = patched.start()
        self.addCleanup(patched.stop)

    def serve(self, path, body='', status=200, **headers):
        body = body if isinstance(body, bytes) else body.encode()
        Site.answers[path] = status, {'Content-Type': 'text/html', **headers}, body

    def paths(self):
        return [path for path, _ in Site.asked]


class PublicAddressTest(unittest.TestCase):
    def resolve(self, *addresses, port=443):
        found = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port)) for address in addresses]
        with mock.patch.object(web.socket, 'getaddrinfo', return_value=found) as asked:
            got = web.public_address('a.example', port)
        self.assertEqual(asked.call_args.args, ('a.example', port, socket.AF_INET, socket.SOCK_STREAM))
        return got

    def test_only_public_addresses_and_web_ports_are_used(self):
        self.assertEqual([self.resolve('93.184.215.14', port=port) for port in (80, 443)], ['93.184.215.14'] * 2)
        for addresses in (['127.0.0.1'], ['10.0.0.8'], ['172.18.0.3'], ['192.168.1.1'], ['169.254.169.254'],
                          ['100.100.1.1'], ['0.0.0.0'], ['224.0.0.1'], ['93.184.215.14', '127.0.0.1'],
                          ['127.0.0.1', '93.184.215.14']):
            with self.subTest(addresses), self.assertRaisesRegex(Refused, 'not a public address'):
                self.resolve(*addresses)
        for port in (22, 8080, 27017):
            with self.subTest(port), self.assertRaisesRegex(Refused, 'port'):
                self.resolve('93.184.215.14', port=port)

    def test_no_request_reaches_this_machine(self):
        with socket.create_server(('127.0.0.1', 0)) as server:
            server.settimeout(0.2)
            port = server.getsockname()[1]
            for url in (f'http://127.0.0.1:{port}/', f'https://localhost:{port}/', f'http://2130706433:{port}/',
                        f'http://[::1]:{port}/'):
                with self.subTest(url), mock.patch.object(web, 'WEB_PORTS', (port,)), \
                        self.assertRaises((Refused, requests.ConnectionError)):
                    web.fetch_public(url)
            with self.assertRaises(TimeoutError):
                server.accept()

    def test_the_checked_address_is_the_one_that_is_called(self):
        with mock.patch.object(web, 'public_address', return_value='93.184.215.14') as checked, \
                mock.patch.object(web.socket, 'create_connection', side_effect=OSError('no net in tests')) as called:
            for url in ('http://a.example/', 'https://a.example/'):
                with self.assertRaises(requests.ConnectionError):
                    web.fetch_public(url)
        self.assertEqual([c.args[0] for c in called.call_args_list], [('93.184.215.14', 80), ('93.184.215.14', 443)])
        self.assertEqual([c.args for c in checked.call_args_list], [('a.example', 80), ('a.example', 443)])

    def test_other_schemes_are_refused(self):
        for url in ('file:///etc/passwd', 'ftp://a.example/x', 'a.example/x', '//a.example/x', 'http:///x', ''):
            with self.subTest(url), self.assertRaisesRegex(Refused, 'not a web address'):
                web.fetch_public(url)


class RulesTest(unittest.TestCase):
    def test_the_rules_for_everyone(self):
        for rules, may, may_not in (
                ('Disallow: /private', '/ /a/private', '/private /private/a /private?b=1'),
                ('Disallow: /*/print/', '/print/1', '/news/print/1'),
                ('Disallow: /*?', '/news', '/news?id=1 /?a'),
                ('Disallow: /*.pdf$', '/a.pdf?b /a.pdf/b', '/a.pdf /a.pdf.pdf'),
                ('Disallow: /a$', '/a/ /ab', '/a'),
                ('Disallow: /a*b*c', '/acb /ab /ac', '/abc /a1b2c3 /aabbcc'),
                ('Disallow: */b*c', '/b /c', '/b1c /a/bc'),
                ('Disallow: /a:b', '/a', '/a:b'),
                ('Disallow: /a*b$', '/a /abc', '/ab /abab'),
                ('Disallow: *', '', '/ /a'),
                ('Allow: /\nDisallow: /members/', '/a', '/members/a'),
                ('Disallow: /\nAllow: /news/', '/news/a', '/ /a'),
                ('Disallow: /a\nAllow: /a', '/a', ''),
                ('Disallow: /%61%62\nAllow: /a*c', '/abc', '/ab'),
                ('Allow: /a\nDisallow: /a$', '/ab', '/a'),
                ('Disallow: /新闻', '/新', '/新闻/1 /%E6%96%B0%E9%97%BB'),
                ('Disallow: /caf%c3%a9\nDisallow: /%61b', '/a', '/café /ab'),
                ('Disallow: /a%2A\nDisallow: /b%24\nDisallow: /c$d', '/ab /b /c', '/a* /a%2ab /b$ /b%24c /c$d'),
                ('Disallow: /a?b=https://c.d', '/a?b=https', '/a?b=https%3A%2F%2Fc.d /a?b=https://c.d/e'),
                ('Disallow:', '/a', ''),
                ('disallow : /a # not /b\nDisallow /c', '/b', '/a /c')):
            for path in may.split() + may_not.split():
                with self.subTest(rules, path=path):
                    self.assertEqual(Rules(f'User-agent: *\n{rules}').allow(f'https://a.example{path}'),
                                     path in may.split())
        self.assertFalse(Rules('User-agent: *\nDisallow: /').allow('https://a.example'))

    def test_the_groups_that_apply(self):
        for text, forbidden in (
                ('User-agent: *\nDisallow: /a\n\nUser-agent: *\nDisallow: /b', '/a /b'),
                ('User-agent: x\nUser-agent: *\n\nDisallow: /a\nUser-agent: y\nDisallow: /b', '/a'),
                ('User-agent: *\nCrawl-delay: 9\nSitemap: https://a.example/s\nUser-agent: x\nDisallow: /a', '/a'),
                ('User-agent: *\nDisallow: /a\nUser-Agent: NewsArchiveBot/2\nDisallow: /b', '/b'),
                ('User-agent: *\nDisallow: /a\nUser-Agent: NewsArchiveBot 2\nDisallow: /b', '/b'),
                ('User-agent: *\nDisallow: /a\nUser-agent: newsarchivebot\nDisallow:', ''),
                ('\ufeffUser-agent: *\nDisallow: /a', '/a'),
                ('Disallow: /a', ''), ('<html>Not found: /a</html>', '')):
            with self.subTest(text):
                rules = Rules(text)
                self.assertEqual([path for path in ('/a', '/b') if not rules.allow(f'https://a.example{path}')],
                                 forbidden.split())


class FetchTest(SiteTestCase, unittest.TestCase):
    def setUp(self):
        self.start_site()

    def test_a_redirect_is_followed_and_checked_at_every_step(self):
        self.serve('/a', status=302, Location='/b')
        self.serve('/b', status=301, Location=f'{self.site}/c')
        self.serve('/c', 'the page')
        seen = []
        got = web.fetch_public(f'{self.site}/a', check=seen.append)
        self.assertEqual((got.url, got.body, got.content_type), (f'{self.site}/c', b'the page', 'text/html'))
        self.assertEqual(seen, [f'{self.site}/{name}' for name in 'abc'])
        self.serve('/a', status=302, Location='http://inside.example/')
        self.public_address.side_effect = lambda host, port: web.public_address.return_value \
            if host == 'news.example' else self.refuse(host)
        with self.assertRaisesRegex(Refused, 'inside'):
            web.fetch_public(f'{self.site}/a')

    def refuse(self, host):
        raise Refused(host)

    def test_the_address_that_is_checked_is_the_one_that_is_sent(self):
        seen = []
        for path in ('/x/../private/a', '/x/%2e%2e/private/a', '/%2E/private/a', '/x/./%7Ea', '/50%/é'):
            with self.assertRaises(requests.HTTPError):
                web.fetch_public(self.site + path, check=seen.append)
        self.assertEqual([url.removeprefix(self.site) for url in seen], self.paths())
        self.assertEqual(self.paths()[:3], ['/private/a'] * 3)

    def test_a_circle_of_redirects_ends(self):
        self.serve('/a', status=302, Location='/a')
        with self.assertRaisesRegex(Refused, 'redirects'):
            web.fetch_public(f'{self.site}/a')
        self.assertEqual(len(self.paths()), web.MAX_REDIRECTS + 1)

    def test_a_large_or_slow_answer_is_cut_off(self):
        self.serve('/a', 'x' * 2000)
        with self.assertRaisesRegex(ValueError, 'over 1999 bytes'):
            web.fetch_public(f'{self.site}/a', max_bytes=1999)
        with mock.patch.object(web, 'DEADLINE_S', -1), self.assertRaises(TimeoutError):
            web.fetch_public(f'{self.site}/a')

    def test_an_answer_that_drips_in_is_given_up(self):
        for path, limit in (('/header', 'TIMEOUT_S'), ('/chunk', 'DEADLINE_S')):
            with self.subTest(path), mock.patch.object(web, limit, 0.3), \
                    self.assertRaises((requests.Timeout, TimeoutError)):
                web.fetch_public(f'{self.site}{path}')
        self.assertEqual((self.paths(), Site.waited_out), (['/header', '/chunk'], []))

    def test_the_body_of_a_redirect_is_not_read(self):
        self.serve('/a', 'the page')
        self.assertEqual(web.fetch_public(f'{self.site}/moved').body, b'the page')
        self.assertEqual(Site.waited_out, [])

    def test_redirects_share_one_time_limit(self):
        self.serve('/a', status=302, Location='/a')
        with mock.patch.object(web, 'DEADLINE_S', 0.2), self.assertRaises(TimeoutError):
            web.fetch_public(f'{self.site}/a', check=lambda _: time.sleep(0.1))

    def test_a_redirect_to_an_address_in_chinese_is_followed(self):
        self.serve('/a', status=302, Location='/新闻'.encode().decode('latin-1'))
        self.serve('/%E6%96%B0%E9%97%BB', 'the page')
        self.assertEqual(web.fetch_public(f'{self.site}/a').body, b'the page')

    def test_nothing_of_this_machine_is_told(self):
        self.serve('/a', 'x')
        with mock.patch.dict('os.environ', {'HTTP_PROXY': 'http://127.0.0.1:1', 'http_proxy': 'http://127.0.0.1:1'}):
            web.fetch_public(f'{self.site}/a')
        self.assertEqual(Site.asked[0][1]['User-Agent'], web.USER_AGENT)
        self.assertNotIn('Authorization', Site.asked[0][1])


def post(n: int, *links: str, **fields) -> Item:
    return Item(**{'item_id': f'x:{n}', 'kind': ItemKind.TWEET, 'source_key': 'x:a', 'published_at': NOW,
                   'fetched_at': NOW, 'text': 't', 'links': list(links), **fields})


class PagesTest(SiteTestCase, IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.start_site()

    def run_at(self, now=NOW):
        return run_pages_round(self.db, None, now)

    def link(self, path: str) -> str:
        return self.site + path

    def errors(self) -> dict[str, str]:
        return {d.url.removeprefix(self.site): d.error for d in find(self.db, Download, {}, sort=[('url', 1)])}

    def test_the_text_behind_a_link_goes_into_the_archive(self):
        self.serve('/short', status=301, Location='/a')
        self.serve('/a', ARTICLE)
        self.serve('/b', ARTICLE.replace('Fed holds', 'Fed cuts'))
        save_items(self.db, [post(1, self.link('/short')), post(2, self.link('/short')), Item(
            item_id='rss:1', kind=ItemKind.NEWS, source_key='rss:a', published_at=NOW, fetched_at=NOW, text='t',
            url=self.link('/b'))])
        self.assertEqual([(r.saved, r.errors) for r in (self.run_at(), self.run_at())], [(2, []), (0, [])])
        page = get(self.db, Original, item_id=page_id(self.link('/short')))
        self.assertEqual((page.part, page.title, page.url, page.source_key),
                         (OriginalPart.PAGE, 'Fed holds rates', self.link('/a'), 'web:news.example'))
        self.assertIn('Paragraph 5: the committee left the target range', page.text)
        self.assertGreater(page.fetched_at, NOW - timedelta(days=365))
        self.assertEqual(self.errors(), {'/short': '', '/b': ''})

    def test_links_to_posts_and_videos_are_no_pages(self):
        save_items(self.db, [post(1, 'https://x.com/a/status/1', 'https://www.youtube.com/watch?v=1', 'https://youtu.be/1',
                                  'https://open.spotify.com/x', 'https://podcasts.apple.com/x', 'ftp://news.example/a',
                                  'https://twitter.com')])
        self.assertEqual((self.run_at().saved, self.errors(), self.paths()), (0, {}, []))

    def test_what_a_site_does_not_give_is_only_noted(self):
        self.serve('/robots.txt', 'User-agent: *\nDisallow: /private')
        self.serve('/paywall', PAYWALLED)
        self.serve('/empty', '<html><body>Checking your browser</body></html>')
        self.serve('/file', ARTICLE, **{'Content-Type': 'application/pdf'})
        self.serve('/login', status=403)
        self.serve('/packed', gzip.compress(ARTICLE.encode()))
        for path in ('/paywall', '/empty', '/file', '/login', '/private/a', '/packed'):
            save_items(self.db, [post(1, self.link(path))])
            self.run_at()
            self.db.intel_item.delete_many({})
        errors = self.errors()
        self.assertTrue(errors.pop('/login').startswith('403 '))
        self.assertEqual(errors, {'/paywall': 'paywall', '/empty': 'no article text', '/private/a': 'robots.txt',
                                  '/packed': 'no article text', '/file': 'application/pdf is no web page'})
        self.assertNotIn('/private/a', self.paths())
        self.assertEqual((find(self.db, Original, {}), find(self.db, Download, {'retry_at': {'$ne': None}})), ([], []))

    def test_a_page_whose_extraction_hangs_or_breaks_is_tried_again(self):
        self.serve('/a', ARTICLE)
        save_items(self.db, [post(1, self.link('/a'))])
        for hours, code, limit, error in ((0, 'import time; time.sleep(60)', 0.1, 'the text was not found in time'),
                                          (1, 'raise SystemExit(3)', 60, 'the extraction ended with 3')):
            with mock.patch.multiple(pages, _EXTRACT=[sys.executable, '-c', code], EXTRACTION_S=limit):
                self.assertFalse(self.run_at(NOW + timedelta(hours=hours)).ok)
            self.assertEqual(self.errors()['/a'], error)
        self.assertEqual(self.run_at(NOW + timedelta(hours=3)).saved, 1)

    def test_the_extraction_knows_no_secrets_and_ends_by_itself(self):
        tell = 'import json, os; print(json.dumps({"text": " ".join(os.environ)}))'
        with mock.patch.dict(os.environ, A_KEY='secret'), \
                mock.patch.object(pages, '_EXTRACT', [sys.executable, '-c', tell]):
            self.assertNotIn('A_KEY', pages._article(web.Page('', '', b''))['text'])
        slow = b'<html' + b' ' * 1_000_000 + b'x/>'
        done = subprocess.run([*pages._EXTRACT, 'u', '1'], input=slow, capture_output=True, timeout=60)
        self.assertIn(done.returncode, (-signal.SIGXCPU, -signal.SIGKILL))

    def test_a_site_whose_rules_cannot_be_read_is_asked_later(self):
        self.serve('/a', ARTICLE)
        save_items(self.db, [post(1, self.link('/a'))])
        for status, hours in ((500, 0), (429, 1)):
            self.serve('/robots.txt', status=status)
            self.assertFalse(self.run_at(NOW + timedelta(hours=hours)).ok)
        self.assertEqual(self.paths(), ['/robots.txt'] * 2)
        self.serve('/robots.txt', status=404)
        self.assertEqual(self.run_at(NOW + timedelta(hours=3)).saved, 1)

    def test_a_site_is_asked_for_few_pages_at_a_time(self):
        for n in range(5):
            self.serve(f'/{n}', ARTICLE)
        save_items(self.db, [post(1, *(self.link(f'/{n}') for n in range(5)))])
        self.assertEqual([self.run_at().saved for _ in range(4)], [2, 2, 1, 0])
        self.assertEqual(self.paths().count('/robots.txt'), 3)

    def test_a_site_that_forbids_is_left_alone_for_a_day(self):
        self.leaves_alone_for_a_day(403)

    def test_a_site_that_is_asked_too_often_is_left_alone_for_a_day(self):
        self.leaves_alone_for_a_day(429)

    def leaves_alone_for_a_day(self, status):
        def asked():
            return [path for path in self.paths() if path != '/robots.txt']
        for n in range(9):
            self.serve(f'/{n}', status=status)
        save_items(self.db, [post(1, self.link('/0'))])
        self.run_at()
        save_items(self.db, [post(2, *(self.link(f'/{n}') for n in range(1, 9)))])
        for _ in range(3):
            self.run_at()
        self.assertEqual(len(asked()), 3)
        self.assertEqual([(d.attempts, d.retry_at) for d in find(self.db, Download, {'error': pages.NOT_ASKED})],
                         [(0, NOW + timedelta(days=1))] * 6)
        for hours in (1, 23):
            self.run_at(NOW + timedelta(hours=hours))
        self.assertEqual((len(asked()), list(self.errors().values()).count(pages.NOT_ASKED)), (3, 6))
        self.run_at(NOW + timedelta(days=1))
        self.assertEqual(len(asked()), 5)

    def test_a_refusal_counts_for_the_site_that_refused(self):
        for n in range(4):
            upsert(self.db, Download(url=f'https://short.example/{n}', kind=DownloadKind.PAGE, attempts=1, asked_at=NOW,
                                     error=f'403 Client Error: Forbidden for url: {self.link("/x")}'))
        self.serve('/a', ARTICLE)
        save_items(self.db, [post(1, self.link('/a'), 'http://short.example/a')])
        self.run_at()
        self.assertEqual({path: self.errors()[path] == pages.NOT_ASKED for path in ('/a', 'http://short.example/a')},
                         {'/a': True, 'http://short.example/a': False})

    def test_missing_pages_do_not_close_a_site(self):
        for n in range(4):
            upsert(self.db, Download(url=self.link(f'/{n}'), kind=DownloadKind.PAGE, attempts=1, asked_at=NOW,
                                     error=f'404 Client Error: Not Found for url: {self.link("/x")}'))
        self.serve('/a', ARTICLE)
        save_items(self.db, [post(1, self.link('/a'))])
        self.assertEqual(self.run_at().saved, 1)


if __name__ == '__main__':
    unittest.main()
