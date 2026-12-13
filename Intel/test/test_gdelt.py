"""WP1.4 GDELT DOC 2.0 client: query builder, limiter, disk cache, fetch/retry/parse, chunking. No network."""
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from intel.config import DEFAULTS
from intel.ingest.gdelt import DiskCache, RateLimiter, build_query

CFG = DEFAULTS.gdelt_client


class ConfigTest(unittest.TestCase):
    def test_client_section_defaults(self):
        cfg = DEFAULTS.gdelt_client
        self.assertEqual(cfg.max_attempts, 4)
        self.assertEqual(DEFAULTS.gdelt.min_interval_s, 6.0)
        self.assertEqual(set(cfg.chunk_hours), {'day', 'hour', '15min'})
        self.assertTrue(cfg.base_url.startswith('https://api.gdeltproject.org/'))


class QueryTest(unittest.TestCase):
    def test_phrases_quoted_and_or_grouped(self):
        self.assertEqual(build_query(['nuclear power', 'uranium'], CFG),
                         '("nuclear power" OR uranium) sourcelang:english')

    def test_single_term_has_no_parentheses(self):
        self.assertEqual(build_query(['uranium'], CFG), 'uranium sourcelang:english')

    def test_short_single_word_dropped_but_short_word_in_phrase_kept(self):
        self.assertEqual(build_query(['AI', 'AI chips'], CFG), '"AI chips" sourcelang:english')

    def test_non_ascii_keywords_dropped(self):
        self.assertEqual(build_query(['核电', 'uranium'], CFG), 'uranium sourcelang:english')

    def test_syntax_characters_stripped(self):
        q = build_query(['"rare earths"', '(lithium)', '-cobalt', 'theme:TAX', 'S&P 500'], CFG)
        self.assertEqual(q, '("rare earths" OR lithium OR cobalt OR "theme TAX" OR "S&P 500") sourcelang:english')

    def test_case_insensitive_dedupe_keeps_first(self):
        self.assertEqual(build_query(['Uranium', 'uranium ', ' URANIUM'], CFG), 'Uranium sourcelang:english')

    def test_max_terms(self):
        cfg = CFG.model_copy(update={'max_terms': 2})
        self.assertEqual(build_query(['alpha', 'bravo', 'charlie'], cfg), '(alpha OR bravo) sourcelang:english')

    def test_max_query_chars(self):
        words = [f'keyword{i:03d}' for i in range(200)]
        q = build_query(words, CFG)
        self.assertLessEqual(len(q), CFG.max_query_chars)
        self.assertTrue(q.startswith('(keyword000 OR keyword001'))
        self.assertTrue(q.endswith(') sourcelang:english'))

    def test_nothing_usable_raises(self):
        for keywords in ([], ['AI', '核电', '""', '  ']):
            with self.assertRaises(ValueError):
                build_query(keywords, CFG)

    def test_without_english_filter(self):
        self.assertEqual(build_query(['uranium', 'nuclear'], CFG, english=False), '(uranium OR nuclear)')


class FakeClock:
    """Monotonic clock + sleep + utcnow that only move when slept or advanced."""

    def __init__(self, now=datetime(2026, 12, 13, 12, 0)):
        self.t = 1000.0
        self.now = now
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.advance(seconds)

    def advance(self, seconds: float) -> None:
        self.t += seconds
        self.now += timedelta(seconds=seconds)

    def utcnow(self) -> datetime:
        return self.now


class LimiterTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.limiter = RateLimiter(monotonic=self.clock.monotonic, sleep=self.clock.sleep)

    def test_first_request_does_not_wait(self):
        self.limiter.wait(6.0)
        self.assertEqual(self.clock.slept, [])

    def test_second_request_waits_the_remaining_interval(self):
        self.limiter.wait(6.0)
        self.clock.advance(2.0)
        self.limiter.wait(6.0)
        self.assertEqual(self.clock.slept, [4.0])

    def test_no_wait_after_interval_passed(self):
        self.limiter.wait(6.0)
        self.clock.advance(10.0)
        self.limiter.wait(6.0)
        self.assertEqual(self.clock.slept, [])

    def test_defer_pushes_next_request_out(self):
        self.limiter.wait(6.0)
        self.limiter.defer(30.0)
        self.limiter.wait(6.0)
        self.assertEqual(self.clock.slept, [30.0])

    def test_defer_never_shortens(self):
        self.limiter.wait(6.0)
        self.limiter.defer(1.0)
        self.limiter.wait(6.0)
        self.assertEqual(self.clock.slept, [6.0])

    def test_threads_share_spacing(self):
        limiter = RateLimiter()
        stamps: list[float] = []

        def call():
            limiter.wait(0.05)
            stamps.append(time.monotonic())

        threads = [threading.Thread(target=call) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        stamps.sort()
        self.assertGreaterEqual(stamps[1] - stamps[0], 0.045)
        self.assertGreaterEqual(stamps[2] - stamps[1], 0.045)


class CacheTest(unittest.TestCase):
    PARAMS = {'query': 'uranium sourcelang:english', 'mode': 'TimelineVolRaw',
              'startdatetime': '20261101000000', 'enddatetime': '20261101235959'}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock()
        self.cache = DiskCache(Path(self.tmp.name) / 'gdelt', now=self.clock.utcnow)

    def test_round_trip_creates_directory(self):
        self.assertIsNone(self.cache.get(self.PARAMS, None))
        self.cache.put(self.PARAMS, {'timeline': [1]})
        self.assertEqual(self.cache.get(self.PARAMS, None), {'timeline': [1]})

    def test_different_params_miss(self):
        self.cache.put(self.PARAMS, {'timeline': [1]})
        self.assertIsNone(self.cache.get({**self.PARAMS, 'enddatetime': '20261102235959'}, None))

    def test_key_ignores_param_order(self):
        self.cache.put(self.PARAMS, {'timeline': [1]})
        self.assertIsNotNone(self.cache.get(dict(reversed(list(self.PARAMS.items()))), None))

    def test_max_age_expires(self):
        self.cache.put(self.PARAMS, {'timeline': [1]})
        self.clock.advance(899)
        self.assertIsNotNone(self.cache.get(self.PARAMS, 900))
        self.clock.advance(2)
        self.assertIsNone(self.cache.get(self.PARAMS, 900))
        self.assertIsNotNone(self.cache.get(self.PARAMS, None))

    def test_corrupt_file_is_a_miss(self):
        self.cache.put(self.PARAMS, {'timeline': [1]})
        path = self.cache.path(self.PARAMS)
        path.write_text('{not json')
        self.assertIsNone(self.cache.get(self.PARAMS, None))
        self.cache.put(self.PARAMS, {'timeline': [2]})
        self.assertEqual(self.cache.get(self.PARAMS, None), {'timeline': [2]})

    def test_atomic_write_leaves_no_temp_file(self):
        self.cache.put(self.PARAMS, {'timeline': [1]})
        files = [p.name for p in Path(self.tmp.name).rglob('*') if p.is_file()]
        self.assertEqual(files, [self.cache.path(self.PARAMS).name])


if __name__ == '__main__':
    unittest.main()
