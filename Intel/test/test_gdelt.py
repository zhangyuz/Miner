"""WP1.4 GDELT DOC 2.0 client: query builder, limiter, disk cache, fetch/retry/parse, chunking. No network."""
import json
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import requests

from intel.config import DEFAULTS
from intel.ingest.gdelt import (DiskCache, GdeltClient, GdeltDeadlineExceeded, GdeltError, GdeltQueryError,
                                GdeltRateLimited, RateLimiter, Resolution, VolumePoint, build_query, query_terms)

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'wp1.4'

CFG = DEFAULTS.gdelt_client


class ConfigTest(unittest.TestCase):
    def test_client_section_defaults(self):
        cfg = DEFAULTS.gdelt_client
        self.assertEqual(cfg.max_attempts, 4)
        self.assertEqual(DEFAULTS.gdelt.min_interval_s, 30.0)
        self.assertEqual(set(cfg.chunk_hours), {'day', 'hour', '15min'})
        self.assertTrue(cfg.base_url.startswith('https://api.gdeltproject.org/'))

    def test_chunk_hours_validated(self):
        from intel.config.defaults import GdeltClient as Cfg
        for bad in ({'day': 8760, 'hour': 168, '15min': 48},      # a week asks GDELT for days
                    {'day': 8760, 'hour': 144, '15min': 72},
                    {'day': 100, 'hour': 144, '15min': 48},       # daily chunks must be whole days
                    {'day': 8760, 'hour': 144}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                Cfg(chunk_hours=bad)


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

    def test_single_word_with_punctuation_quoted(self):
        self.assertEqual(build_query(['GLP-1', 'AT&T', 'uranium'], CFG),
                         '("GLP-1" OR "AT&T" OR uranium) sourcelang:english')

    def test_bare_boolean_words_dropped(self):
        self.assertEqual(build_query(['AND', 'or', 'Not', 'uranium', 'rock and roll'], CFG),
                         '(uranium OR "rock and roll") sourcelang:english')
        with self.assertRaises(ValueError):
            build_query(['OR', 'NOT'], CFG)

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

    def test_a_query_as_long_as_the_limit_keeps_its_last_term(self):
        whole = '(alpha OR bravo) sourcelang:english'
        for limit, query in ((len(whole), whole), (len(whole) - 1, 'alpha sourcelang:english')):
            with self.subTest(limit=limit):
                cfg = CFG.model_copy(update={'max_query_chars': limit})
                self.assertEqual(build_query(['alpha', 'bravo'], cfg), query)
                self.assertEqual(len(query_terms(['alpha', 'bravo'], cfg)), 2 if query == whole else 1)

    def test_the_shortest_word_allowed_is_kept(self):
        self.assertEqual(query_terms(['oil', 'AI'], CFG), ['oil'])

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

    def test_wait_refuses_beyond_max_wait_without_sleeping_or_reserving(self):
        self.limiter.wait(6.0)
        self.assertFalse(self.limiter.wait(6.0, max_wait_s=5.0))
        self.assertEqual(self.clock.slept, [])
        self.assertTrue(self.limiter.wait(6.0, max_wait_s=6.0))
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
        self.assertGreaterEqual(stamps[2] - stamps[0], 0.09)   # three starts span two intervals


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


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


class FakeResponse:
    def __init__(self, status_code: int = 200, text: str = ''):
        self.status_code = status_code
        self.text = text


class FakeSession:
    """Replays queued responses (or raises queued exceptions); records every request."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append({'url': url, 'params': dict(params), 'timeout': timeout, 'headers': headers})
        if not self.replies:
            raise AssertionError('unexpected extra GDELT request')
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply(dict(params)) if callable(reply) else reply


def ok(text: str) -> FakeResponse:
    return FakeResponse(200, text)


class ClientTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FakeClock(now=datetime(2026, 12, 13, 18, 0))
        self.limiter = RateLimiter(monotonic=self.clock.monotonic, sleep=self.clock.sleep)
        self.cache = DiskCache(self.tmp.name, now=self.clock.utcnow)

    def client(self, *replies) -> GdeltClient:
        self.session = FakeSession(*replies)
        return GdeltClient(DEFAULTS, session=self.session, limiter=self.limiter, cache=self.cache,
                           now=self.clock.utcnow)


YEAR = (datetime(2025, 12, 13), datetime(2026, 12, 13))


class FetchTest(ClientTestBase):
    def test_year_of_daily_points_naive_utc(self):
        points = self.client(ok(fixture('nvidia_daily_2025-12-13_2026-12-13.json'))).timeline(
            'nvidia sourcelang:english', *YEAR, Resolution.DAY)
        # 338 rows in the response; the row for 2026-12-13 lies outside [start, end)
        self.assertEqual(len(points), 337)
        self.assertEqual(points[0], VolumePoint(datetime(2025, 12, 13), 192, 135001))
        self.assertEqual(points[-1], VolumePoint(datetime(2026, 12, 12), 4, 1545))
        self.assertTrue(all(p.ts.tzinfo is None for p in points))
        self.assertEqual([p.ts for p in points], sorted(p.ts for p in points))

    def test_missing_buckets_stay_missing(self):
        points = self.client(ok(fixture('nvidia_daily_2025-12-13_2026-12-13.json'))).timeline(
            'nvidia sourcelang:english', *YEAR, Resolution.DAY)
        days = {p.ts for p in points}
        self.assertNotIn(datetime(2026, 7, 1), days)        # GDELT outage: no row at all
        self.assertIn(datetime(2026, 2, 28), days)          # a real zero-match day
        self.assertEqual(next(p for p in points if p.ts == datetime(2026, 2, 28)).value, 0)

    def test_request_parameters(self):
        self.client(ok(fixture('nvidia_daily_2025-12-13_2026-12-13.json'))).timeline(
            'nvidia sourcelang:english', *YEAR, Resolution.DAY)
        [call] = self.session.calls
        self.assertEqual(call['url'], DEFAULTS.gdelt_client.base_url)
        self.assertEqual(call['params'], {'query': 'nvidia sourcelang:english', 'mode': 'TimelineVolRaw',
                                          'format': 'json', 'startdatetime': '20251213000000',
                                          'enddatetime': '20261212235959'})
        self.assertEqual(call['timeout'], DEFAULTS.gdelt_client.timeout_s)
        self.assertEqual(call['headers'], {'User-Agent': DEFAULTS.gdelt_client.user_agent})

    def test_aware_datetimes_converted_to_utc(self):
        from datetime import timezone
        est = timezone(timedelta(hours=-5))
        self.client(ok(fixture('nvidia_daily_2025-12-13_2026-12-13.json'))).timeline(
            'nvidia', datetime(2025, 12, 12, 19, tzinfo=est), datetime(2026, 12, 12, 19, tzinfo=est))
        self.assertEqual(self.session.calls[0]['params']['startdatetime'], '20251213000000')

    def test_volume_raw_and_normalized(self):
        client = self.client(ok(fixture('nvidia_daily_2025-12-13_2026-12-13.json')))
        raw = client.timeline_volume('nvidia sourcelang:english', *YEAR, Resolution.DAY)
        self.assertEqual(raw[0], (datetime(2025, 12, 13), 192))
        share = client.timeline_volume('nvidia sourcelang:english', *YEAR, Resolution.DAY, normalized=True)
        self.assertAlmostEqual(share[0][1], 192 / 135001)
        self.assertEqual(len(self.session.calls), 1)         # second call served from cache

    def test_no_match_is_empty(self):
        for body in ('{}', '{"query_details": {"title": "x", "date_resolution": "day"}, "timeline": []}',
                     '{"timeline": [{"series": "Article Count", "data": []}]}'):
            with self.subTest(body=body):
                self.assertEqual(self.client(ok(body)).timeline('xqzvbnmplkw', *YEAR), [])

    def test_too_short_keyword_is_a_query_error_without_retry(self):
        client = self.client(ok(fixture('keyword_too_short.txt')))
        with self.assertRaises(GdeltQueryError) as ctx:
            client.timeline('AI', *YEAR)
        self.assertIn('too short', str(ctx.exception))
        self.assertEqual(len(self.session.calls), 1)

    def test_other_4xx_is_a_query_error(self):
        with self.assertRaises(GdeltQueryError):
            self.client(FakeResponse(400, 'bad request')).timeline('nvidia', *YEAR)

    def test_429_retried_with_backoff_then_succeeds(self):
        client = self.client(FakeResponse(429, fixture('rate_limited_429.txt')),
                             ok(fixture('nvidia_daily_2025-12-13_2026-12-13.json')))
        with self.assertLogs('intel.ingest.gdelt', 'WARNING') as logs:
            points = client.timeline('nvidia sourcelang:english', *YEAR)
        self.assertEqual(len(points), 337)
        self.assertEqual(self.clock.slept, [DEFAULTS.gdelt_client.backoff_base_s])
        self.assertNotIn('redacted', ''.join(logs.output))   # body (with its contact address) never logged

    def test_rate_limit_text_in_200_is_retried(self):
        client = self.client(ok(fixture('rate_limited_429.txt')),
                             ok(fixture('nvidia_daily_2025-12-13_2026-12-13.json')))
        self.assertEqual(len(client.timeline('nvidia', *YEAR)), 337)

    def test_query_text_mentioning_rate_limits_is_not_a_429(self):
        body = json.loads(fixture('nvidia_daily_2025-12-13_2026-12-13.json'))
        body['query_details']['title'] = '"please limit requests"'
        client = self.client(ok(json.dumps(body)))
        self.assertEqual(len(client.timeline('"please limit requests"', *YEAR)), 337)

    def test_transient_failures_retried(self):
        truncated = fixture('nvidia_daily_2025-12-13_2026-12-13.json')[:5000]
        transient = [ok(truncated), FakeResponse(503, 'Service Unavailable'), ok(''), ok('   \n'),
                     ok('<html><body>Internal error</body></html>'), requests.Timeout('slow'),
                     requests.ConnectionError('reset')]
        for i, reply in enumerate(transient):
            with self.subTest(reply=reply):
                client = self.client(reply, ok(fixture('nvidia_daily_2025-12-13_2026-12-13.json')))
                self.assertEqual(len(client.timeline(f'nvidia{i}', *YEAR)), 337)
                self.assertEqual(len(self.session.calls), 2)

    def test_gives_up_after_max_attempts_with_growing_backoff(self):
        client = self.client(*[FakeResponse(503, 'down')] * 4)
        with self.assertRaises(GdeltError) as ctx:
            client.timeline('nvidia', *YEAR)
        self.assertNotIsInstance(ctx.exception, GdeltQueryError)
        self.assertEqual(len(self.session.calls), DEFAULTS.gdelt_client.max_attempts)
        self.assertEqual(self.clock.slept, [30.0, 60.0, 120.0])

    def test_rate_limited_after_retries_is_distinct(self):
        client = self.client(*[FakeResponse(429, fixture('rate_limited_429.txt'))] * 4)
        with self.assertRaises(GdeltRateLimited):
            client.timeline('nvidia', *YEAR)
        client = self.client(FakeResponse(503, 'down'), FakeResponse(503, 'down'), FakeResponse(503, 'down'),
                             ok(fixture('rate_limited_429.txt')))
        with self.assertRaises(GdeltRateLimited):
            client.timeline('nvidia2', *YEAR)
        client = self.client(*[FakeResponse(503, 'down')] * 4)
        with self.assertRaises(GdeltError) as ctx:
            client.timeline('nvidia3', *YEAR)
        self.assertNotIsInstance(ctx.exception, GdeltRateLimited)

    def test_past_deadline_no_request_no_sleep(self):
        client = self.client()
        with self.assertRaises(GdeltDeadlineExceeded):
            client.timeline('nvidia', *YEAR, deadline=self.clock.now)
        with self.assertRaises(GdeltDeadlineExceeded):
            client.timeline_volume('nvidia', *YEAR, deadline=self.clock.now - timedelta(seconds=1))
        self.assertEqual((self.session.calls, self.clock.slept), ([], []))

    def test_deadline_stops_backoff_instead_of_sleeping(self):
        client = self.client(FakeResponse(429, 'x'))
        with self.assertRaises(GdeltDeadlineExceeded):
            client.timeline('nvidia', *YEAR, deadline=self.clock.now + timedelta(seconds=10))  # backoff 30 s
        self.assertEqual(len(self.session.calls), 1)
        self.assertEqual(self.clock.slept, [])

    def test_deadline_allows_waits_that_fit(self):
        client = self.client(FakeResponse(429, 'x'), ok(fixture('nvidia_daily_2025-12-13_2026-12-13.json')))
        points = client.timeline('nvidia', *YEAR, deadline=self.clock.now + timedelta(minutes=5))
        self.assertEqual(len(points), 337)
        self.assertEqual(self.clock.slept, [30.0])

    def test_cache_hit_served_past_deadline(self):
        client = self.client(ok(fixture('nvidia_daily_2025-12-13_2026-12-13.json')))
        client.timeline('nvidia', *YEAR)
        self.clock.advance(60)
        self.assertEqual(len(client.timeline('nvidia', *YEAR, deadline=self.clock.now)), 337)

    def test_backoff_capped(self):
        settings = DEFAULTS.model_copy(update={'gdelt_client': DEFAULTS.gdelt_client.model_copy(
            update={'max_attempts': 6})})
        self.session = FakeSession(*[FakeResponse(503, 'down')] * 6)
        client = GdeltClient(settings, session=self.session, limiter=self.limiter, cache=self.cache,
                             now=self.clock.utcnow)
        with self.assertRaises(GdeltError):
            client.timeline('nvidia', *YEAR)
        self.assertEqual(self.clock.slept, [30.0, 60.0, 120.0, 240.0, 240.0])

    def test_requests_spaced_by_min_interval(self):
        client = self.client(ok('{}'), ok('{}'))
        client.timeline('alpha', *YEAR)
        client.timeline('bravo', *YEAR)
        self.assertEqual(self.clock.slept, [DEFAULTS.gdelt.min_interval_s])

    def test_malformed_json_shape_is_an_error_and_not_cached(self):
        for body in ('[]', '{"timeline": [{"series": "Article Count", "data": [{"date": "bad", "value": 1}]}]}',
                     '{"timeline": "x"}'):
            with self.subTest(body=body):
                client = self.client(ok(body))
                with self.assertRaises(GdeltError):
                    client.timeline('nvidia', *YEAR)
                self.assertEqual(list(Path(self.tmp.name).rglob('*.json')), [])

    def test_errors_not_cached(self):
        client = self.client(ok(fixture('keyword_too_short.txt')), ok(fixture('keyword_too_short.txt')))
        for _ in range(2):
            with self.assertRaises(GdeltQueryError):
                client.timeline('AI', *YEAR)
        self.assertEqual(len(self.session.calls), 2)


def synthetic(params: dict, label: str | None = 'hour', step=timedelta(hours=1)) -> FakeResponse:
    """A TimelineVolRaw body with one row per ``step`` over the requested (inclusive) window."""
    ts = datetime.strptime(params['startdatetime'], '%Y%m%d%H%M%S')
    end = datetime.strptime(params['enddatetime'], '%Y%m%d%H%M%S')
    rows = []
    while ts <= end:
        rows.append({'date': ts.strftime('%Y%m%dT%H%M%SZ'), 'value': ts.hour, 'norm': 100})
        ts += step
    details = {'title': params['query']} | ({'date_resolution': label} if label else {})
    return ok(json.dumps({'query_details': details, 'timeline': [{'series': 'Article Count', 'data': rows}]}))


class ChunkTest(ClientTestBase):
    def test_hourly_month_in_grid_aligned_chunks(self):
        client = self.client(*[synthetic] * 6)
        points = client.timeline('uranium', datetime(2026, 11, 1), datetime(2026, 12, 1), Resolution.HOUR)
        self.assertEqual([p.ts for p in points],
                         [datetime(2026, 11, 1) + timedelta(hours=h) for h in range(720)])
        chunk = timedelta(hours=DEFAULTS.gdelt_client.chunk_hours['hour'])
        starts = [datetime.strptime(c['params']['startdatetime'], '%Y%m%d%H%M%S') for c in self.session.calls]
        ends = [datetime.strptime(c['params']['enddatetime'], '%Y%m%d%H%M%S') for c in self.session.calls]
        self.assertTrue(all((ts - datetime.min) % chunk == timedelta(0) for ts in starts))   # fixed grid
        self.assertLessEqual(starts[0], datetime(2026, 11, 1))
        self.assertEqual([e + timedelta(seconds=1) for e in ends[:-1]], starts[1:])        # chunks abut
        self.assertEqual(ends[-1], datetime(2026, 11, 30, 23, 59, 59))
        self.assertLessEqual(len(self.session.calls), 6)

    def test_sliding_hourly_window_refetches_only_the_recent_chunk(self):
        client = self.client(*[synthetic] * 4)
        chunk = timedelta(hours=DEFAULTS.gdelt_client.chunk_hours['hour'])
        self.clock.now = datetime.min + (self.clock.now - datetime.min) // chunk * chunk + timedelta(days=3)
        now = self.clock.now
        client.timeline('uranium', now - timedelta(days=7), now, Resolution.HOUR)
        first = len(self.session.calls)
        self.clock.advance(3600)
        later = now + timedelta(hours=1)          # the clock also moved by the limiter's sleeps
        points = client.timeline('uranium', later - timedelta(days=7), later, Resolution.HOUR)
        self.assertEqual(len(self.session.calls) - first, 1)
        self.assertEqual(len(points), 7 * 24)
        self.assertEqual(points[0].ts, later - timedelta(days=7))

    def test_daily_chunks_start_at_the_window(self):
        client = self.client(ok('{}'))
        client.timeline('uranium', datetime(2026, 3, 5), datetime(2026, 12, 1), Resolution.DAY)
        self.assertEqual(self.session.calls[0]['params']['startdatetime'], '20260305000000')

    def test_window_aligned_to_buckets(self):
        client = self.client(synthetic)
        points = client.timeline('uranium', datetime(2026, 11, 1, 10, 30), datetime(2026, 11, 1, 12, 15),
                                 Resolution.HOUR)
        self.assertEqual([p.ts.hour for p in points], [10, 11, 12])
        self.assertEqual(self.session.calls[-1]['params']['enddatetime'], '20261101125959')

    def test_real_hourly_response(self):
        body = fixture('nvidia_hourly_2026-11-01_2026-11-07.json')
        client = self.client(ok(body), ok(body))
        with self.assertNoLogs('intel.ingest.gdelt', 'WARNING'):      # 'hour' is a known label
            points = client.timeline('nvidia sourcelang:english', datetime(2026, 11, 1), datetime(2026, 11, 7),
                                     Resolution.HOUR)
        self.assertEqual(len(points), 20)                 # GDELT is sparse: 20 of 144 hours have data
        self.assertEqual(points[0], VolumePoint(datetime(2026, 11, 3, 2), 3, 1652))
        self.assertEqual(sum(p.value for p in points), 319)

    def test_finer_rows_summed_to_requested_resolution(self):
        client = self.client(ok(fixture('nvidia_15m_2026-12-09_2026-12-11.json')))
        points = client.timeline('nvidia sourcelang:english', datetime(2026, 12, 9), datetime(2026, 12, 11),
                                 Resolution.DAY)
        self.assertEqual(points, [VolumePoint(datetime(2026, 12, 9), 7 + 2 + 41, 2771 + 669 + 3052),
                                  VolumePoint(datetime(2026, 12, 10), 40, 4979)])

    def test_coarser_response_fails_loudly(self):
        client = self.client(lambda params: synthetic(params, 'day', timedelta(days=1)))
        with self.assertRaises(GdeltError):
            client.timeline('uranium', datetime(2026, 11, 1), datetime(2026, 11, 3), Resolution.HOUR)
        self.assertEqual(list(Path(self.tmp.name).rglob('*.json')), [])

    def test_unknown_label_inferred_from_timestamps(self):
        client = self.client(lambda params: synthetic(params, '60 minutes'))
        with self.assertLogs('intel.ingest.gdelt', 'WARNING'):
            points = client.timeline('uranium', datetime(2026, 11, 1), datetime(2026, 11, 2), Resolution.HOUR)
        self.assertEqual(len(points), 24)

    def test_unknown_label_on_midnight_rows_is_not_trusted_as_hourly(self):
        client = self.client(lambda params: synthetic(params, None, timedelta(days=1)))
        with self.assertRaises(GdeltError):
            client.timeline('uranium', datetime(2026, 11, 1), datetime(2026, 11, 3), Resolution.HOUR)

    def test_window_limits(self):
        client = self.client()
        with self.assertRaises(ValueError):
            client.timeline('uranium', datetime(2025, 1, 1), datetime(2026, 2, 1))
        with self.assertRaises(ValueError):
            client.timeline('uranium', datetime(2026, 2, 1), datetime(2026, 2, 1))
        with self.assertRaises(ValueError):
            client.timeline('uranium', datetime(2026, 2, 1), datetime(2026, 2, 2), 'minute')
        self.assertEqual(self.session.calls, [])

    def test_settled_window_cached_forever(self):
        client = self.client(synthetic)
        window = (datetime(2026, 12, 10), datetime(2026, 12, 11))
        first = client.timeline('uranium', *window, Resolution.HOUR)
        self.clock.advance(30 * 86400)
        self.assertEqual(client.timeline('uranium', *window, Resolution.HOUR), first)
        self.assertEqual(len(self.session.calls), 1)

    def test_chunk_fetched_before_it_settled_is_refetched_later(self):
        def partial(params):          # GDELT had ingested only the first hour when we asked
            body = json.loads(synthetic(params).text)
            body['timeline'][0]['data'] = [r for r in body['timeline'][0]['data']
                                           if r['date'] == '20261209T000000Z']
            return ok(json.dumps(body))

        self.clock.now = datetime(2026, 12, 10, 1, 0)
        client = self.client(partial, synthetic)
        window = (datetime(2026, 12, 9), datetime(2026, 12, 10))
        self.assertEqual(len(client.timeline('uranium', *window, Resolution.HOUR)), 1)
        self.clock.advance(2 * 86400)
        self.assertEqual(len(client.timeline('uranium', *window, Resolution.HOUR)), 24)
        self.assertEqual(len(self.session.calls), 2)
        self.clock.advance(30 * 86400)               # fetched after it settled: final, never refetched
        self.assertEqual(len(client.timeline('uranium', *window, Resolution.HOUR)), 24)
        self.assertEqual(len(self.session.calls), 2)

    def test_recent_window_reused_only_for_ttl(self):
        client = self.client(synthetic, synthetic)
        window = (datetime(2026, 12, 13, 12), datetime(2026, 12, 13, 18))     # ends "now"
        client.timeline('uranium', *window, Resolution.HOUR)
        self.clock.advance(DEFAULTS.gdelt_client.recent_ttl_s - 1)
        client.timeline('uranium', *window, Resolution.HOUR)
        self.assertEqual(len(self.session.calls), 1)
        self.clock.advance(2)
        client.timeline('uranium', *window, Resolution.HOUR)
        self.assertEqual(len(self.session.calls), 2)

    def test_default_cache_dir_from_settings(self):
        settings = DEFAULTS.model_copy(update={'gdelt_client': DEFAULTS.gdelt_client.model_copy(
            update={'cache_dir': str(Path(self.tmp.name) / 'from-settings')})})
        client = GdeltClient(settings, session=FakeSession(ok('{}')), limiter=self.limiter,
                             now=self.clock.utcnow)
        client.timeline('uranium', datetime(2025, 11, 1), datetime(2026, 11, 1))     # settled: on disk
        self.assertEqual(len(list((Path(self.tmp.name) / 'from-settings').rglob('*.json'))), 1)

    def test_cache_key_includes_base_url_and_schema(self):
        from unittest import mock

        import intel.ingest.gdelt as gdelt
        window = (datetime(2025, 11, 1), datetime(2026, 11, 1))                 # settled: on disk
        self.client(ok('{}')).timeline('uranium', *window)
        other = DEFAULTS.model_copy(update={'gdelt_client': DEFAULTS.gdelt_client.model_copy(
            update={'base_url': 'https://mirror.example.org/api/v2/doc/doc'})})
        session = FakeSession(ok('{}'))
        GdeltClient(other, session=session, limiter=self.limiter, cache=self.cache,
                    now=self.clock.utcnow).timeline('uranium', *window)
        self.assertEqual(len(session.calls), 1)
        with mock.patch.object(gdelt, 'CACHE_SCHEMA', gdelt.CACHE_SCHEMA + 1):
            client = self.client(ok('{}'))
            client.timeline('uranium', *window)
        self.assertEqual(len(self.session.calls), 1)
        self.assertEqual(self.session.calls[0]['params']['query'], 'uranium')    # GDELT sees bare params

    def test_non_final_chunk_kept_in_memory_only(self):
        client = self.client(synthetic, synthetic)
        window = (datetime(2026, 12, 13, 12), datetime(2026, 12, 13, 18))
        client.timeline('uranium', *window, Resolution.HOUR)
        self.assertEqual(list(Path(self.tmp.name).rglob('*.json')), [])
        client.timeline('uranium', *window, Resolution.HOUR)                  # served from memory
        self.assertEqual(len(self.session.calls), 1)
        self.clock.advance(DEFAULTS.gdelt_client.recent_ttl_s + 1)
        client.timeline('uranium', *window, Resolution.HOUR)
        self.assertEqual(len(self.session.calls), 2)
        self.assertEqual(list(Path(self.tmp.name).rglob('*.json')), [])


if __name__ == '__main__':
    unittest.main()
