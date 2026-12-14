"""WP6.2 GDELT historical replay: theme file, GDELT fetch, daily replay, grading (synthetic data, no network)."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from intel.config import DEFAULTS
from intel.evaluate import replay
from intel.ingest.gdelt import GdeltRateLimited, VolumePoint, build_query


class FakeTimeline:
    """Answers ``timeline`` from a share function of the day; records every window asked."""

    def __init__(self, share=lambda day: 0.001, norm=100_000, fail_on=()):
        self.share, self.norm, self.fail_on = share, norm, set(fail_on)
        self.asked: list[tuple[str, datetime, datetime]] = []

    def timeline(self, query, start, end, resolution='day', *, deadline=None):
        self.asked.append((query, start, end))
        if query in self.fail_on:
            raise GdeltRateLimited('429')
        out, day = [], start
        while day < end:
            out.append(VolumePoint(day, round(self.share(day) * self.norm), self.norm))
            day += timedelta(days=1)
        return out


def plan_with(themes, **dates) -> replay.ReplayPlan:
    raw = {'version': 1, 'fetch_start': '2023-10-01', 'fit_start': '2024-01-01', 'check_start': '2024-02-01',
           'break_start': '2024-03-01',
           'end': '2024-04-01', 'themes': themes, **dates}
    return replay.ReplayPlan.model_validate(raw)


def a_theme(key='alpha', basket=('AAA', 'BBB', 'CCC', 'DDD', 'EEE'), keywords=('alpha rally',), polarity=1):
    return {'key': key, 'name_zh': '甲', 'name_en': 'Alpha', 'polarity': polarity,
            'keywords': list(keywords), 'basket': list(basket)}


class PlanFileTest(unittest.TestCase):
    def test_the_packaged_theme_file_validates(self):
        plan = replay.load_plan()
        self.assertEqual(len(plan.themes), 30)
        self.assertEqual(len({t.key for t in plan.themes}), 30)
        self.assertLess(plan.fetch_start, plan.fit_start)
        self.assertLess(plan.fit_start, plan.check_start)
        self.assertLess(plan.check_start, plan.break_start)
        self.assertLess(plan.break_start, plan.end)
        for theme in plan.themes:
            self.assertTrue(5 <= len(theme.basket) <= 15, theme.key)
            self.assertIn(theme.polarity, (1, -1))
            build_query(theme.keywords, DEFAULTS.gdelt_client)

    def test_a_basket_outside_five_to_fifteen_symbols_is_refused(self):
        with self.assertRaises(ValueError):
            plan_with([a_theme(basket=('AAA', 'BBB'))])
        with self.assertRaises(ValueError):
            plan_with([a_theme(basket=tuple(f'S{n}' for n in range(16)))])

    def test_repeated_keys_symbols_or_unordered_dates_are_refused(self):
        with self.assertRaises(ValueError):
            plan_with([a_theme(), a_theme()])
        with self.assertRaises(ValueError):
            plan_with([a_theme(basket=('AAA', 'AAA', 'BBB', 'CCC', 'DDD'))])
        with self.assertRaises(ValueError):
            plan_with([a_theme()], break_start='2023-12-01')
        for same in ({'fit_start': '2023-10-01'}, {'check_start': '2024-01-01'}, {'break_start': '2024-02-01'},
                     {'end': '2024-03-01'}):
            with self.subTest(same=same), self.assertRaises(ValueError):
                plan_with([a_theme()], **same)

    def test_keywords_without_a_usable_gdelt_term_are_refused(self):
        with self.assertRaises(ValueError):
            plan_with([a_theme(keywords=('AI', '算力'))])

    def test_theme_ids_are_stable_and_valid(self):
        plan = plan_with([a_theme(), a_theme(key='beta')])
        ids = [replay.theme_id(t.key) for t in plan.themes]
        self.assertEqual(ids, [replay.theme_id('alpha'), replay.theme_id('beta')])
        self.assertRegex(ids[0], r'^th_[0-9a-f]{12}$')
        self.assertNotEqual(ids[0], ids[1])

    def test_a_plan_loads_from_a_given_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'themes.json'
            path.write_text(json.dumps({'version': 2, 'fetch_start': '2023-10-01', 'fit_start': '2024-01-01',
                                        'check_start': '2024-02-01', 'break_start': '2024-03-01',
                                        'end': '2024-04-01',
                                        'themes': [a_theme()]}))
            self.assertEqual(replay.load_plan(path).version, 2)


class FetchTest(unittest.TestCase):
    def test_windows_cover_the_span_without_gaps_and_stay_within_the_limit(self):
        windows = replay.fetch_windows(date(2023, 10, 1), date(2026, 12, 12), 365)
        self.assertEqual(windows[0][0], datetime(2023, 10, 1))
        self.assertEqual(windows[-1][1], datetime(2026, 12, 12))
        for (_, end), (start, _) in zip(windows, windows[1:]):
            self.assertEqual(end, start)
        self.assertTrue(all(timedelta(0) < b - a <= timedelta(days=365) for a, b in windows))
        self.assertEqual(len(windows), 4)

    def test_points_of_every_window_oldest_first(self):
        plan = plan_with([a_theme()])
        fake = FakeTimeline()
        points = replay.fetch_points(fake, plan.themes[0], plan, DEFAULTS)
        self.assertEqual(points[0].ts, datetime(2023, 10, 1))
        self.assertEqual(points[-1].ts, datetime(2024, 3, 31))
        self.assertEqual(len(points), (date(2024, 4, 1) - date(2023, 10, 1)).days)
        self.assertEqual({q for q, _, _ in fake.asked}, {build_query(['alpha rally'], DEFAULTS.gdelt_client)})

    def test_a_rate_limited_theme_is_reported_and_the_others_are_fetched(self):
        plan = plan_with([a_theme(), a_theme(key='beta', keywords=('beta boom',))])
        fake = FakeTimeline(fail_on={build_query(['alpha rally'], DEFAULTS.gdelt_client)})
        got = replay.fetch_all(fake, plan, DEFAULTS)
        self.assertEqual(sorted(got.points), ['beta'])
        self.assertEqual(got.missing, ['alpha'])


class FetchCliTest(unittest.TestCase):
    def test_fetch_builds_a_client_on_the_given_cache_and_reports_missing_themes(self):
        fake = FakeTimeline(fail_on={build_query(['beta boom'], DEFAULTS.gdelt_client)})
        with tempfile.TemporaryDirectory() as tmp:
            themes = Path(tmp) / 'themes.json'
            themes.write_text(plan_with([a_theme(), a_theme(key='beta', keywords=('beta boom',))]).model_dump_json())
            with patch.object(replay, 'GdeltClient', return_value=fake) as client:
                code = replay.main(['fetch', '--themes', str(themes), '--cache', f'{tmp}/cache'])
        settings = client.call_args.args[0]
        self.assertEqual(settings.gdelt_client.cache_dir, f'{tmp}/cache')
        self.assertEqual(settings.gdelt.min_interval_s, DEFAULTS.gdelt.min_interval_s)
        self.assertEqual(code, 1)

    def test_a_slower_request_spacing_can_be_asked_but_not_a_faster_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            themes = Path(tmp) / 'themes.json'
            themes.write_text(plan_with([a_theme()]).model_dump_json())
            with patch.object(replay, 'GdeltClient', return_value=FakeTimeline()) as client:
                replay.main(['fetch', '--themes', str(themes), '--cache', tmp, '--min-interval', '90'])
            self.assertEqual(client.call_args.args[0].gdelt.min_interval_s, 90.0)
            with self.assertRaises(SystemExit):
                replay.main(['fetch', '--themes', str(themes), '--cache', tmp, '--min-interval', '10'])

    def test_the_default_spacing_is_accepted_and_every_required_argument_is_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            themes = Path(tmp) / 'themes.json'
            themes.write_text(plan_with([a_theme()]).model_dump_json())
            with patch.object(replay, 'GdeltClient', return_value=FakeTimeline()) as client:
                replay.main(['fetch', '--themes', str(themes), '--cache', tmp,
                             '--min-interval', str(DEFAULTS.gdelt.min_interval_s)])
            self.assertEqual(client.call_args.args[0].gdelt.min_interval_s, DEFAULTS.gdelt.min_interval_s)
        run = ['run', '--points', 'p.json', '--bars-uri', 'mongodb://h:1', '--bars-db', 'db', '--out', 'o']
        for argv in ([], ['fetch'], *([*run[:i], *run[i + 2:]] for i in range(1, len(run), 2))):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                replay.main(argv)
        self.assertEqual(replay._parser().description, replay.__doc__.split('\n')[0])

    def test_fetch_of_every_theme_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            themes = Path(tmp) / 'themes.json'
            themes.write_text(plan_with([a_theme()]).model_dump_json())
            with patch.object(replay, 'GdeltClient', return_value=FakeTimeline()):
                self.assertEqual(replay.main(['fetch', '--themes', str(themes), '--cache', tmp]), 0)


if __name__ == '__main__':
    unittest.main()
