"""The X list query id: X's current one from the public table, the one in use, and the weekly check.

No network: the table download and twscrape's transport are faked. Ids are synthetic.
"""
import asyncio
import json
import os
import tempfile
import unittest
from contextlib import aclosing
from datetime import datetime, timedelta
from unittest import mock

from twscrape import API

from intel import store
from intel.config import DEFAULTS
from intel.contracts import Alert, AlertKind, AlertUpdate, StageState, alert_id
from intel.health import check_x_query
from intel.ingest import x_query
from intel.ingest.x_query import (OPERATION, PINNED, QueryTableError, check_due, list_pages, published_query_id,
                                  query_id_in_use, record_check, remember_query_id)

import _x_graphql as gql
from _intel_testdb import IntelDbTestCase

NEW_ID = 'NewSynthQueryId_0123ab'
NOW = datetime(2026, 12, 21, 15, 0)


def table(*entries) -> bytes:
    return json.dumps([{'n': str(n), 'exports': e} for n, e in enumerate(entries)]).encode()


def op(name=OPERATION, query_id=NEW_ID):
    return {'queryId': query_id, 'operationName': name, 'operationType': 'query'}


def serving(body: bytes):
    calls = []

    def fetch(url, cfg):
        calls.append(url)
        return body
    fetch.calls = calls
    return fetch


class PublishedTest(unittest.TestCase):
    def published(self, body):
        return published_query_id(DEFAULTS, serving(body))

    def test_the_list_operation_of_the_table_is_read(self):
        fetch = serving(table(op('ListMembers', 'OtherSynthQueryId_99'), op()))
        self.assertEqual(published_query_id(DEFAULTS, fetch), NEW_ID)
        self.assertEqual(fetch.calls, [DEFAULTS.x.query_table_url])

    def test_a_table_without_the_list_operation_is_an_error(self):
        with self.assertRaisesRegex(QueryTableError, OPERATION):
            self.published(table(op('ListMembers')))

    def test_two_different_ids_for_the_operation_are_an_error(self):
        with self.assertRaisesRegex(QueryTableError, 'ambiguous'):
            self.published(table(op(), op(query_id='SecondSynthQueryId_77')))

    def test_an_id_that_is_not_one_is_refused(self):
        for bad in ('short', 'has/slash/inside_long', 'x' * 41, 12345678901234567, [], {'a': 1}, None):
            with self.subTest(bad=bad), self.assertRaisesRegex(QueryTableError, 'not a query id'):
                self.published(table(op(query_id=bad)))

    def test_a_body_that_is_not_the_table_is_an_error(self):
        for body in (b'<html>rate limited</html>', b'{"exports": 1}', b'[1, "two"]'):
            with self.subTest(body=body), self.assertRaises(QueryTableError):
                self.published(body)

    def test_a_failed_download_is_an_error_naming_it(self):
        def fetch(url, cfg):
            raise TimeoutError('response not complete within 60 s')
        with self.assertRaisesRegex(QueryTableError, 'TimeoutError: response not complete'):
            published_query_id(DEFAULTS, fetch)


class InUseTest(IntelDbTestCase):
    def test_twscrape_pin_without_a_remembered_id(self):
        self.assertEqual(query_id_in_use(self.db), PINNED)

    def test_a_remembered_id_is_used(self):
        remember_query_id(self.db, NEW_ID, NOW)
        self.assertEqual(query_id_in_use(self.db), NEW_ID)

    def test_an_id_remembered_under_an_older_twscrape_gives_way_to_the_new_pin(self):
        store.upsert(self.db, StageState(name=x_query.STATE_NAME, data={
            'pinned': 'OlderTwscrapePin_000', 'query_id': NEW_ID, 'found_at': NOW.isoformat()}))
        self.assertEqual(query_id_in_use(self.db), PINNED)


class _Response:
    def __init__(self, page):
        self.page = page

    def json(self):
        return self.page


class _QueueClient:
    urls: list[str] = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None):
        _QueueClient.urls.append(url)
        return _Response(gql.ids_page([501, 500]))


class ListPagesTest(unittest.TestCase):
    def test_another_id_goes_through_twscrapes_own_pager(self):
        _QueueClient.urls = []
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch('twscrape.api.QueueClient', _QueueClient):
            api = API(os.path.join(tmp, 'pool.db'))

            async def read():
                async with aclosing(list_pages(api, 77, NEW_ID)) as pages:
                    return [page async for page in pages]
            pages = asyncio.run(read())
        self.assertEqual(len(pages), 1)
        self.assertEqual(set(_QueueClient.urls), {f'https://x.com/i/api/graphql/{NEW_ID}/{OPERATION}'})

    def test_the_pin_uses_twscrapes_list_reader(self):
        api = mock.Mock()
        list_pages(api, 77, PINNED)
        api.list_timeline_raw.assert_called_once_with(77)
        api._gql_items.assert_not_called()


class Mail:
    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def __call__(self, subject, body, receivers):
        self.calls.append((subject, body))
        return self.ok


class HealthMailTest(IntelDbTestCase):
    def setUp(self):
        super().setUp()
        self.mail = Mail()

    def check(self, now=NOW, mail=None):
        return check_x_query(self.db, DEFAULTS, now, send=mail or self.mail, receivers=['owner@example.com'])

    def test_a_newer_id_at_x_is_mailed_once(self):
        record_check(self.db, NEW_ID, NOW)
        alerts = self.check()
        self.assertEqual(len(alerts), 1)
        [(subject, body)] = self.mail.calls
        self.assertEqual(subject, 'Intel: X changed its list query id')
        for part in (NEW_ID, PINNED, 'twscrape'):
            self.assertIn(part, body)
        self.check(NOW + timedelta(minutes=10))
        self.assertEqual(len(self.mail.calls), 1)

    def test_each_new_id_is_mailed(self):
        record_check(self.db, NEW_ID, NOW)
        self.check()
        record_check(self.db, 'LaterSynthQueryId_456', NOW + timedelta(days=7))
        self.check(NOW + timedelta(days=7))
        self.assertEqual(len(self.mail.calls), 2)
        self.assertIn('LaterSynthQueryId_456', self.mail.calls[1][1])

    def test_a_failed_mail_is_sent_again(self):
        record_check(self.db, NEW_ID, NOW)
        self.check(mail=Mail(ok=False))
        self.check(NOW + timedelta(minutes=10))
        self.assertEqual(len(self.mail.calls), 1)
        self.assertEqual(store.find(self.db, Alert, {'ref_id': 'x:query'})[0].status, 'sent')

    def test_a_mail_lost_in_a_crash_is_sent_again_after_two_checks(self):
        record_check(self.db, NEW_ID, NOW)
        aid = alert_id(AlertKind.HEALTH, f'x:query:{NEW_ID}')
        store.insert_new(self.db, [Alert(alert_id=aid, kind=AlertKind.HEALTH, ref_id='x:query', created_at=NOW,
                                         updates=[AlertUpdate(at=NOW, text='attempt via email')])])
        self.check(NOW + timedelta(minutes=10))
        self.assertEqual(self.mail.calls, [])
        self.check(NOW + timedelta(minutes=21))
        self.assertEqual(len(self.mail.calls), 1)

    def test_nothing_is_mailed_when_the_collector_already_sends_xs_id(self):
        record_check(self.db, NEW_ID, NOW)
        remember_query_id(self.db, NEW_ID, NOW)
        self.assertEqual(self.check(), [])
        self.assertEqual(self.mail.calls, [])

    def test_nothing_is_mailed_without_a_check_or_with_an_unreadable_table(self):
        self.assertEqual(self.check(), [])
        record_check(self.db, None, NOW)
        self.assertEqual(self.check(), [])
        self.assertEqual(self.mail.calls, [])

    def unreadable_until(self, *days):
        for day in days:
            record_check(self.db, None, NOW + timedelta(days=day))

    def test_a_table_unreadable_for_a_whole_check_interval_is_mailed_once(self):
        week = DEFAULTS.x.query_check_days
        self.unreadable_until(0, week)
        self.assertEqual(len(self.check(NOW + timedelta(days=week))), 1)
        [(subject, body)] = self.mail.calls
        self.assertEqual(subject, 'Intel: the X query id table cannot be read')
        for part in ('2026-12-21 15:00 UTC', DEFAULTS.x.query_table_url, 'x.query_table_url'):
            self.assertIn(part, body)
        self.unreadable_until(2 * week)
        self.assertEqual(self.check(NOW + timedelta(days=2 * week)), [])
        self.assertEqual(len(self.mail.calls), 1)

    def test_a_table_unreadable_for_less_is_not_mailed(self):
        self.unreadable_until(0, DEFAULTS.x.query_check_days - 1)
        self.assertEqual(self.check(NOW + timedelta(days=30)), [])

    def test_a_readable_table_ends_the_outage_and_the_next_one_is_mailed_again(self):
        week = DEFAULTS.x.query_check_days
        self.unreadable_until(0)
        record_check(self.db, PINNED, NOW + timedelta(days=1))
        self.unreadable_until(week)
        self.assertEqual(self.check(NOW + timedelta(days=week)), [])
        self.unreadable_until(2 * week)
        self.assertEqual(len(self.check(NOW + timedelta(days=2 * week))), 1)

    def test_the_tables_address_is_mailed_without_its_query(self):
        week = DEFAULTS.x.query_check_days
        self.unreadable_until(0, week)
        private = DEFAULTS.model_copy(update={
            'x': DEFAULTS.x.model_copy(update={'query_table_url': 'https://mirror.example/t.json?key=s3cret'})})
        check_x_query(self.db, private, NOW + timedelta(days=week), send=self.mail, receivers=['owner@example.com'])
        self.assertIn('https://mirror.example/t.json', self.mail.calls[0][1])
        self.assertNotIn('s3cret', self.mail.calls[0][1])

    def test_the_twscrape_pin_itself_is_not_mailed(self):
        record_check(self.db, PINNED, NOW)
        self.assertEqual(self.check(), [])


class CheckDueTest(IntelDbTestCase):
    def test_due_without_a_check_and_again_after_the_interval(self):
        self.assertTrue(check_due(self.db, DEFAULTS, NOW))
        record_check(self.db, None, NOW)
        days = DEFAULTS.x.query_check_days
        self.assertFalse(check_due(self.db, DEFAULTS, NOW + timedelta(days=days) - timedelta(seconds=1)))
        self.assertTrue(check_due(self.db, DEFAULTS, NOW + timedelta(days=days)))


if __name__ == '__main__':
    unittest.main()
