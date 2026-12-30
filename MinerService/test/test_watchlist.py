from unittest import TestCase, mock, skipUnless

import test_intel_api as intel_kit
from fastapi import FastAPI
from fastapi.testclient import TestClient
from minerservice.api.v1 import _database, watchlist
from mongoengine.connection import ConnectionFailure
from pymongo import MongoClient

LOCAL, UTC_TEXT = 'http://localhost:3080', r'^\d{4}-\d\d-\d\dT[\d:.]+\+00:00$'


def client_of(database=None) -> TestClient:
    app = FastAPI()
    app.include_router(watchlist.router)
    if database:
        app.dependency_overrides[watchlist.miner_db] = database
    return TestClient(app, base_url=LOCAL)


@skipUnless(intel_kit.available(), 'test MongoDB not running (see DataMiner/test/market_data/_mongo.py)')
class WatchlistTest(TestCase):
    def setUp(self):
        database = intel_kit.TestDatabase()
        self.db = database.__enter__()
        self.addCleanup(database.__exit__, None, None, None)
        self.client = client_of(lambda: self.db)

    def add(self, ticker: str) -> tuple[str, str]:
        answer = self.client.post('/watchlist', params={'ticker': ticker}).json()
        return answer['status'], answer['message']

    def remove(self, ticker: str) -> tuple[str, str]:
        answer = self.client.delete(f'/watchlist/{ticker}').json()
        return answer['status'], answer['message']

    def tickers(self) -> list[str]:
        return [item['ticker'] for item in client_of(lambda: self.db).get('/watchlist').json()['watchlist']]

    def test_the_list_is_kept_in_the_order_of_adding_whoever_asks(self):
        self.assertEqual(self.tickers(), [])
        self.assertEqual(self.add('nvda'), ('success', 'NVDA added to watchlist'))
        self.assertEqual(self.add('BRK.B'), ('success', 'BRK.B added to watchlist'))
        self.assertEqual(self.add('Aapl'), ('success', 'AAPL added to watchlist'))
        self.assertEqual(self.tickers(), ['NVDA', 'BRK.B', 'AAPL'])
        for item in self.client.get('/watchlist').json()['watchlist']:
            self.assertRegex(item['added_at'], UTC_TEXT)

    def test_the_time_of_adding_decides_the_order(self):
        self.db.watchlist.insert_many([{'_id': 'AAPL', 'added_at': '2026-12-30'},
                                       {'_id': 'NVDA', 'added_at': '2026-12-29'}])
        self.assertEqual(self.tickers(), ['NVDA', 'AAPL'])

    def test_a_ticker_is_listed_once_and_keeps_its_first_time(self):
        self.add('NVDA')
        before = self.client.get('/watchlist').json()
        self.assertEqual(self.add('nvda'), ('error', 'NVDA already in watchlist'))
        self.assertEqual(self.client.get('/watchlist').json(), before)

    def test_only_the_named_ticker_is_removed(self):
        for ticker in ('NVDA', 'AAPL'):
            self.add(ticker)
        self.assertEqual(self.remove('nvda'), ('success', 'NVDA removed from watchlist'))
        self.assertEqual(self.remove('NVDA'), ('error', 'NVDA not found in watchlist'))
        self.assertEqual(self.tickers(), ['AAPL'])

    def test_what_is_no_ticker_is_refused(self):
        for ticker in ('', ' ', 'A B', '$where', 'X' * 21, 'a\x00'):
            with self.subTest(ticker):
                self.assertEqual(self.client.post('/watchlist', params={'ticker': ticker}).status_code, 422)
        self.assertEqual(self.tickers(), [])


class DatabaseDownTest(TestCase):
    def statuses(self) -> set[int]:
        client = client_of()
        return {client.get('/watchlist').status_code, client.post('/watchlist?ticker=NVDA').status_code,
                client.delete('/watchlist/NVDA').status_code}

    def test_a_page_learns_that_the_database_does_not_answer(self):
        silent = MongoClient('127.0.0.1', 1, serverSelectionTimeoutMS=20)
        self.addCleanup(silent.close)
        with mock.patch.object(_database, 'make_db_connection'), \
                mock.patch.object(_database, 'get_db', return_value=silent.miner), \
                self.assertLogs(_database.log, 'ERROR') as logs:
            self.assertEqual(self.statuses(), {503})
        self.assertIn('127.0.0.1:1', logs.output[0])

    def test_a_page_learns_that_there_is_no_connection(self):
        with mock.patch.object(_database, 'make_db_connection', side_effect=ConnectionFailure('refused')), \
                self.assertLogs(_database.log, 'ERROR'):
            self.assertEqual(self.statuses(), {503})
