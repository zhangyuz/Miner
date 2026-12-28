from __future__ import annotations

import json
import unittest
from datetime import datetime

from intel.ingest.x_query import (OPERATION, PINNED, TABLE_URL, QueryTableError, published_query_id, query_id_in_use,
                                  remember_query_id)
from intel.store import set_fields
from intel.contracts import StageState

from _intel_testdb import IntelDbTestCase

NEW_ID = 'NewSynthQueryId_0123ab'


def operation(query_id=NEW_ID, name=OPERATION) -> dict:
    return {'queryId': query_id, 'operationName': name, 'operationType': 'query'}


def table(*operations) -> bytes:
    return json.dumps([{'n': str(n), 'exports': e} for n, e in enumerate(operations)]).encode()


class PublishedTest(unittest.TestCase):
    def test_the_id_of_the_list_operation_is_read(self):
        pages = {TABLE_URL: table(operation('OtherSynthQueryId_99', 'ListMembers'), operation())}
        self.assertEqual(published_query_id(pages.__getitem__), NEW_ID)

    def test_anything_else_is_an_error(self):
        for body, why in ((table(operation(name='ListMembers')), f'no {OPERATION}'),
                          (table(operation(), operation('SecondSynthQueryId_77')), 'ambiguous'),
                          (b'<html>rate limited</html>', 'JSONDecodeError'), (b'{"exports": 1}', 'not a list'),
                          *((table(operation(bad)), 'not a query id')
                            for bad in ('short', 'has/slash/inside_long', 'x' * 41, 12345678901234567, None))):
            with self.subTest(body=body), self.assertRaisesRegex(QueryTableError, why):
                published_query_id(lambda _url, body=body: body)


class InUseTest(IntelDbTestCase):
    def test_a_remembered_id_is_used_until_twscrape_pins_another(self):
        self.assertEqual(query_id_in_use(self.db), PINNED)
        remember_query_id(self.db, NEW_ID, datetime(2026, 12, 21, 15))
        self.assertEqual(query_id_in_use(self.db), NEW_ID)
        set_fields(self.db, StageState, {'name': 'x_query_id'}, data={'pinned': 'an-older-pin', 'query_id': NEW_ID})
        self.assertEqual(query_id_in_use(self.db), PINNED)


if __name__ == '__main__':
    unittest.main()
