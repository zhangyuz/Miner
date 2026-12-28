import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import requests

from intel.ingest import gdelt
from intel.ingest.gdelt import GdeltClient, GdeltError, GdeltQueryError, GdeltRefused, VolumePoint, build_query

FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'wp1.4'
YEAR = (FIXTURES / 'nvidia_daily_2025-12-13_2026-12-13.json').read_text()
RATE_LIMITED = (FIXTURES / 'rate_limited_429.txt').read_text()
START, END = datetime(2025, 12, 13), datetime(2026, 12, 13)


class QueryTest(unittest.TestCase):
    def test_keywords_become_a_valid_query(self):
        for keywords, query in ((['nuclear power', 'uranium'], '("nuclear power" OR uranium)'),
                                (['Uranium', 'uranium ', ' URANIUM'], 'Uranium'),
                                (['AI', 'AI chips', '核电', 'gas'], '("AI chips" OR gas)'),
                                (['"rare earths"', '-cobalt', 'theme:TAX', 'S&P 500', 'GLP-1'],
                                 '("rare earths" OR cobalt OR "theme TAX" OR "S&P 500" OR "GLP-1")'),
                                (['AND', 'or', 'Not', 'rock and roll'], '"rock and roll"')):
            with self.subTest(keywords=keywords):
                self.assertEqual(build_query(keywords), f'{query} sourcelang:english')
        with self.assertRaises(ValueError):
            build_query(['AI', 'OR', '核电'])

    def test_a_query_stays_within_the_limits_of_gdelt(self):
        self.assertEqual(build_query([f'word{n}' for n in range(99)]).count(' OR '), gdelt.MAX_TERMS - 1)
        self.assertLessEqual(len(build_query([f'{n}' + 'x' * 60 for n in range(99)])), gdelt.MAX_QUERY_CHARS)


def reply(text='', status=200):
    return SimpleNamespace(status_code=status, text=text)


class FakeSession:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        answer = self.replies.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class ClientTest(unittest.TestCase):
    def ask(self, *replies, times=1):
        self.now, self.slept, self.session = 100.0, [], FakeSession(*replies)

        def sleep(seconds):
            self.slept.append(seconds)
            self.now += seconds
        client = GdeltClient(self.session, monotonic=lambda: self.now, sleep=sleep)
        return [client.daily('nvidia sourcelang:english', START, END) for _ in range(times)][-1]

    def test_a_year_of_days_in_one_request(self):
        points = self.ask(reply(YEAR))
        self.assertEqual((len(points), points[0]), (337, VolumePoint(START, 192, 135001)))
        [(url, call)] = self.session.calls
        self.assertEqual(url, gdelt.URL)
        self.assertEqual(call['params'], {'query': 'nvidia sourcelang:english', 'mode': 'TimelineVolRaw',
                                          'format': 'json', 'startdatetime': '20251213000000',
                                          'enddatetime': '20261212235959'})
        self.assertEqual(self.ask(reply('{}')), [])

    def test_requests_keep_their_distance(self):
        self.ask(reply('{}'), reply('{}'), times=2)
        self.assertEqual(self.slept, [gdelt.SECONDS_BETWEEN_REQUESTS])

    def test_a_passing_failure_is_retried(self):
        for answer in (reply('busy', 503), reply(RATE_LIMITED, 429), reply(RATE_LIMITED), reply(' \n'),
                       reply('<html>'), reply(YEAR[:5000]), requests.Timeout('slow')):
            with self.subTest(answer=answer):
                self.assertEqual(len(self.ask(answer, reply(YEAR))), 337)
                self.assertEqual(self.slept, [gdelt.SECONDS_BEFORE_RETRIES[0]])

    def test_what_a_lasting_failure_means(self):
        def every(step: timedelta) -> str:
            return json.dumps({'timeline': [{'data': [{'date': (START + n * step).strftime('%Y%m%dT%H%M%SZ'),
                                                       'value': 1, 'norm': 9} for n in range(4)]}]})
        for answers, error in (([reply('busy', 503)] * 4, GdeltError), ([reply(RATE_LIMITED, 429)] * 4, GdeltRefused),
                               ([reply('no', 403)], GdeltRefused), ([reply('bad', 400)], GdeltQueryError),
                               ([reply('Your keyword is too short, me@example.com')], GdeltQueryError),
                               ([reply('{"timeline": "x"}')], GdeltError),
                               ([reply(every(timedelta(weeks=1)))], GdeltQueryError),
                               ([reply(every(timedelta(hours=1)))], GdeltQueryError)):
            with self.subTest(answer=answers[0].text), self.assertRaises(GdeltError) as caught:
                self.ask(*answers)
            self.assertIs(type(caught.exception), error)
            self.assertNotIn('me@example.com', str(caught.exception))
            self.assertEqual(self.session.replies, [])


if __name__ == '__main__':
    unittest.main()
