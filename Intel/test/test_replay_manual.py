"""Replay themes saved by hand from a browser: the URLs to open and the import into the GDELT cache (no network)."""
import io
import json
import os
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.evaluate import replay
from intel.evaluate.replay_data import read_points
from intel.evaluate.replay_manual import import_manual, manual_settings, manual_urls
from intel.ingest.gdelt import build_query

from test_replay import a_theme, plan_with

PLAN = plan_with([a_theme(), a_theme('beta', keywords=('beta rally', 'gamma'))])
START, LAST = datetime(2023, 10, 1), datetime(2024, 3, 31)


def body(keywords=('alpha rally',), start=START, last=LAST, title=None, label='day', step=1):
    rows, day = [], start
    while day <= last:
        rows.append({'date': day.strftime('%Y%m%dT%H%M%SZ'), 'value': 3, 'norm': 1000})
        day += timedelta(days=step)
    title = build_query(keywords, DEFAULTS.gdelt_client) if title is None else title
    return {'query_details': {'title': title, 'date_resolution': label},
            'timeline': [{'series': 'Article Count', 'data': rows}]}


class _Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.saved, self.cache = Path(tmp.name) / 'manual', Path(tmp.name) / 'cache'
        self.saved.mkdir()
        no_network = patch('requests.sessions.Session.request', side_effect=AssertionError('network'))
        no_network.start()
        self.addCleanup(no_network.stop)

    def save(self, key, content):
        text = content if isinstance(content, str) else json.dumps(content)
        (self.saved / f'{key}.json').write_text(text, encoding='utf-8')

    def load(self, plan=PLAN):
        return import_manual(plan, self.saved, self.cache)


class ImportTest(_Case):
    def test_a_saved_theme_is_imported_and_the_others_stay_missing(self):
        self.save('alpha', body())
        got = self.load()
        self.assertEqual(got.fetched.missing, ['beta'])
        self.assertEqual(got.refused, {})
        points = got.fetched.points['alpha']
        self.assertEqual((points[0].ts, points[-1].ts, len(points)), (START, LAST, 183))
        self.assertEqual((points[0].value, points[0].norm), (3, 1000))

    def test_an_imported_theme_is_in_the_cache_the_downloader_reads(self):
        self.save('alpha', body())
        first = self.load()
        (self.saved / 'alpha.json').unlink()
        client = replay.GdeltClient(manual_settings(PLAN, self.cache), session=object())
        points = replay.fetch_points(client, PLAN.themes[0], PLAN, manual_settings(PLAN, self.cache))
        self.assertEqual(points, first.fetched.points['alpha'])

    def test_importing_twice_changes_nothing(self):
        self.save('alpha', body())
        first = self.load()
        files = {p: p.read_bytes() for p in self.cache.rglob('*.json')}
        self.assertEqual(self.load(), first)
        self.assertEqual({p: p.read_bytes() for p in self.cache.rglob('*.json')}, files)
        self.assertEqual(len(files), 1)

    def test_a_file_with_a_byte_order_mark_is_read(self):
        self.save('alpha', '\ufeff' + json.dumps(body()))
        self.assertIn('alpha', self.load().fetched.points)

    def refused(self, content, reason):
        self.save('alpha', content)
        self.save('beta', body(('beta rally', 'gamma')))
        got = self.load()
        self.assertRegex(got.refused['alpha'], reason)
        self.assertEqual(got.fetched.missing, ['alpha'])
        self.assertIn('beta', got.fetched.points)
        self.assertEqual(len(list(self.cache.rglob('*.json'))), 1)

    def test_gdelts_refusal_text_is_refused_without_quoting_its_contact_address(self):
        self.refused('Please limit requests to one every 5 seconds or contact someone@example.org',
                     "^GDELT's rate limit notice, not data")

    def test_a_web_page_or_a_broken_or_empty_file_is_refused(self):
        for content in ('<html></html>', '{"timeline": [', '', '[1, 2]'):
            with self.subTest(content=content):
                self.refused(content, 'not the JSON')

    def test_a_file_of_another_theme_is_refused(self):
        self.refused(body(('beta rally', 'gamma')), 'another query')

    def test_a_file_without_a_query_name_is_refused(self):
        self.refused({'timeline': body()['timeline']}, 'another query')

    def test_a_file_without_rows_is_refused(self):
        self.refused({**body(), 'timeline': []}, 'no days')
        self.refused(body(last=START - timedelta(days=1)), 'no days')

    def test_rows_of_an_unknown_shape_are_refused(self):
        self.refused({**body(), 'timeline': [{'data': [{'day': 1}]}]}, 'unexpected GDELT timeline shape')

    def test_a_file_that_misses_an_end_of_the_window_or_goes_past_it_is_refused(self):
        for start, last in ((START + timedelta(days=15), LAST), (START, LAST - timedelta(days=15)),
                            (START - timedelta(days=1), LAST), (START, LAST + timedelta(days=1))):
            with self.subTest(start=start, last=last):
                self.refused(body(start=start, last=last), 'covers')

    def test_a_few_days_missing_at_the_ends_are_gdelts_own_gaps(self):
        self.save('alpha', body(start=START + timedelta(days=14), last=LAST - timedelta(days=14)))
        self.assertIn('alpha', self.load().fetched.points)

    def test_weekly_rows_are_refused(self):
        self.refused(body(step=7), 'longer than a day')

    def test_a_file_that_belongs_to_no_theme_is_named(self):
        self.save('alhpa', body())
        self.assertRegex(self.load().refused['alhpa'], 'no such theme')

    def test_a_cached_theme_ignores_a_later_bad_file(self):
        self.save('alpha', body())
        first = self.load()
        self.save('alpha', 'Please limit requests')
        self.assertEqual(self.load(), first)


class UrlTest(_Case):
    def test_one_url_for_each_theme_that_is_not_cached(self):
        self.save('alpha', body())
        self.load()
        urls = manual_urls(PLAN, self.cache)
        self.assertEqual(list(urls), ['beta'])
        base, _, query = urls['beta'].partition('?')
        self.assertEqual(base, DEFAULTS.gdelt_client.base_url)
        self.assertEqual(dict(urllib.parse.parse_qsl(query)), {
            'query': '("beta rally" OR gamma) sourcelang:english', 'mode': 'TimelineVolRaw', 'format': 'json',
            'startdatetime': '20231001000000', 'enddatetime': '20240331235959'})

    def test_a_window_longer_than_the_replay_default_is_still_one_request(self):
        plan = plan_with([a_theme()], end='2026-12-12')
        self.assertIn('enddatetime=20261211235959', manual_urls(plan, self.cache)['alpha'])


class CliTest(_Case):
    def setUp(self):
        super().setUp()
        self.themes = self.saved.parent / 'themes.json'
        self.themes.write_text(PLAN.model_dump_json())
        self.out = self.saved.parent / 'points.json'

    def cli(self, command, *args):
        return replay.main([command, '--themes', str(self.themes), '--cache', str(self.cache), *args])

    def test_import_writes_the_points_the_replay_reads_and_reports_an_incomplete_set(self):
        self.save('alpha', body())
        args = ('--saved', str(self.saved), '--out', str(self.out))
        self.assertEqual(self.cli('import', *args), 1)
        self.assertEqual(read_points(self.out).missing, ['beta'])
        self.save('beta', body(('beta rally', 'gamma')))
        self.assertEqual(self.cli('import', *args), 0)
        self.assertEqual(sorted(read_points(self.out).points), ['alpha', 'beta'])

    def test_a_refused_file_is_logged_with_its_reason(self):
        self.save('alpha', '<html>')
        with self.assertLogs('intel.evaluate.replay', 'WARNING') as logs:
            self.assertEqual(self.cli('import', '--saved', str(self.saved), '--out', str(self.out)), 1)
        self.assertRegex('\n'.join(logs.output), r'alpha.*not the JSON')

    def test_an_unknown_file_alone_makes_the_import_fail(self):
        self.save('alpha', body())
        self.save('beta', body(('beta rally', 'gamma')))
        self.save('gamma', body())
        self.assertEqual(self.cli('import', '--saved', str(self.saved), '--out', str(self.out)), 1)

    def test_a_command_without_one_of_its_paths_is_a_usage_error(self):
        for command, options in {'urls': ('--cache', '--out'), 'import': ('--saved', '--cache', '--out'),
                                 'check-nodes': ('--nodes',)}.items():
            for missing in options:
                given = [word for name in options if name != missing for word in (name, str(self.cache))]
                with self.subTest(command=command, missing=missing), \
                        patch('sys.stderr', new_callable=io.StringIO) as err:
                    with self.assertRaises(SystemExit):
                        replay.main([command, *given])
                    self.assertIn(f'required: {missing}', err.getvalue())

    def test_urls_writes_one_line_per_missing_theme(self):
        self.assertEqual(self.cli('urls', '--out', str(self.out)), 0)
        lines = [line.split('\t') for line in self.out.read_text().splitlines()]
        self.assertEqual([key for key, _ in lines], ['alpha', 'beta'])
        self.assertTrue(all(url.startswith(DEFAULTS.gdelt_client.base_url) for _, url in lines))
        self.assertEqual(os.listdir(self.saved), [])


if __name__ == '__main__':
    unittest.main()
