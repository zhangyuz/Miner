"""Replay attention counted from GDELT's Article List: matching, download, resuming and the command (no network)."""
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

from intel.config import DEFAULTS
from intel.evaluate import replay, replay_articles
from intel.evaluate.replay_articles import (TIMEOUT_S, AlreadyRunning, ArticleFiles, DayIncomplete, Refused,
                                            article_points, count_days, count_file, matcher_for, only_run)
from intel.evaluate.replay_data import Fetched, ReplayPlan, read_points, write_points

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
    """Answers ``requests.Session.get``. ``files``: 'YYYYMMDDHHMM' → body, or a list of answers given in turn;
    an answer is bytes, a status code, an exception or a function giving one. Every other minute is a 404."""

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
        return count_file(path, matcher_for(a_plan(theme or a_theme(keywords=('oil', 'GLP-1', 'trade war'))), DEFAULTS))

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

    def test_an_article_listed_twice_belongs_to_the_themes_of_both_listings(self):
        theme = {**a_theme(keywords=('oil',)), 'dropped_keywords': ['crude']}
        got = self.count(article('Markets', url='u1'), article('Crude rises', url='u1'), article('Oil rises', url='u1'),
                         article('Oil', url='u1'), theme=theme)
        self.assertEqual((got.articles, got.counts['alpha']), (1, [1, 1]))

    def test_only_english_articles_count(self):
        got = self.count(article('Oil', url='u1'), article('Oil', url='u2', lang='de'))
        self.assertEqual((got.articles, got.counts['alpha'][0]), (1, 1))

    def test_a_line_that_is_not_an_article_is_skipped_and_counted(self):
        got = self.count('{"url": ', '[]', '{"title": "Oil", "lang": "en"}', article('Oil'))
        self.assertEqual((got.articles, got.unreadable, got.counts['alpha'][0]), (1, 3, 1))

    def test_an_article_without_a_title_or_summary_still_counts_as_an_article(self):
        got = self.count({'url': 'u1', 'lang': 'en', 'title': None}, {'url': 'u2', 'lang': 'en', 'desc': 'Oil'})
        self.assertEqual((got.articles, got.counts['alpha'][0]), (2, 1))

    def test_the_dropped_keywords_count_only_in_the_wide_count(self):
        theme = {**a_theme(keywords=('oil',)), 'dropped_keywords': ['crude', 'gas']}
        got = self.count(article('Oil'), article('Crude'), article('Crude oil'), article('Gold'), theme=theme)
        self.assertEqual(got.counts['alpha'], [2, 3])

    def test_the_wide_count_uses_the_keywords_gdelt_would_refuse(self):
        theme = {**a_theme(keywords=('oil', 'EV')), 'dropped_keywords': ['AI']}
        got = self.count(article('AI demand'), article('EV sales'), article('Oil'), theme=theme)
        self.assertEqual(got.counts['alpha'], [1, 3])

    def test_a_keyword_without_a_letter_or_digit_matches_nothing(self):
        theme = {**a_theme(keywords=('oil',)), 'dropped_keywords': ['!!!']}
        self.assertEqual(self.count(article('Rain'), article('Oil'), theme=theme).counts['alpha'], [1, 1])

    def test_the_narrow_count_uses_the_terms_of_the_gdelt_query(self):
        got = self.count(article('AI'), article('Alpha rally'), theme=a_theme(keywords=('AI', 'alpha rally')))
        self.assertEqual(got.counts['alpha'][0], 1)


class DownloadTest(_Case):
    def files(self, keep=False):
        return ArticleFiles(self.raw, connections=4, keep=keep)

    def titles(self, path):
        with gzip.open(path, 'rt') as f:
            return [json.loads(line)['title'] for line in f]

    def test_every_minute_is_asked_once_and_the_files_are_joined_in_order(self):
        server = self.serve({'202403012359': packed(article('last')), '202403010000': packed(article('first')),
                             '202403011201': packed(article('noon'))})
        path = self.files().fetch(DAY)
        self.assertEqual(self.titles(path), ['first', 'noon', 'last'])
        self.assertEqual((len(server.asked), set(server.asked.values())), (1440, {1}))
        self.assertEqual({m[:8] for m in server.asked}, {'20240301'})
        self.assertEqual(server.timeouts, {TIMEOUT_S})

    def test_a_passing_failure_is_asked_again(self):
        whole = packed(article('a' * 500))
        bad_stream = whole[:10] + b'\xff' * 20 + whole[30:]
        with self.assertRaises(zlib.error):
            gzip.decompress(bad_stream)
        for failure in (503, bad_stream, requests.ConnectionError('reset'), requests.Timeout('slow'), whole[:-20], b'<html>', b'',
                        gzip.compress(b'<html>sorry</html>')):
            with self.subTest(failure=failure):
                server = self.serve({'202403010001': [failure, whole]})
                path = self.files().fetch(DAY)
                self.assertEqual(self.titles(path), ['a' * 500])
                self.assertEqual(server.asked['202403010001'], 2)
                path.unlink()

    def test_a_lasting_failure_leaves_no_day_file(self):
        server = self.serve({'202403010001': 500})
        with self.assertRaises(DayIncomplete) as caught:
            self.files().fetch(DAY)
        self.assertIn('20240301000100', str(caught.exception))
        self.assertIn('500', str(caught.exception))
        self.assertEqual(server.asked['202403010001'], 4)
        self.assertEqual(self.pauses, [2, 10, 30])
        self.assertEqual(list(self.raw.iterdir()), [])

    def test_a_refusal_is_not_asked_again(self):
        for status in (401, 403, 429):
            with self.subTest(status=status):
                server = self.serve({'202403010001': status})
                with self.assertRaises(Refused):
                    self.files().fetch(DAY)
                self.assertEqual(server.asked['202403010001'], 1)
                self.assertLess(len(server.asked), 1440)

    def test_nothing_is_asked_after_a_refusal_while_an_earlier_file_is_still_coming(self):
        asked_on = threading.Event()

        def slow():
            asked_on.wait(0.3)
            return 404

        def next_file():
            asked_on.set()
            return 404
        server = self.serve({'202403010000': slow, '202403010001': 429, '202403010002': next_file})
        with self.assertRaisesRegex(Refused, '20240301000100.*429'):
            ArticleFiles(self.raw, connections=2, keep=False).fetch(DAY)
        self.assertEqual(sorted(server.asked), ['202403010000', '202403010001'])

    def test_a_refusal_counts_even_when_an_earlier_file_fails(self):
        for earlier, later in ((0, 1), (0, 5), (3, 1)):
            with self.subTest(failing=earlier, refused=later):
                self.serve({f'20240301000{earlier}': 500, f'20240301000{later}': 429})
                with self.assertRaisesRegex(Refused, f'20240301000{later}00.*429'):
                    ArticleFiles(self.raw, connections=2, keep=False).fetch(DAY)

    def test_no_more_than_four_files_a_connection_are_asked_ahead_of_the_one_being_written(self):
        server = self.serve()
        minutes = ArticleFiles(self.raw, connections=2, keep=False)._minutes(DAY)
        next(minutes)
        minutes.close()
        self.assertEqual(sorted(server.asked), [f'2024030100{n:02d}' for n in range(8)])

    def test_a_file_without_a_last_line_break_loses_no_article(self):
        self.serve({'202403010000': gzip.compress(json.dumps(article('first')).encode()),
                    '202403010001': gzip.compress(b''), '202403010002': packed(article('second'))})
        self.assertEqual(self.titles(self.files().fetch(DAY)), ['first', 'second'])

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

    def test_a_day_on_disk_is_not_downloaded_again_but_a_part_of_one_is(self):
        server = self.serve({'202403010001': packed(article('whole'))})
        (self.raw / '20240301.part').write_bytes(b'half')
        path = self.files().fetch(DAY)
        self.assertEqual(self.titles(path), ['whole'])
        self.assertEqual([p.name for p in self.raw.iterdir()], ['20240301.jsonl.gz'])
        server.asked.clear()
        self.assertEqual(self.files().fetch(DAY), path)
        self.assertEqual(server.asked, {})


def half_written(path, text, **_):
    with path.open('w') as file:
        file.write(text[:len(text) // 2])
    raise OSError(errno.ENOSPC, 'No space left on device')


class DaysTest(_Case):
    PLAN = a_plan(a_theme(keywords=('oil',)), a_theme('beta', keywords=('gold',)))

    def run_days(self, plan=None, keep=False, workers=1):
        plan = plan or self.PLAN
        return count_days(plan, matcher_for(plan, DEFAULTS), ArticleFiles(self.raw, connections=4, keep=keep),
                          self.counts, workers=workers)

    def points(self, plan=None, wide=False):
        plan = plan or self.PLAN
        return article_points(plan, matcher_for(plan, DEFAULTS), self.counts, wide=wide)

    def test_each_day_gives_every_theme_a_point_over_the_english_articles(self):
        self.serve({'202403010001': packed(article('Oil'), article('Rain')), '202403020001': packed(article('Gold'))})
        self.assertEqual(self.run_days(), [])
        got = self.points()
        self.assertEqual([(p.ts, p.value, p.norm) for p in got.points['alpha']],
                         [(datetime(2024, 3, 1), 1, 2), (datetime(2024, 3, 2), 0, 1)])
        self.assertEqual([p.value for p in got.points['beta']], [0, 1])
        self.assertEqual(got.missing, [])

    def test_a_second_run_sends_nothing_and_the_raw_files_are_gone(self):
        server = self.serve({'202403010001': packed(article('Oil'))})
        self.run_days()
        self.assertEqual(list(self.raw.iterdir()), [])
        server.asked.clear()
        self.assertEqual(self.run_days(), [])
        self.assertEqual(server.asked, {})

    def test_kept_files_are_counted_again_for_new_keywords_without_a_download(self):
        server = self.serve({'202403010001': packed(article('Oil'), article('Copper'), article('Copper pipe'))})
        self.run_days(keep=True)
        self.assertEqual(len(list(self.raw.iterdir())), 4)
        server.asked.clear()
        changed = a_plan(a_theme(keywords=('copper',)))
        with self.assertRaises(FileNotFoundError):
            self.points(changed)
        self.run_days(changed, keep=True)
        self.assertEqual(self.points(changed).points['alpha'][0].value, 2)
        self.assertEqual(server.asked, {})

    def test_downloads_wait_for_the_count_so_that_few_days_are_on_disk(self):
        on_disk, third_day = [], threading.Event()

        def first_minute():
            on_disk.append(len(list(self.raw.glob('*.gz'))))
            if len(on_disk) == 3:
                third_day.set()
            return 404

        def slow_count(*args):
            third_day.wait(0.3)
            return count_file(*args)
        self.serve({f'2024030{d}0000': first_minute for d in (1, 2, 3, 4)})
        with patch.object(replay_articles, 'count_file', slow_count):
            self.assertEqual(self.run_days(), [])
        self.assertLessEqual(max(on_disk), 1)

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

    def test_several_workers_count_every_day_and_a_damaged_one_is_left_out(self):
        self.serve({f'2024030{d}0001': packed(*(article(f'Oil {n}') for n in range(d))) for d in (1, 2, 3, 4)})
        self.assertEqual(self.run_days(keep=True, workers=2), [])
        self.assertEqual([p.value for p in self.points().points['alpha']], [1, 2, 3, 4])
        path = self.raw / '20240303.jsonl.gz'
        whole = path.read_bytes()
        path.write_bytes(whole[:20] + bytes(20) + whole[40:])
        changed = a_plan(a_theme(keywords=('copper',)))
        self.assertEqual(self.run_days(changed, keep=True, workers=2), [date(2024, 3, 3)])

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

    def test_the_order_of_the_themes_does_not_count_again(self):
        server = self.serve()
        self.run_days()
        server.asked.clear()
        self.run_days(self.PLAN.model_copy(update={'themes': self.PLAN.themes[::-1]}))
        self.assertEqual(server.asked, {})

    def test_the_wide_points_use_the_dropped_keywords_too(self):
        plan = a_plan({**a_theme(keywords=('oil',)), 'dropped_keywords': ['crude']})
        self.serve({'202403010001': packed(article('Oil'), article('Crude'))})
        self.run_days(plan)
        self.assertEqual([self.points(plan, wide=w).points['alpha'][0].value for w in (False, True)], [1, 2])

    def test_an_incomplete_day_is_reported_and_the_others_are_counted(self):
        server = self.serve({'202403020001': 500, '202403030001': packed(article('Oil'))})
        self.assertEqual(self.run_days(), [date(2024, 3, 2)])
        self.assertEqual(sorted(p.name for p in self.counts.iterdir()),
                         ['20240301.json', '20240303.json', '20240304.json'])
        server.files['202403020001'] = packed(article('Oil'))
        server.asked.clear()
        self.assertEqual(self.run_days(), [])
        self.assertEqual({m[:8] for m in server.asked}, {'20240302'})

    def test_a_refusal_ends_the_run(self):
        server = self.serve({'202403020001': 429})
        with self.assertRaises(Refused):
            self.run_days()
        self.assertNotIn('20240304', {m[:8] for m in server.asked})
        self.assertEqual([p.name for p in self.counts.iterdir()], ['20240301.json'])

    def test_five_incomplete_days_in_a_row_end_the_run(self):
        plan = a_plan(days=12)
        server = self.serve({f'202403{d:02d}0001': 500 for d in (1, 2, 3, 4, 6, 7, 8, 9, 10)})
        got = self.run_days(plan)
        self.assertEqual(got, [DAY + timedelta(days=n) for n in (0, 1, 2, 3, 5, 6, 7, 8, 9, 10, 11)])
        asked = {m[:8] for m in server.asked}
        self.assertIn('20240310', asked)
        self.assertNotIn('20240311', asked)


class CommandTest(_Case):
    def main(self, *extra, plan=None):
        themes = self.raw.parent / 'themes.json'
        themes.write_text((plan or a_plan(a_theme(keywords=('oil',)))).model_dump_json())
        self.out = self.raw.parent / 'points.json'
        with self.assertLogs(level='INFO') as logs:
            code = replay.main(['articles', '--themes', str(themes), '--raw', str(self.raw), '--counts',
                                str(self.counts), '--out', str(self.out), '--workers', '1', *extra])
        return code, '\n'.join(logs.output)

    def test_it_writes_the_points_once_every_day_is_counted(self):
        self.serve({'202403010001': packed(article('Oil'), article('Rain'))})
        self.assertEqual(self.main()[0], 0)
        self.assertEqual([(p.value, p.norm) for p in read_points(self.out).points['alpha']], [(1, 2)])
        self.assertEqual(list(self.raw.iterdir()), [])

    def test_keep_leaves_the_downloaded_days(self):
        self.serve()
        self.main('--keep')
        self.assertEqual(len(list(self.raw.iterdir())), 4)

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

    def test_a_full_or_unplugged_disk_is_reported_without_a_traceback(self):
        self.serve()
        with patch.object(replay_articles.os, 'replace', side_effect=OSError(errno.ENOSPC, 'No space left on device')):
            code, logs = self.main()
        self.assertEqual((code, self.out.exists()), (1, False))
        self.assertIn('No space left on device', logs)
        self.assertNotIn('Traceback', logs)

    def test_a_points_file_that_was_not_written_to_its_end_is_not_there(self):
        out = self.raw / 'points.json'
        with patch.object(Path, 'write_text', half_written), self.assertRaises(OSError):
            write_points(out, Fetched(missing=['alpha']))
        self.assertFalse(out.exists())
        write_points(out, Fetched(missing=['alpha'], source='articles'))
        self.assertEqual((read_points(out).missing, read_points(out).source), (['alpha'], 'articles'))
        out.write_text('{"points": {}, "missing": []}')
        self.assertEqual(read_points(out).source, 'api')

    def test_wide_points_from_two_workers_say_what_they_count(self):
        plan = a_plan(a_theme(keywords=('oil',)) | {'dropped_keywords': ['crude']})
        self.serve({'202403010001': packed(article('Oil'), article('Crude'), article('Rain'))})
        for options, value, source in (((), 1, 'articles'), (('--wide', '--workers', '2'), 2, 'articles-wide')):
            with self.subTest(options=options):
                self.assertEqual(self.main(*options, plan=plan)[0], 0)
                got = read_points(self.out)
                self.assertEqual((got.points['alpha'][0].value, got.source), (value, source))

    def test_a_second_run_with_the_same_raw_directory_asks_nothing_until_the_first_ends(self):
        server = self.serve()
        with only_run(self.raw):
            code, logs = self.main()
            self.assertEqual((code, server.asked, self.counts.exists()), (1, {}, False))
            self.assertIn(f'another run is using {self.raw}', logs)
        self.assertEqual(self.main()[0], 0)

    def test_other_runs_are_kept_out_until_the_last_day_is_counted(self):
        def while_another_run_tries(*args):
            with self.assertRaises(AlreadyRunning), only_run(self.raw):
                pass
            tried.append(args)
            return count_file(*args)
        tried = []
        self.serve()
        with patch.object(replay_articles, 'count_file', while_another_run_tries):
            self.assertEqual(self.main()[0], 0)
        self.assertEqual(len(tried), 4)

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
