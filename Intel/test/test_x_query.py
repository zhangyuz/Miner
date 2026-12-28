import json
import unittest
from datetime import datetime, timedelta


from intel import store
from intel.config import DEFAULTS
from intel.contracts import Alert, AlertKind, AlertUpdate, alert_id
from intel.health import check_x_query
from intel.ingest.x_query import (OPERATION, QueryTableError, published_query_id,
                                  query_id_in_use, record_check, remember_query_id)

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


class InUseTest(IntelDbTestCase):
    def test_a_remembered_id_is_used(self):
        remember_query_id(self.db, NEW_ID, NOW)
        self.assertEqual(query_id_in_use(self.db), NEW_ID)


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

    def outage(self):
        week = DEFAULTS.x.query_check_days
        self.unreadable_until(0, week)
        return NOW + timedelta(days=week)

    def test_a_mail_lost_in_a_crash_is_sent_again_after_two_checks(self):
        now = self.outage()
        aid = alert_id(AlertKind.HEALTH, f'x:query-table:{NOW.isoformat()}')
        store.insert_new(self.db, [Alert(alert_id=aid, kind=AlertKind.HEALTH, ref_id='x:query', created_at=now,
                                         updates=[AlertUpdate(at=now, text='attempt via email')])])
        self.check(now + timedelta(minutes=10))
        self.assertEqual(self.mail.calls, [])
        self.check(now + timedelta(minutes=21))
        self.assertEqual(len(self.mail.calls), 1)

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

    def test_the_tables_address_is_mailed_without_its_query(self):
        week = DEFAULTS.x.query_check_days
        self.unreadable_until(0, week)
        private = DEFAULTS.model_copy(update={
            'x': DEFAULTS.x.model_copy(update={'query_table_url': 'https://mirror.example/t.json?key=s3cret'})})
        check_x_query(self.db, private, NOW + timedelta(days=week), send=self.mail, receivers=['owner@example.com'])
        self.assertIn('https://mirror.example/t.json', self.mail.calls[0][1])
        self.assertNotIn('s3cret', self.mail.calls[0][1])


if __name__ == '__main__':
    unittest.main()
