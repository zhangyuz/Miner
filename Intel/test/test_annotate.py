from __future__ import annotations

import json
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from intel.contracts import Annotation, Item, utcnow
from intel.llm.base import BatchCollect, BatchSubmit, ItemAnnotation, Outcome
from intel.process import annotate
from intel.process.annotate import (MAX_ATTEMPTS, MAX_TEXT_CHARS, SLOW_BATCH_HOURS, annotation_backlog,
                                    annotation_input,
                                    run_annotate_round, validate_tickers)
from intel.process.tickers import Linker, build_dictionary
from intel.store import get, save_items

from _fake_llm import FakeLLM
from _intel_testdb import IntelDbTestCase

UNIVERSE = Path(__file__).resolve().parent / 'fixtures' / 'wp2.2' / 'universe_snapshot.json'


def linker() -> Linker:
    return build_dictionary([{'ticker': t, 'name': n} for t, n in json.loads(UNIVERSE.read_text())['rows']])


def out(**changes) -> dict:
    return {'lang': 'en', 'market_relevant': True, 'event_type': 'product', 'stance': 'bullish', 'is_fact': True,
            'breaking_candidate': False, 'summary_zh': '合成：示例摘要。', 'entities': [], 'tickers': [], **changes}


def annotation(*symbols, **changes) -> Annotation:
    return Annotation.model_validate({**out(**changes), 'model': 'm', 'annotated_at': utcnow(), 'tickers': [
        {'symbol': s, 'source': 'llm', 'stance': None} for s in symbols]})


def item(item_id, minutes_ago=0, text='Synthetic post about chips', **fields) -> Item:
    now = utcnow()
    return Item(**{'item_id': item_id, 'kind': {'x': 'tweet', 'rss': 'news'}[item_id.split(':')[0]],
                   'source_key': 'x:someone',
                   'author': 'someone', 'published_at': now - timedelta(minutes=minutes_ago), 'fetched_at': now,
                   'linked_at': now, 'text': text, **fields})


class TickerHintTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.linker = linker()

    def test_which_hints_of_the_model_become_tickers(self):
        for ann, by_rule, expected in (
                (annotation('NVDA', 'FAKEX', entities=['英伟达', '苹果', 'Trump']), (), ['NVDA', 'AAPL']),
                (annotation('TSLA', market_relevant=False, entities=['苹果']), (), ['TSLA']),
                (annotation('SUI'), (), []), (annotation('SUI'), ['SUI'], ['SUI'])):
            self.assertEqual([m.symbol for m in validate_tickers(ann, self.linker, by_rule)], expected)

    def test_long_text_is_cut(self):
        long = item('x:1', text='字' * (MAX_TEXT_CHARS + 1))
        got = annotation_input(long).text
        self.assertEqual(got.count('字'), MAX_TEXT_CHARS)
        self.assertIn(f'[cut: first {MAX_TEXT_CHARS} of {MAX_TEXT_CHARS + 1} characters]', got)


class RoundTest(IntelDbTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.linker = linker()

    def run_round(self, client):
        return run_annotate_round(self.db, client, self.linker)

    def item(self, item_id) -> Item:
        return get(self.db, Item, item_id=item_id)

    def test_an_annotation_and_its_tickers_are_saved_a_round_later(self):
        save_items(self.db, [item('x:1', tickers=['TSLA'])])
        client = FakeLLM({'annotate': {'x:1': out(tickers=[{'symbol': 'NVDA', 'stance': 'bullish'}])}})
        self.assertEqual([(r.ok, r.submitted, r.saved) for r in (self.run_round(client), self.run_round(client))],
                         [(True, 1, 0), (True, 0, 1)])
        got = self.item('x:1')
        self.assertEqual((got.ann.summary_zh, got.tickers), ('合成：示例摘要。', ['TSLA', 'NVDA']))
        self.assertEqual([(t.symbol, t.source, t.stance) for t in got.ann.tickers], [('NVDA', 'llm', 'bullish')])
        self.assertEqual(client.in_flight(), set())

    def test_a_batch_is_saved_again_after_a_crash_without_counting_twice(self):
        save_items(self.db, [item('x:1'), item('x:2', 1)])
        client = FakeLLM({'annotate': {'x:1': out()}}, refuse={'x:2'})
        self.run_round(client)
        for crash in (mock.patch.object(annotate, 'set_fields', side_effect=RuntimeError('mongo down')),
                      mock.patch.object(client, 'ack', side_effect=RuntimeError('worker killed'))):
            with crash:
                self.assertFalse(self.run_round(client).ok)
            self.assertEqual(client.in_flight(), {'x:1', 'x:2'})
        saved = self.item('x:1').ann
        replay = self.run_round(client)
        self.assertEqual((replay.ok, replay.saved, replay.failed_items), (True, 0, 0))
        self.assertEqual((self.item('x:1').ann, self.item('x:2').ann_attempts), (saved, 1))

    def test_an_item_the_model_cannot_annotate_is_given_up(self):
        for name, client in (('refused', FakeLLM(refuse={'x:1'})), ('truncated', FakeLLM(truncate={'x:1'})),
                             ('failed', FakeLLM({'annotate': {'x:1': out(summary_zh='  ')}}))):
            with self.subTest(name):
                self.db.intel_item.delete_many({})
                save_items(self.db, [item('x:1')])
                results = [self.run_round(client) for _ in range(MAX_ATTEMPTS + 2)]
                self.assertEqual((self.item('x:1').ann_attempts, sum(r.gave_up for r in results)), (MAX_ATTEMPTS, 1))
                self.assertIn(name, self.item('x:1').ann_error)
                self.assertEqual(annotation_backlog(self.db, client), 0)

    def test_an_id_that_cannot_be_submitted_is_given_up(self):
        long_id = 'x:' + '9' * 60
        save_items(self.db, [item(long_id), item('x:1', 1)])
        client = FakeLLM(synthesize_missing=True)
        self.assertEqual([self.run_round(client).gave_up for _ in range(4)], [0, 0, 1, 0])
        self.assertIn('custom_id', self.item(long_id).ann_error)
        self.assertIsNotNone(self.item('x:1').ann)

    def test_a_result_the_model_never_gave_costs_no_attempt(self):
        save_items(self.db, [item(i) for i in ('x:exp', 'x:can', 'x:bad')])
        client = FakeLLM()
        for status, results in (
                ('ended',
                 [('x:exp', 'expired', 0), ('x:can', 'canceled', 0), ('x:bad', 'errored: invalid_request_error', 1)]),
                ('failed', [('x:exp', 'batch failed', 0)])):
            batch = BatchCollect(f'batch_{status}', status,
                                 tuple(ItemAnnotation(i, Outcome.FAILED, error=e) for i, e, _ in results))
            with mock.patch.object(client, 'collect_annotations', return_value=[batch]):
                self.run_round(client)
            for item_id, error, attempts in results:
                self.assertEqual(self.item(item_id).ann_attempts, attempts)
                self.assertIn(error, self.item(item_id).ann_error)

    def test_a_late_failure_does_not_touch_an_annotation(self):
        save_items(self.db, [item('x:1', ann=annotation())])
        client = FakeLLM()
        late = BatchCollect('other', 'ended', (ItemAnnotation('x:1', Outcome.REFUSED, error='refusal'),))
        with mock.patch.object(client, 'collect_annotations', return_value=[late]), \
                mock.patch.object(client, 'ack', return_value=True) as ack:
            self.run_round(client)
        ack.assert_called_once_with('other')
        self.assertEqual((self.item('x:1').ann_attempts, self.item('x:1').ann_error), (0, ''))

    def test_what_is_submitted(self):
        save_items(self.db, [
            item('x:ok'), item('x:blank', text=' \n\t '), item('x:old', 60 * 24 * 15),
            item('x:unlinked', linked_at=None),
            item('rss:titled', text=' ', title='Headline only'), item('x:done', ann=annotation()),
            item('x:maxed', ann_attempts=MAX_ATTEMPTS)])
        client = FakeLLM(collect_delay=9)
        self.assertEqual([annotation_backlog(self.db, c) for c in (client, FakeLLM(available=False))], [2, 0])
        self.run_round(client)
        self.assertEqual((client.in_flight(), annotation_backlog(self.db, client)), ({'x:ok', 'rss:titled'}, 0))

    def test_the_newest_go_first_until_enough_are_in_flight(self):
        save_items(self.db, [item(f'x:{n}', n) for n in range(6)])
        client = FakeLLM(collect_delay=99)
        with mock.patch.object(annotate, 'BATCH_SIZE', 2), mock.patch.object(annotate, 'MAX_IN_FLIGHT_ITEMS', 3):
            self.assertEqual([self.run_round(client).submitted for _ in range(3)], [2, 2, 0])
            self.assertEqual(client.in_flight(), {f'x:{n}' for n in range(4)})
            for hours, notes in ((SLOW_BATCH_HOURS - 0.1, 0), (SLOW_BATCH_HOURS + 0.1, 1)):
                with mock.patch.object(client, 'in_flight_since', return_value=utcnow() - timedelta(hours=hours)):
                    self.assertEqual(len(self.run_round(client).skipped), notes)

    def test_a_submission_that_must_wait_or_failed_keeps_the_backlog(self):
        save_items(self.db, [item('x:1')])
        for client, skipped in ((FakeLLM(over_budget={'annotate'}), ['annotate submit: over_budget; backlog kept']),
                                (FakeLLM(rate_limit_after=0), ['annotate submit: rate_limited; backlog kept'])):
            result = self.run_round(client)
            self.assertEqual((result.ok, result.skipped), (True, skipped))
        self.assertTrue(self.run_round(FakeLLM(available=False)).skipped)
        refused, unsettled = FakeLLM(), BatchCollect('submit:1', 'unsettled', error='request timed out')
        with mock.patch.object(refused, 'submit_annotations',
                               return_value=BatchSubmit(Outcome.FAILED, error='400 invalid')), \
                mock.patch.object(refused, 'collect_annotations', return_value=[unsettled]):
            self.assertEqual(self.run_round(refused).errors, ['batch submit:1: unsettled: request timed out',
                                                              'annotate submit: failed: 400 invalid'])
        self.assertEqual((annotation_backlog(self.db, client), self.item('x:1').ann_attempts), (1, 0))

    def test_without_the_ticker_universe_nothing_is_collected(self):
        save_items(self.db, [item('x:1')])
        client = FakeLLM({'annotate': {'x:1': out()}})
        self.run_round(client)
        result = run_annotate_round(self.db, client, Linker([('AAPL', 'Apple Inc.')]))
        self.assertIn('universe', result.errors[0])
        self.assertEqual(client.in_flight(), {'x:1'})


if __name__ == '__main__':
    unittest.main()
