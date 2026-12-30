import errno
import gzip
import io
import json
import re
import tempfile
import threading
import unittest
import zlib
from collections import Counter
from contextlib import redirect_stderr
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

from research.intel_replay import replay, replay_articles
from research.intel_replay.replay_articles import (ArticleFiles, Refused,
                                            article_points, count_days, count_file, matcher_for, only_run)
from research.intel_replay.replay_data import ReplayPlan

from test_replay import a_theme

DAY = date(2024, 3, 1)


def a_plan(*themes, start=DAY, days=4):
    marks = [(start + timedelta(days=n)).isoformat() for n in (0, 1, 2, days - 1, days)]
    names = ('fetch_start', 'fit_start', 'check_start', 'break_start', 'end')
    return ReplayPlan.model_validate({'version': 1, 'themes': list(themes) or [a_theme()], **dict(zip(names, marks))})


def article(title, desc='', url=None, lang='en'):
    return {'url': url or f'https://x.test/{title}/{desc}', 'title': title, 'desc': desc, 'lang': lang}


def packed(*articles):
    return gzip.compress(''.join((a if isinstance(a, str) else json.dumps(a)) + '\n' for a in articles).encode())


class Server:
    def __init__(self, files=None):
        self.files, self.asked, self._lock = dict(files or {}), Counter(), threading.Lock()
        self.timeouts = set()

    def get(self, _session, url, timeout=None, **_):
        self.timeouts.add(timeout)
        minute = re.fullmatch(r'https://data\.gdeltproject\.org/gdeltv3/gal/(\d{12})00\.gal\.json\.gz', url)[1]
        with self._lock:
            self.asked[minute] += 1
            answer = self.files.get(minute, 404)
            if isinstance(answer, list):
                answer = answer.pop(0) if len(answer) > 1 else answer[0]
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        return SimpleNamespace(status_code=200, content=answer) if isinstance(answer, bytes) else \
            SimpleNamespace(status_code=answer, content=b'')


class _Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.raw, self.counts = Path(tmp.name) / 'raw', Path(tmp.name) / 'counts'
        self.raw.mkdir()
        self.pauses = []
        patcher = patch.object(replay_articles, 'sleep', self.pauses.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def serve(self, files=None):
        server = Server(files)
        patcher = patch.object(requests.Session, 'get', lambda session, url, **kw: server.get(session, url, **kw))
        patcher.start()
        self.addCleanup(patcher.stop)
        return server


class MatchTest(_Case):
    def count(self, *articles, theme=None):
        path = self.raw / 'day.jsonl.gz'
        path.write_bytes(packed(*articles))
        return count_file(path, matcher_for(a_plan(theme or a_theme(keywords=('oil', 'GLP-1', 'trade war')))))

    def matches(self, title, desc=''):
        return self.count(article(title, desc)).counts['alpha'][0] == 1

    def test_words_and_phrases_match_whole_words_in_the_title_or_the_summary(self):
        for title, desc in (('Oil rises', ''), ('OIL!', ''), ('Markets', 'crude oil, again'), ('New GLP-1 pill', ''),
                            ("The trade-war's cost", ''), ('A Trade War', '')):
            with self.subTest(title=title, desc=desc):
                self.assertTrue(self.matches(title, desc))

    def test_parts_of_words_and_split_phrases_do_not_match(self):
        for title, desc in (('Soil and oils', ''), ('oilé', ''), ('oile\u0301', ''), ('oil\u0301', ''),
                            ('Trade and war', ''), ('GLP-12', ''), ('Free trade', 'War ends')):
            with self.subTest(title=title, desc=desc):
                self.assertFalse(self.matches(title, desc))

    def test_an_article_counts_once_however_often_it_matches_or_is_listed(self):
        got = self.count(article('Oil and trade war', url='u1'), article('Oil and trade war', url='u1'),
                         article('Oil', url='u2'))
        self.assertEqual((got.articles, got.counts['alpha'][0]), (2, 2))

    def test_only_english_articles_count(self):
        got = self.count(article('Oil', url='u1'), article('Oil', url='u2', lang='de'))
        self.assertEqual((got.articles, got.counts['alpha'][0]), (1, 1))

    def test_a_line_that_is_not_an_article_is_skipped_and_counted(self):
        got = self.count('{"url": ', '[]', '{"title": "Oil", "lang": "en"}', article('Oil'))
        self.assertEqual((got.articles, got.unreadable, got.counts['alpha'][0]), (1, 3, 1))

    def test_the_narrow_count_uses_the_terms_of_the_gdelt_query(self):
        got = self.count(article('AI'), article('Alpha rally'), theme=a_theme(keywords=('AI', 'alpha rally')))
        self.assertEqual(got.counts['alpha'][0], 1)


class DownloadTest(_Case):
    def files(self, keep=False):
        return ArticleFiles(self.raw, connections=4, keep=keep)

    def titles(self, path):
        with gzip.open(path, 'rt') as f:
            return [json.loads(line)['title'] for line in f]

    def test_a_passing_failure_is_asked_again(self):
        whole = packed(article('a' * 500))
        bad_stream = whole[:10] + b'\xff' * 20 + whole[30:]
        with self.assertRaises(zlib.error):
            gzip.decompress(bad_stream)
        for failure in (503, bad_stream, requests.ConnectionError('reset'), requests.Timeout('slow'), whole[:-20],
                        b'<html>', b'',
                        gzip.compress(b'<html>sorry</html>')):
            with self.subTest(failure=failure):
                server = self.serve({'202403010001': [failure, whole]})
                path = self.files().fetch(DAY)
                self.assertEqual(self.titles(path), ['a' * 500])
                self.assertEqual(server.asked['202403010001'], 2)
                path.unlink()

    def test_nothing_is_asked_after_a_refusal_while_an_earlier_file_is_still_coming(self):
        refused = threading.Event()

        class Downloader(replay_articles._Downloader):  # pylint: disable=protected-access
            def get(self, url):
                try:
                    return super().get(url)
                except Refused:
                    refused.set()
                    raise

        def answer_after_the_refusal():
            self.assertTrue(refused.wait(60))
            return 404
        server = self.serve({'202403010000': answer_after_the_refusal, '202403010001': 429})
        with patch.object(replay_articles, '_Downloader', Downloader), \
                self.assertRaisesRegex(Refused, '20240301000100.*429'):
            ArticleFiles(self.raw, connections=2, keep=False).fetch(DAY)
        self.assertEqual(sorted(server.asked), ['202403010000', '202403010001'])

    def test_a_refusal_counts_even_when_an_earlier_file_fails(self):
        for earlier, later in ((0, 1), (0, 5), (3, 1)):
            with self.subTest(failing=earlier, refused=later):
                self.serve({f'20240301000{earlier}': 500, f'20240301000{later}': 429})
                with self.assertRaisesRegex(Refused, f'20240301000{later}00.*429'):
                    ArticleFiles(self.raw, connections=2, keep=False).fetch(DAY)

    def test_a_day_file_that_was_cut_off_is_downloaded_again(self):
        first, second = packed(article('first')), packed(article('second'))
        server = self.serve({'202403010000': first, '202403010001': second})
        path = self.files().fetch(DAY)
        whole = path.read_bytes()
        for cut in (b'', whole[:len(first)], whole[:len(first) + len(second)], whole[:-1]):
            with self.subTest(length=len(cut)):
                path.write_bytes(cut)
                server.asked.clear()
                self.assertEqual(self.files().fetch(DAY).read_bytes(), whole)
                self.assertEqual(len(server.asked), 1440)


def half_written(path, text, **_):
    with path.open('w') as file:
        file.write(text[:len(text) // 2])
    raise OSError(errno.ENOSPC, 'No space left on device')


class DaysTest(_Case):
    PLAN = a_plan(a_theme(keywords=('oil',)), a_theme('beta', keywords=('gold',)))

    def run_days(self, plan=None, keep=False, workers=1):
        plan = plan or self.PLAN
        return count_days(plan, matcher_for(plan), ArticleFiles(self.raw, connections=4, keep=keep),
                          self.counts, workers=workers)

    def points(self, plan=None, wide=False):
        plan = plan or self.PLAN
        return article_points(plan, matcher_for(plan), self.counts, wide=wide)

    def test_each_day_gives_every_theme_a_point_over_the_english_articles(self):
        self.serve({'202403010001': packed(article('Oil'), article('Rain')), '202403020001': packed(article('Gold'))})
        self.assertEqual(self.run_days(), [])
        got = self.points()
        self.assertEqual([(p.ts, p.value, p.norm) for p in got.points['alpha']],
                         [(datetime(2024, 3, 1), 1, 2), (datetime(2024, 3, 2), 0, 1)])
        self.assertEqual([p.value for p in got.points['beta']], [0, 1])
        self.assertEqual(got.missing, [])

    def test_a_damaged_day_file_is_not_counted_and_the_next_run_downloads_it_again(self):
        self.serve({'202403010001': packed(article('Oil' * 50))})
        self.run_days(keep=True)
        path = self.raw / '20240301.jsonl.gz'
        whole = path.read_bytes()
        path.write_bytes(whole[:20] + bytes(20) + whole[40:])
        changed = a_plan(a_theme(keywords=('copper',)))
        self.assertEqual(self.run_days(changed, keep=True), [DAY])
        self.assertFalse(path.exists())
        self.assertEqual(self.run_days(changed, keep=True), [])
        self.assertEqual(path.read_bytes(), whole)

    def test_a_count_file_that_cannot_be_read_is_made_again(self):
        self.serve({'202403010001': packed(article('Oil'))})
        self.run_days()
        path = self.counts / '20240301.json'
        whole = path.read_text()
        for broken in ('', whole[:-9], '[]', '{}', whole.replace('articles', 'items')):
            with self.subTest(broken=broken):
                path.write_text(broken)
                self.assertEqual(self.run_days(), [])
                self.assertEqual(path.read_text(), whole)

    def test_a_count_that_was_not_written_to_its_end_is_no_count(self):
        self.serve()
        with patch.object(Path, 'write_text', half_written), self.assertRaises(OSError):
            self.run_days()
        self.assertFalse((self.counts / '20240301.json').exists())

    def test_a_count_made_by_older_rules_is_made_again(self):
        self.serve({'202403010001': packed(article('Oil'))})
        with patch.object(replay_articles, 'COUNTING_RULES', 'older'):
            self.run_days()
            self.assertEqual(self.points().points['alpha'][0].value, 1)
        with self.assertRaises(FileNotFoundError):
            self.points()

    def test_a_refusal_ends_the_run(self):
        server = self.serve({'202403020001': 429})
        with self.assertRaises(Refused):
            self.run_days()
        self.assertNotIn('20240304', {m[:8] for m in server.asked})
        self.assertEqual([p.name for p in self.counts.iterdir()], ['20240301.json'])


class CommandTest(_Case):
    def main(self, *extra, plan=None):
        themes = self.raw.parent / 'themes.json'
        themes.write_text((plan or a_plan(a_theme(keywords=('oil',)))).model_dump_json())
        self.out = self.raw.parent / 'points.json'
        with self.assertLogs(level='INFO') as logs:
            code = replay.main(['articles', '--themes', str(themes), '--raw', str(self.raw), '--counts',
                                str(self.counts), '--out', str(self.out), '--workers', '1', *extra])
        return code, '\n'.join(logs.output)

    def test_it_writes_no_points_while_a_day_is_missing(self):
        self.serve({'202403020001': 500})
        code, logs = self.main()
        self.assertEqual((code, self.out.exists()), (1, False))
        self.assertIn('2024-03-02', logs)

    def test_it_names_the_options_it_needs_and_refuses_zero_connections_or_workers(self):
        for options, words in ((['--raw', 'r', '--connections', '0'], ['--connections']),
                               (['--raw', 'r', '--workers', '0'], ['--workers']),
                               ([], ['--raw', '--counts', '--out'])):
            with self.subTest(options=options), redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit):
                replay.main(['articles', *options])
            for word in words:
                self.assertIn(word, err.getvalue().splitlines()[-1])

    def test_a_refusal_is_reported(self):
        self.serve({'202403010001': 429})
        code, logs = self.main()
        self.assertEqual((code, self.out.exists()), (replay.REFUSED_EXIT, False))
        self.assertNotIn(replay.REFUSED_EXIT, (0, 1, 2))
        self.assertIn('429', logs)

    def test_a_second_run_with_the_same_raw_directory_asks_nothing_until_the_first_ends(self):
        server = self.serve()
        with only_run(self.raw):
            code, logs = self.main()
            self.assertEqual((code, server.asked, self.counts.exists()), (1, {}, False))
            self.assertIn(f'another run is using {self.raw}', logs)
        self.assertEqual(self.main()[0], 0)

    def test_a_blocked_read_during_the_run_is_not_taken_for_another_run(self):
        self.serve()
        with patch.object(replay_articles, 'count_file', side_effect=BlockingIOError(errno.EAGAIN, 'try again')):
            code, logs = self.main()
        self.assertEqual(code, 1)
        self.assertNotIn('another run', logs)
        self.assertIn('try again', logs)

    def test_a_raw_directory_that_is_not_there_is_not_created(self):
        server = self.serve()
        self.raw.rmdir()
        code, logs = self.main()
        self.assertEqual((code, self.raw.exists(), server.asked), (1, False, {}))
        self.assertIn(str(self.raw), logs)

    def test_days_that_are_not_over_are_refused(self):
        server = self.serve()
        with patch.object(replay, 'utcnow', lambda: datetime(2024, 3, 5, 0, 59)):
            code, logs = self.main()
        self.assertEqual((code, server.asked), (1, {}))
        self.assertIn('2024-03-05', logs)
        with patch.object(replay, 'utcnow', lambda: datetime(2024, 3, 5, 1)):
            self.assertEqual(self.main()[0], 0)


if __name__ == '__main__':
    unittest.main()
